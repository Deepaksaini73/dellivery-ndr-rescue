const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const { ApiClient, CSRF_HEADER_NAME } = require("../.test-dist/lib/api/client.js");
const { ApiError } = require("../.test-dist/lib/api/errors.js");
const convApi = require("../.test-dist/lib/api/conversations.js");
const shipApi = require("../.test-dist/lib/api/shipments.js");
const { canAccessNavItem } = require("../.test-dist/lib/auth/permissions.js");
const {
  buildConversationListSearchParams,
  buildShipmentListSearchParams,
  formatCodAmount,
  formatRedactedMessageText,
  getActionExecutionBadge,
  getActionVerificationBadge,
  getConversationStateBadge,
  getDispatchStatusBadge,
  getOwnerBadge,
  getSenderLabel,
  isNavItemActive,
  parseConversationListParams,
  parseShipmentListParams,
  sanitizeConversationMessage,
  sanitizeTimelineItem,
} = require("../.test-dist/lib/operations/format.js");

describe("Phase 4.5C read-only API clients", () => {
  it("exposes strictly read-only functions (no mutation helpers)", () => {
    assert.deepEqual(
      Object.keys(shipApi).sort(),
      ["fetchShipmentDetail", "fetchShipmentTimeline", "fetchShipments"],
    );
    assert.deepEqual(
      Object.keys(convApi).sort(),
      ["fetchConversationDetail", "fetchConversations"],
    );
  });

  it("calls exact paths, supported query params, credentials & no-store headers", async () => {
    const originalFetch = globalThis.fetch;
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url: new URL(String(url)), init });
      return new Response(JSON.stringify({ items: [], pagination: { page: 1, per_page: 20, total: 0, has_next: false } }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      client.setCsrfToken("in-memory-token");

      await shipApi.fetchShipments(
        { page: 2, perPage: 20, search: "AWB 123", reasonCode: "ADDRESS_ISSUE", paymentMode: "COD" },
        { client },
      );
      await shipApi.fetchShipmentDetail("AWB/123", { client });
      await shipApi.fetchShipmentTimeline("AWB/123", { client });
      await convApi.fetchConversations(
        { page: 3, perPage: 20, state: "HUMAN_HANDOFF", owner: "HUMAN" },
        { client },
      );
      await convApi.fetchConversationDetail("conv-uuid-1", { client });

      assert.equal(calls.length, 5);
      for (const c of calls) {
        assert.equal(c.init.method, "GET");
        assert.equal(c.init.credentials, "include");
        assert.equal(c.init.cache, "no-store");
        assert.equal(new Headers(c.init.headers).get(CSRF_HEADER_NAME), null);
        assert.equal(c.url.searchParams.get("tenant_id"), null);
      }

      assert.equal(calls[0].url.pathname, "/api/v1/shipments");
      assert.equal(calls[0].url.searchParams.get("page"), "2");
      assert.equal(calls[0].url.searchParams.get("per_page"), "20");
      assert.equal(calls[0].url.searchParams.get("search"), "AWB 123");
      assert.equal(calls[0].url.searchParams.get("reason_code"), "ADDRESS_ISSUE");
      assert.equal(calls[0].url.searchParams.get("payment_mode"), "COD");

      assert.equal(calls[1].url.pathname, "/api/v1/shipments/AWB%2F123");
      assert.equal(calls[2].url.pathname, "/api/v1/shipments/AWB%2F123/timeline");

      assert.equal(calls[3].url.pathname, "/api/v1/conversations");
      assert.equal(calls[3].url.searchParams.get("page"), "3");
      assert.equal(calls[3].url.searchParams.get("state"), "HUMAN_HANDOFF");
      assert.equal(calls[3].url.searchParams.get("owner"), "HUMAN");

      assert.equal(calls[4].url.pathname, "/api/v1/conversations/conv-uuid-1");
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("handles 401, 403, 404, and AbortSignal cleanly", async () => {
    const originalFetch = globalThis.fetch;
    let unauthCalls = 0;

    globalThis.fetch = async (url, init) => {
      const s = String(url);
      if (init?.signal?.aborted) {
        throw new DOMException("Aborted", "AbortError");
      }
      if (s.includes("401")) {
        return new Response(JSON.stringify({ error: { code: "http_401", message: "Auth required" } }), { status: 401, headers: { "content-type": "application/json" } });
      }
      if (s.includes("403")) {
        return new Response(JSON.stringify({ error: { code: "http_403", message: "Forbidden" } }), { status: 403, headers: { "content-type": "application/json" } });
      }
      return new Response(JSON.stringify({ error: { code: "http_404", message: "Not found" } }), { status: 404, headers: { "content-type": "application/json" } });
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      client.setUnauthorizedHandler(() => {
        unauthCalls += 1;
      });

      await assert.rejects(() => shipApi.fetchShipmentDetail("401", { client }), ApiError);
      assert.equal(unauthCalls, 1);

      await assert.rejects(
        () => shipApi.fetchShipmentDetail("403", { client }),
        (err) => err instanceof ApiError && err.status === 403,
      );
      await assert.rejects(
        () => convApi.fetchConversationDetail("missing", { client }),
        (err) => err instanceof ApiError && err.status === 404,
      );

      const ac = new AbortController();
      ac.abort();
      await assert.rejects(
        () => shipApi.fetchShipments({}, { client, signal: ac.signal }),
        (err) => err instanceof ApiError && err.kind === "aborted",
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});

describe("Execution vs Verification status separation (G4)", () => {
  it("never conflates SUCCEEDED with VERIFIED or physical delivery", () => {
    const succ = getActionExecutionBadge("SUCCEEDED");
    assert.equal(succ.label, "Executed (Succeeded)");
    assert.notEqual(succ.variant, "success"); // Must NOT look green without verification!
    assert.ok(succ.stageNote.toLowerCase().includes("does not confirm physical delivery"));

    const unv = getActionVerificationBadge("UNVERIFIED");
    assert.equal(unv.label, "Unverified");
    assert.equal(unv.variant, "warning");

    const ver = getActionVerificationBadge("VERIFIED");
    assert.equal(ver.label, "Verified (TMS)");
    assert.ok(ver.explanation.toLowerCase().includes("not proof of physical doorstep delivery"));

    const rec = getActionVerificationBadge("RECONCILED_FROM_READ");
    assert.equal(rec.label, "Reconciled from Read");
    assert.ok(rec.explanation.toLowerCase().includes("not physical delivery"));

    const mis = getActionVerificationBadge("MISMATCH");
    assert.equal(mis.variant, "error");

    const missing = getActionVerificationBadge(null);
    assert.equal(missing.label, "Verification unavailable");
    assert.equal(missing.variant, "outline");

    assert.equal(getActionExecutionBadge("UNKNOWN").variant, "warning");
    assert.equal(getActionExecutionBadge("FAILED").variant, "error");
    assert.equal(getActionExecutionBadge("PENDING").label, "Requested (Pending)");
  });
});

describe("Timeline & message privacy sanitizers (G6)", () => {
  it("strips raw summary, metadata_json, and arbitrary PII from timeline events", () => {
    const dirty = {
      id: "tl-1",
      event_type: "OTHER",
      description: "Recorded shipment event.",
      actor: "unknown",
      created_at: "2026-12-20T10:00:00Z",
      summary: "Riya Sharma 9876543210",
      metadata_json: { phone: "9876543210", pincode: "560001" },
    };
    const safe = sanitizeTimelineItem(dirty);
    assert.deepEqual(Object.keys(safe).sort(), [
      "actor",
      "created_at",
      "description",
      "event_type",
      "id",
    ]);
    assert.equal(JSON.stringify(safe).includes("9876543210"), false);
    assert.equal(JSON.stringify(safe).includes("Riya Sharma"), false);
    assert.equal(JSON.stringify(safe).includes("metadata_json"), false);

    const fallback = sanitizeTimelineItem({
      id: "tl-2",
      event_type: "OTHER",
      description: "   ",
      actor: "",
      created_at: "2026-12-20T10:05:00Z",
    });
    assert.equal(fallback.description, "Recorded shipment event.");
    assert.equal(fallback.actor, "unknown");
  });

  it("sanitizes messages and shows explicit fallback for null/redacted text", () => {
    const dirty = {
      id: "m-1",
      sender_type: "customer",
      message_purpose: "INBOUND",
      text: null,
      language: "en",
      dispatch_status: null,
      token_cost_inr: "1.2500",
      created_at: "2026-12-20T10:00:00Z",
      body_raw: "Raw phone 9876543210",
      ai_meta_json: { prompt: "SECRET" },
    };
    const safe = sanitizeConversationMessage(dirty);
    assert.equal("body_raw" in safe, false);
    assert.equal("ai_meta_json" in safe, false);
    assert.equal(JSON.stringify(safe).includes("9876543210"), false);

    const redacted = formatRedactedMessageText(safe.text);
    assert.equal(redacted.isWithheld, true);
    assert.ok(redacted.content.toLowerCase().includes("redacted"));

    assert.deepEqual(formatRedactedMessageText("Kal subah deliver karo"), {
      content: "Kal subah deliver karo",
      isWithheld: false,
    });
  });
});

describe("URL filter parsing, formatters, active route & RBAC", () => {
  it("parses and builds shipment and conversation query params safely", () => {
    const s = parseShipmentListParams(
      new URLSearchParams("page=0&search=%20AWB1%20&reason_code=ADDRESS_ISSUE&payment_mode=cod"),
    );
    assert.deepEqual(s, {
      page: 1,
      search: "AWB1",
      reasonCode: "ADDRESS_ISSUE",
      paymentMode: "COD",
    });
    assert.equal(
      buildShipmentListSearchParams(s),
      "?search=AWB1&reason_code=ADDRESS_ISSUE&payment_mode=COD",
    );

    const c = parseConversationListParams(
      new URLSearchParams("page=2&state=INVALID_STATE&owner=human"),
    );
    assert.deepEqual(c, { page: 2, state: undefined, owner: "HUMAN" });
    assert.equal(buildConversationListSearchParams(c), "?page=2&owner=HUMAN");

    assert.equal(formatCodAmount(1200), "₹1,200");
    assert.equal(formatCodAmount(null), "—");
    assert.equal(getSenderLabel("ai"), "AI Agent");
    assert.equal(getConversationStateBadge("OPTED_OUT").variant, "error");
    assert.equal(getOwnerBadge("HUMAN").variant, "warning");
    assert.equal(getDispatchStatusBadge("CANCELLED_BY_OPT_OUT").variant, "error");
    assert.equal(getDispatchStatusBadge(null), null);
  });

  it("matches nested detail routes for sidebar active state & enforces RBAC", () => {
    assert.equal(isNavItemActive("/", "ready", "/"), true);
    assert.equal(isNavItemActive("/", "ready", "/shipments"), false);
    assert.equal(isNavItemActive("/shipments", "ready", "/shipments"), true);
    assert.equal(isNavItemActive("/shipments", "ready", "/shipments/AWB123"), true);
    assert.equal(isNavItemActive("/conversations", "ready", "/conversations/abc"), true);
    assert.equal(isNavItemActive("/shipments", "ready", "/shipments-other"), false);
    assert.equal(isNavItemActive("/actions", "planned", "/actions"), false);

    const noAccessUser = {
      id: "u",
      tenant_id: "t",
      email: "a@b.test",
      full_name: "U",
      role: "OPERATOR",
      is_active: true,
      permissions: ["view_metrics"],
    };
    assert.equal(
      canAccessNavItem(noAccessUser, {
        id: "shipments", label: "NDR Shipments", href: "/shipments",
        icon: "package-x", status: "ready", requiredPermission: "view_shipments",
      }),
      false,
    );
  });
});
