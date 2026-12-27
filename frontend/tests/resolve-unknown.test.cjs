const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const { ApiClient, CSRF_HEADER_NAME } = require("../.test-dist/lib/api/client.js");
const { ApiError } = require("../.test-dist/lib/api/errors.js");
const { resolveUnknownAction } = require("../.test-dist/lib/api/operations-mutations.js");
const {
  ACTION_REFRESH_FAILED_WARNING,
  EVIDENCE_REF_MAX_LEN,
  EVIDENCE_TYPE_MAX_LEN,
  MANUAL_RESOLUTION_CATEGORY_META,
  MANUAL_RESOLUTION_PRIVACY_WARNING,
  REASON_CODE_MAX_LEN,
  RESOLUTION_REASON_MAX_LEN,
  UNKNOWN_RESOLUTION_UNCERTAIN_MESSAGE,
  classifyResolutionError,
  executeMutationWithRefresh,
  formatManualResolutionOutcome,
  getResolveUnknownVisibility,
  validateManualResolutionInput,
  validateRescheduleTimestampUtc,
} = require("../.test-dist/lib/operations/mutations.js");

const EXPECTED_WARNING =
  "Manual resolution changes the recorded action state. Only submit a resolution when supported by reliable operational evidence. Never include credentials, OTPs, raw customer PII, or unnecessary personal data in evidence references or resolution reasons.";

describe("Phase 4.6C.2 resolveUnknownAction API client", () => {
  it("sends POST with URL-encoded ID, CSRF, credentials, no-store, no tenant_id, and never sends empty reason_code", async () => {
    const originalFetch = globalThis.fetch;
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url: new URL(String(url)), init });
      return new Response(
        JSON.stringify({
          action_request_id: "act/1",
          category: "VERIFIED_APPLIED",
          action_status: "SUCCEEDED",
          verification_status: "MANUALLY_VERIFIED",
          error_code: null,
          superseded_action_id: "act-prev",
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      client.setCsrfToken("csrf-46c2");

      const res = await resolveUnknownAction(
        "act/1",
        {
          category: "VERIFIED_APPLIED",
          evidence_type: "  tms_portal_check  ",
          evidence_ref: "  TKT-9001  ",
          reason_code: "   ",
          resolution_reason: "  Verified in TMS portal  ",
          confirmed_not_applied: true, // ignored for VERIFIED_APPLIED
          reschedule_reconcile_at: "2026-12-26T14:00:00Z", // ignored for VERIFIED_APPLIED
        },
        { client },
      );

      assert.equal(calls.length, 1);
      const call = calls[0];
      assert.equal(call.init.method, "POST");
      assert.equal(call.init.credentials, "include");
      assert.equal(call.init.cache, "no-store");
      assert.equal(new Headers(call.init.headers).get(CSRF_HEADER_NAME), "csrf-46c2");
      assert.equal(call.url.searchParams.get("tenant_id"), null);
      assert.equal(call.url.pathname, "/api/v1/actions/act%2F1/resolve-unknown");

      const body = JSON.parse(call.init.body);
      assert.deepEqual(body, {
        category: "VERIFIED_APPLIED",
        evidence_type: "tms_portal_check",
        evidence_ref: "TKT-9001",
        resolution_reason: "Verified in TMS portal",
        confirmed_not_applied: false,
      });
      assert.equal("reason_code" in body, false);
      assert.equal("reschedule_reconcile_at" in body, false);
      assert.equal(res.verification_status, "MANUALLY_VERIFIED");
      assert.equal(res.superseded_action_id, "act-prev");
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("includes confirmed_not_applied=true for CONFIRMED_NOT_APPLIED and UTC reschedule_reconcile_at for STILL_INCONCLUSIVE", async () => {
    const originalFetch = globalThis.fetch;
    const bodies = [];
    globalThis.fetch = async (_url, init) => {
      bodies.push(JSON.parse(init.body));
      return new Response(
        JSON.stringify({
          action_request_id: "a-1",
          category: "STILL_INCONCLUSIVE",
          action_status: "UNKNOWN",
          verification_status: "UNVERIFIED",
          error_code: null,
          superseded_action_id: null,
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      await resolveUnknownAction(
        "a-1",
        {
          category: "CONFIRMED_NOT_APPLIED",
          evidence_type: "carrier_ops_confirmation",
          evidence_ref: "LOG-42",
          reason_code: "human_review",
          resolution_reason: "Carrier confirmed request never received.",
          confirmed_not_applied: true,
        },
        { client },
      );
      await resolveUnknownAction(
        "a-1",
        {
          category: "STILL_INCONCLUSIVE",
          evidence_type: "manual_audit_log",
          evidence_ref: "   ",
          resolution_reason: "Awaiting carrier confirmation.",
          reschedule_reconcile_at: "2026-12-26T15:30:00.000Z",
        },
        { client },
      );
      await resolveUnknownAction(
        "a-1",
        {
          category: "STILL_INCONCLUSIVE",
          evidence_type: "manual_audit_log",
          resolution_reason: "Clearing schedule after exhaustion.",
        },
        { client },
      );

      assert.deepEqual(bodies[0], {
        category: "CONFIRMED_NOT_APPLIED",
        evidence_type: "carrier_ops_confirmation",
        evidence_ref: "LOG-42",
        reason_code: "human_review",
        resolution_reason: "Carrier confirmed request never received.",
        confirmed_not_applied: true,
      });
      assert.deepEqual(bodies[1], {
        category: "STILL_INCONCLUSIVE",
        evidence_type: "manual_audit_log",
        resolution_reason: "Awaiting carrier confirmation.",
        confirmed_not_applied: false,
        reschedule_reconcile_at: "2026-12-26T15:30:00.000Z",
      });
      assert.equal("evidence_ref" in bodies[1], false);
      assert.equal("reschedule_reconcile_at" in bodies[2], false);
      assert.equal("reason_code" in bodies[2], false);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("never automatically retries on timeout or network failure", async () => {
    const originalFetch = globalThis.fetch;
    let fetchCount = 0;
    globalThis.fetch = async () => {
      fetchCount += 1;
      await new Promise((r) => setTimeout(r, 40));
      throw new DOMException("Timed out", "TimeoutError");
    };

    try {
      const client = new ApiClient({
        baseUrl: "http://localhost:8000",
        defaultTimeoutMs: 15,
      });
      await assert.rejects(
        () =>
          resolveUnknownAction(
            "a-1",
            {
              category: "STILL_INCONCLUSIVE",
              evidence_type: "manual_audit_log",
              resolution_reason: "Pending review",
            },
            { client },
          ),
        (err) => err instanceof ApiError && err.kind === "timeout",
      );
      assert.equal(fetchCount, 1);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});

describe("Phase 4.6C.2 validation & timezone safety", () => {
  it("validates reschedule timestamps strictly requiring explicit timezone and normalizing to UTC ISO-8601", () => {
    assert.deepEqual(validateRescheduleTimestampUtc("   "), {
      valid: true,
      value: null,
      error: null,
    });
    assert.deepEqual(validateRescheduleTimestampUtc("2026-12-26T14:30:00Z"), {
      valid: true,
      value: "2026-12-26T14:30:00.000Z",
      error: null,
    });
    // Explicit IST offset (+05:30) converts accurately to UTC.
    assert.deepEqual(
      validateRescheduleTimestampUtc("2026-12-26T20:00:00+05:30"),
      {
        valid: true,
        value: "2026-12-26T14:30:00.000Z",
        error: null,
      },
    );
    // Rejects browser-local / naive timestamps without timezone.
    assert.equal(validateRescheduleTimestampUtc("2026-12-26T14:30:00").valid, false);
    assert.equal(validateRescheduleTimestampUtc("2026-12-26").valid, false);
    // Rejects impossible calendar dates & invalid offsets.
    assert.equal(validateRescheduleTimestampUtc("2026-02-30T10:00:00Z").valid, false);
    assert.equal(validateRescheduleTimestampUtc("2026-12-26T25:00:00Z").valid, false);
    assert.equal(validateRescheduleTimestampUtc("not-a-timestamp").valid, false);
  });

  it("enforces category-specific evidence, attestation, reason_code, and length limits", () => {
    // Rejects invalid category.
    const badCat = validateManualResolutionInput({
      category: "FORCE_RETRY",
      evidenceType: "tms_portal_check",
      evidenceRef: "REF-1",
      resolutionReason: "Valid reason",
      confirmedNotApplied: false,
      rescheduleReconcileAt: "",
    });
    assert.equal(badCat.valid, false);
    assert.ok(badCat.errors.category);

    // VERIFIED_APPLIED rejects blank evidence_ref.
    const missingRefVerified = validateManualResolutionInput({
      category: "VERIFIED_APPLIED",
      evidenceType: "tms_portal_check",
      evidenceRef: "   ",
      reasonCode: "human_review",
      resolutionReason: "Verified in portal",
      confirmedNotApplied: false,
      rescheduleReconcileAt: "",
    });
    assert.equal(missingRefVerified.valid, false);
    assert.ok(missingRefVerified.errors.evidenceRef);

    // CONFIRMED_NOT_APPLIED rejects blank evidence_ref AND unchecked attestation.
    const badNotApplied = validateManualResolutionInput({
      category: "CONFIRMED_NOT_APPLIED",
      evidenceType: "carrier_ops_confirmation",
      evidenceRef: "",
      reasonCode: "",
      resolutionReason: "Confirmed not applied",
      confirmedNotApplied: false,
      rescheduleReconcileAt: "",
    });
    assert.equal(badNotApplied.valid, false);
    assert.ok(badNotApplied.errors.evidenceRef);
    assert.ok(badNotApplied.errors.confirmedNotApplied);

    // CONFIRMED_NOT_APPLIED succeeds when both are provided; blank reasonCode is omitted.
    const validNotApplied = validateManualResolutionInput({
      category: "CONFIRMED_NOT_APPLIED",
      evidenceType: "carrier_ops_confirmation",
      evidenceRef: "OPS-88",
      reasonCode: "   ",
      resolutionReason: "Carrier confirmed write absent.",
      confirmedNotApplied: true,
      rescheduleReconcileAt: "invalid-ignored-for-terminal",
    });
    assert.equal(validNotApplied.valid, true);
    assert.equal(validNotApplied.payload.confirmed_not_applied, true);
    assert.equal("reason_code" in validNotApplied.payload, false);
    assert.equal("reschedule_reconcile_at" in validNotApplied.payload, false);

    // STILL_INCONCLUSIVE allows omitted evidence_ref and normalizes offset timestamp to UTC.
    const validInconclusive = validateManualResolutionInput({
      category: "STILL_INCONCLUSIVE",
      evidenceType: "manual_audit_log",
      evidenceRef: "",
      reasonCode: "ops_pending",
      resolutionReason: "Still awaiting carrier audit log.",
      confirmedNotApplied: false,
      rescheduleReconcileAt: "2026-12-26T20:00:00+05:30",
    });
    assert.equal(validInconclusive.valid, true);
    assert.equal(
      validInconclusive.payload.reschedule_reconcile_at,
      "2026-12-26T14:30:00.000Z",
    );
    assert.equal(validInconclusive.payload.reason_code, "ops_pending");

    // STILL_INCONCLUSIVE rejects naive timestamp.
    const naiveTs = validateManualResolutionInput({
      category: "STILL_INCONCLUSIVE",
      evidenceType: "manual_audit_log",
      evidenceRef: "",
      resolutionReason: "Waiting",
      confirmedNotApplied: false,
      rescheduleReconcileAt: "2026-12-26T20:00:00",
    });
    assert.equal(naiveTs.valid, false);
    assert.ok(naiveTs.errors.rescheduleReconcileAt);

    // Length limits enforced.
    const tooLong = validateManualResolutionInput({
      category: "STILL_INCONCLUSIVE",
      evidenceType: "t".repeat(EVIDENCE_TYPE_MAX_LEN + 1),
      evidenceRef: "r".repeat(EVIDENCE_REF_MAX_LEN + 1),
      reasonCode: "c".repeat(REASON_CODE_MAX_LEN + 1),
      resolutionReason: "x".repeat(RESOLUTION_REASON_MAX_LEN + 1),
      confirmedNotApplied: false,
      rescheduleReconcileAt: "",
    });
    assert.equal(tooLong.valid, false);
    assert.ok(tooLong.errors.evidenceType);
    assert.ok(tooLong.errors.evidenceRef);
    assert.ok(tooLong.errors.reasonCode);
    assert.ok(tooLong.errors.resolutionReason);
  });
});

describe("Phase 4.6C.2 permissions, visibility, outcomes & error safety", () => {
  it("gates panel visibility strictly by UNKNOWN status and resolve_unknown permission", () => {
    assert.equal(
      getResolveUnknownVisibility({ action: null, canResolve: true }),
      "hidden",
    );
    assert.equal(
      getResolveUnknownVisibility({ action: { status: "SUCCEEDED" }, canResolve: true }),
      "hidden",
    );
    assert.equal(
      getResolveUnknownVisibility({ action: { status: "FAILED" }, canResolve: true }),
      "hidden",
    );
    assert.equal(
      getResolveUnknownVisibility({ action: { status: "PENDING" }, canResolve: true }),
      "hidden",
    );
    assert.equal(
      getResolveUnknownVisibility({ action: { status: "UNKNOWN" }, canResolve: false }),
      "read_only",
    );
    assert.equal(
      getResolveUnknownVisibility({ action: { status: "UNKNOWN" }, canResolve: true }),
      "editable",
    );
  });

  it("matches exact required privacy warning and avoids Retry or physical delivery claims", () => {
    assert.equal(MANUAL_RESOLUTION_PRIVACY_WARNING, EXPECTED_WARNING);
    assert.equal(
      MANUAL_RESOLUTION_CATEGORY_META.VERIFIED_APPLIED.resultingVerification,
      "MANUALLY_VERIFIED",
    );
    assert.ok(
      MANUAL_RESOLUTION_CATEGORY_META.VERIFIED_APPLIED.consequenceSummary
        .toLowerCase()
        .includes("not proof of physical doorstep delivery"),
    );
    assert.ok(
      MANUAL_RESOLUTION_CATEGORY_META.CONFIRMED_NOT_APPLIED.consequenceSummary
        .toLowerCase()
        .includes("does not automatically retry"),
    );
    assert.ok(
      MANUAL_RESOLUTION_CATEGORY_META.STILL_INCONCLUSIVE.consequenceSummary
        .toLowerCase()
        .includes("stops automatic polling"),
    );
  });

  it("preserves confirmed resolution outcome when follow-up GET refresh fails", async () => {
    let calls = 0;
    const res = await executeMutationWithRefresh({
      mutate: async () => {
        calls += 1;
        return {
          action_request_id: "a-1",
          category: "VERIFIED_APPLIED",
          action_status: "SUCCEEDED",
          verification_status: "MANUALLY_VERIFIED",
          error_code: null,
          superseded_action_id: "a-old",
        };
      },
      refresh: async () => false,
    });
    assert.equal(calls, 1);
    assert.equal(res.ok, true);
    assert.equal(res.refreshFailed, true);

    const formatted = formatManualResolutionOutcome(res.data);
    assert.equal(formatted.actionStatus, "SUCCEEDED");
    assert.equal(formatted.verificationStatus, "MANUALLY_VERIFIED");
    assert.equal(formatted.supersededActionId, "a-old");
    assert.ok(formatted.note.includes("a-old"));
    assert.ok(formatted.note.toLowerCase().includes("not physical doorstep delivery"));
    assert.equal(ACTION_REFRESH_FAILED_WARNING.includes("uncertain"), false);

    // CONFIRMED_NOT_APPLIED formatting
    const failedFmt = formatManualResolutionOutcome({
      action_request_id: "a-2",
      category: "CONFIRMED_NOT_APPLIED",
      action_status: "FAILED",
      verification_status: "UNVERIFIED",
      error_code: "manually_confirmed_not_applied",
      superseded_action_id: null,
    });
    assert.equal(failedFmt.actionStatus, "FAILED");
    assert.equal(failedFmt.errorCode, "manually_confirmed_not_applied");
    assert.ok(failedFmt.note.toLowerCase().includes("no automatic retry"));

    // STILL_INCONCLUSIVE formatting
    const incFmt = formatManualResolutionOutcome({
      action_request_id: "a-3",
      category: "STILL_INCONCLUSIVE",
      action_status: "UNKNOWN",
      verification_status: "UNVERIFIED",
      error_code: null,
      superseded_action_id: null,
    });
    assert.equal(incFmt.actionStatus, "UNKNOWN");
    assert.ok(incFmt.note.toLowerCase().includes("no background reconciliation job"));
  });

  it("handles timeout/network, 409 conflict, 403, 404, and 422 without leaking details or retrying", () => {
    const timeoutErr = classifyResolutionError(
      new ApiError({ kind: "timeout", code: "timeout", message: "raw secret" }),
    );
    assert.equal(timeoutErr.isAmbiguous, true);
    assert.equal(timeoutErr.preserveForm, true);
    assert.equal(timeoutErr.shouldRefresh, false);
    assert.equal(timeoutErr.message, UNKNOWN_RESOLUTION_UNCERTAIN_MESSAGE);
    assert.equal(timeoutErr.message.includes("raw secret"), false);

    const conflictErr = classifyResolutionError(
      new ApiError({ kind: "http", code: "http_409", status: 409, message: "internal" }),
    );
    assert.equal(conflictErr.shouldRefresh, true);
    assert.equal(conflictErr.preserveForm, true);
    assert.equal(conflictErr.message.includes("internal"), false);

    const notFoundErr = classifyResolutionError(
      new ApiError({ kind: "http", code: "http_404", status: 404, message: "missing" }),
    );
    assert.equal(notFoundErr.shouldRefresh, true);

    const forbiddenErr = classifyResolutionError(
      new ApiError({ kind: "http", code: "http_403", status: 403, message: "csrf raw" }),
    );
    assert.equal(forbiddenErr.shouldRefresh, false);
    assert.equal(forbiddenErr.message.includes("csrf raw"), false);

    const validationErr = classifyResolutionError(
      new ApiError({ kind: "http", code: "http_422", status: 422, message: "pii detail" }),
    );
    assert.equal(validationErr.message.includes("pii detail"), false);

    // Phase 4.6D G-4.6-3 structured error code mappings.
    const missingRef = classifyResolutionError(
      new ApiError({ kind: "http", code: "missing_evidence_ref", status: 422, message: "internal" }),
    );
    assert.ok(missingRef.message.toLowerCase().includes("evidence reference"));
    assert.equal(missingRef.message.includes("internal"), false);

    const missingAtt = classifyResolutionError(
      new ApiError({ kind: "http", code: "missing_non_application_attestation", status: 422, message: "internal" }),
    );
    assert.ok(missingAtt.message.toLowerCase().includes("attestation"));

    const notUnknown = classifyResolutionError(
      new ApiError({ kind: "http", code: "action_not_unknown", status: 409, message: "internal" }),
    );
    assert.equal(notUnknown.shouldRefresh, true);
    assert.ok(notUnknown.message.toLowerCase().includes("no longer unknown"));
  });
});
