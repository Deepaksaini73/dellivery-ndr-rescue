const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const { ApiClient, CSRF_HEADER_NAME } = require("../.test-dist/lib/api/client.js");
const { ApiError } = require("../.test-dist/lib/api/errors.js");
const mutApi = require("../.test-dist/lib/api/operations-mutations.js");
const {
  OPERATOR_REPLY_MAX_LEN,
  OPERATOR_REPLY_PRIVACY_WARNING,
  REFRESH_FAILED_WARNING,
  TAKEOVER_REASON_MAX_LEN,
  UNCERTAIN_SEND_MESSAGE,
  classifyMutationError,
  executeMutationWithRefresh,
  formatReleaseOutcome,
  formatTakeoverOutcome,
  generateReplyIdempotencyKey,
  getConversationControlVisibility,
  getDispatchOutcomeExplanation,
  validateOperatorReplyText,
  validateTakeoverReason,
} = require("../.test-dist/lib/operations/mutations.js");

describe("Phase 4.6B mutation API client", () => {
  it("exports strictly takeover, release, reply, and resolveUnknownAction", () => {
    assert.deepEqual(
      Object.keys(mutApi).sort(),
      [
        "releaseConversation",
        "resolveUnknownAction",
        "sendOperatorReply",
        "takeoverConversation",
      ],
    );
  });

  it("sends POST with CSRF, credentials, no-store, no tenant_id, and exact payloads", async () => {
    const originalFetch = globalThis.fetch;
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url: new URL(String(url)), init });
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      client.setCsrfToken("csrf-mem-xyz");

      await mutApi.takeoverConversation("conv/1", { reason: "  VIP order  " }, { client });
      await mutApi.releaseConversation("conv/1", { reason: "  resolved  " }, { client });
      await mutApi.sendOperatorReply(
        "conv/1",
        { text: "  Hello customer  " },
        { client, idempotencyKey: "op-reply-11111111-2222-3333-4444-555555555555" },
      );

      assert.equal(calls.length, 3);
      for (const c of calls) {
        assert.equal(c.init.method, "POST");
        assert.equal(c.init.credentials, "include");
        assert.equal(c.init.cache, "no-store");
        assert.equal(new Headers(c.init.headers).get(CSRF_HEADER_NAME), "csrf-mem-xyz");
        assert.equal(c.url.searchParams.get("tenant_id"), null);
      }

      assert.equal(calls[0].url.pathname, "/api/v1/conversations/conv%2F1/takeover");
      assert.deepEqual(JSON.parse(calls[0].init.body), { reason: "VIP order" });

      // Release forwards optional trimmed reason (Phase 4.6D / G-4.6-1).
      assert.equal(calls[1].url.pathname, "/api/v1/conversations/conv%2F1/release");
      assert.deepEqual(JSON.parse(calls[1].init.body), { reason: "resolved" });

      assert.equal(calls[2].url.pathname, "/api/v1/conversations/conv%2F1/messages");
      assert.deepEqual(JSON.parse(calls[2].init.body), { text: "Hello customer" });
      assert.equal(
        new Headers(calls[2].init.headers).get("Idempotency-Key"),
        "op-reply-11111111-2222-3333-4444-555555555555",
      );

      const key1 = generateReplyIdempotencyKey();
      const key2 = generateReplyIdempotencyKey();
      assert.match(key1, /^[A-Za-z0-9._:-]{16,128}$/);
      assert.notEqual(key1, key2);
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
          mutApi.sendOperatorReply(
            "c-1",
            { text: "Hi" },
            { client, idempotencyKey: "op-reply-timeout-test-key-0001" },
          ),
        (err) => err instanceof ApiError && err.kind === "timeout",
      );
      assert.equal(fetchCount, 1);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});

describe("RBAC visibility & state gating", () => {
  it("gates takeover, release, and reply by permission, owner, and OPTED_OUT", () => {
    // OPERATOR on AI-owned active conversation: takeover only.
    assert.deepEqual(
      getConversationControlVisibility({
        canTakeover: true, canRelease: false, canReply: true,
        owner: "AI", state: "WAITING_FOR_CUSTOMER",
      }),
      {
        showTakeover: true,
        showRelease: false,
        canSendReply: false,
        replyDisabledReason: "Take over this conversation before sending a reply.",
      },
    );

    // OPERATOR on HUMAN-owned conversation: reply enabled, release hidden.
    assert.deepEqual(
      getConversationControlVisibility({
        canTakeover: true, canRelease: false, canReply: true,
        owner: "HUMAN", state: "HUMAN_HANDOFF",
      }),
      { showTakeover: false, showRelease: false, canSendReply: true, replyDisabledReason: null },
    );

    // MANAGER on HUMAN-owned conversation: release AND reply enabled.
    assert.deepEqual(
      getConversationControlVisibility({
        canTakeover: true, canRelease: true, canReply: true,
        owner: "HUMAN", state: "HUMAN_HANDOFF",
      }),
      { showTakeover: false, showRelease: true, canSendReply: true, replyDisabledReason: null },
    );

    // OPTED_OUT blocks ALL three controls even for ADMIN.
    const optedOut = getConversationControlVisibility({
      canTakeover: true, canRelease: true, canReply: true,
      owner: "HUMAN", state: "OPTED_OUT",
    });
    assert.equal(optedOut.showTakeover, false);
    assert.equal(optedOut.showRelease, false);
    assert.equal(optedOut.canSendReply, false);
    assert.ok(optedOut.replyDisabledReason?.toLowerCase().includes("opted out"));
  });
});

describe("Validation boundaries (0, 1, 4000, 4001 & reason 500/501)", () => {
  it("enforces trimmed reply length 1..4000", () => {
    assert.equal(validateOperatorReplyText("").valid, false);
    assert.equal(validateOperatorReplyText("   \n\t  ").valid, false);
    assert.equal(validateOperatorReplyText("a").valid, true);
    assert.equal(validateOperatorReplyText("a".repeat(OPERATOR_REPLY_MAX_LEN)).valid, true);
    assert.equal(validateOperatorReplyText("a".repeat(OPERATOR_REPLY_MAX_LEN + 1)).valid, false);
  });

  it("enforces optional takeover reason <= 500", () => {
    assert.deepEqual(validateTakeoverReason("   "), { valid: true, trimmed: null, error: null });
    assert.equal(validateTakeoverReason("x".repeat(TAKEOVER_REASON_MAX_LEN)).valid, true);
    assert.equal(validateTakeoverReason("x".repeat(TAKEOVER_REASON_MAX_LEN + 1)).valid, false);
  });
});

describe("Outcome copy, dispatch semantics, privacy & error classification", () => {
  it("surfaces prominent in-flight AI warning only when true", () => {
    const withWarn = formatTakeoverOutcome({
      conversation_id: "c1",
      owner: "HUMAN",
      owner_version: 2,
      state: "HUMAN_HANDOFF",
      cancelled_job_count: 1,
      cancelled_outbox_message_count: 2,
      in_flight_ai_message_warning: true,
      taken_over_at: "2026-12-25T10:00:00Z",
    });
    assert.ok(withWarn.summary.includes("1 pending job"));
    assert.ok(withWarn.summary.includes("2 queued outbound"));
    assert.ok(withWarn.inFlightWarning?.toLowerCase().includes("may still reach the customer"));

    const noWarn = formatTakeoverOutcome({
      conversation_id: "c1",
      owner: "HUMAN",
      owner_version: 2,
      state: "HUMAN_HANDOFF",
      cancelled_job_count: 0,
      cancelled_outbox_message_count: 0,
      in_flight_ai_message_warning: false,
      taken_over_at: "2026-12-25T10:00:00Z",
    });
    assert.equal(noWarn.inFlightWarning, null);
  });

  it("explains release does not change HUMAN_HANDOFF, revive cancelled work, or restart AI", () => {
    const msg = formatReleaseOutcome({
      conversation_id: "c1",
      owner: "AI",
      owner_version: 3,
      state: "HUMAN_HANDOFF",
      released_at: "2026-12-25T10:05:00Z",
    });
    assert.ok(msg.includes("HUMAN_HANDOFF"));
    assert.ok(msg.toLowerCase().includes("not revived"));
    assert.ok(msg.toLowerCase().includes("no immediate ai reply"));
  });

  it("distinguishes READY_TO_DISPATCH, DISPATCHED, DISPATCH_FAILED & UNKNOWN_DISPATCH accurately", () => {
    assert.ok(getDispatchOutcomeExplanation("READY_TO_DISPATCH")?.includes("READY_TO_DISPATCH"));
    assert.ok(getDispatchOutcomeExplanation("DISPATCHED")?.toLowerCase().includes("not confirmed"));
    assert.ok(getDispatchOutcomeExplanation("DISPATCH_FAILED")?.includes("DISPATCH_FAILED"));
    assert.ok(getDispatchOutcomeExplanation("UNKNOWN_DISPATCH")?.includes("UNKNOWN_DISPATCH"));
    assert.ok(OPERATOR_REPLY_PRIVACY_WARNING.toLowerCase().includes("masked for common sensitive patterns"));
  });

  it("preserves draft with exact uncertain wording on timeout/network and refreshes on 409", () => {
    const timeoutInfo = classifyMutationError(
      new ApiError({ kind: "timeout", code: "request_timeout", message: "timeout" }),
      { isReply: true },
    );
    assert.equal(timeoutInfo.isAmbiguous, true);
    assert.equal(timeoutInfo.preserveDraft, true);
    assert.equal(timeoutInfo.shouldRefresh, false);
    assert.equal(timeoutInfo.message, UNCERTAIN_SEND_MESSAGE);

    const conflict = classifyMutationError(
      new ApiError({ kind: "http", code: "conflict", status: 409, message: "conflict" }),
    );
    assert.equal(conflict.shouldRefresh, true);

    const forbidden = classifyMutationError(
      new ApiError({ kind: "http", code: "forbidden", status: 403, message: "secret" }),
    );
    assert.equal(forbidden.message.includes("secret"), false);

    // Phase 4.6D structured error code mappings.
    const mismatch = classifyMutationError(
      new ApiError({ kind: "http", code: "idempotency_key_payload_mismatch", status: 409, message: "raw" }),
    );
    assert.equal(mismatch.shouldRefresh, false);
    assert.equal(mismatch.preserveDraft, true);
    assert.ok(mismatch.message.toLowerCase().includes("different message"));

    const invalidKey = classifyMutationError(
      new ApiError({ kind: "http", code: "invalid_idempotency_key", status: 422, message: "raw" }),
    );
    assert.ok(invalidKey.message.toLowerCase().includes("idempotency key"));

    const optedOut = classifyMutationError(
      new ApiError({ kind: "http", code: "customer_opted_out", status: 409, message: "raw" }),
    );
    assert.equal(optedOut.shouldRefresh, true);
    assert.ok(optedOut.message.toLowerCase().includes("opted out"));
  });
});

describe("Phase 4.6B-R1: mutation success vs refresh failure separation", () => {
  it("preserves confirmed reply outcome, clears draft, and never shows uncertain-send when refresh throws or returns false", async () => {
    let draft = "Please expect delivery tomorrow.";
    let postCalls = 0;

    // Case A: refresh throws Error after POST succeeds.
    const resThrow = await executeMutationWithRefresh({
      mutate: async () => {
        postCalls += 1;
        return { id: "m-1", dispatch_status: "READY_TO_DISPATCH" };
      },
      refresh: async () => {
        draft = "";
        throw new Error("GET failed after POST");
      },
    });
    assert.equal(postCalls, 1);
    assert.equal(resThrow.ok, true);
    assert.equal(resThrow.refreshFailed, true);
    assert.equal(resThrow.data.dispatch_status, "READY_TO_DISPATCH");
    assert.equal(draft, "");
    const copy = getDispatchOutcomeExplanation(resThrow.data.dispatch_status);
    assert.ok(copy?.includes("READY_TO_DISPATCH"));
    assert.notEqual(copy, UNCERTAIN_SEND_MESSAGE);
    assert.ok(REFRESH_FAILED_WARNING.toLowerCase().includes("refresh"));
    assert.equal(REFRESH_FAILED_WARNING.includes("uncertain"), false);

    // Case B: refresh resolves to false (e.g. loadDetail handled GET error).
    const resFalse = await executeMutationWithRefresh({
      mutate: async () => ({ id: "m-2", dispatch_status: "READY_TO_DISPATCH" }),
      refresh: async () => false,
    });
    assert.equal(resFalse.ok, true);
    assert.equal(resFalse.refreshFailed, true);
  });

  it("preserves draft, shows exact uncertain-send message, and never repeats POST on timeout/network failure", async () => {
    let draft = "Do not lose this message";
    let postCalls = 0;
    let refreshCalls = 0;

    const res = await executeMutationWithRefresh({
      mutate: async () => {
        postCalls += 1;
        throw new ApiError({
          kind: "timeout",
          code: "request_timeout",
          message: "timed out",
        });
      },
      refresh: async () => {
        refreshCalls += 1;
      },
    });
    assert.equal(postCalls, 1);
    assert.equal(refreshCalls, 0);
    assert.equal(res.ok, false);
    const info = classifyMutationError(res.mutationError, { isReply: true });
    if (!info.preserveDraft) draft = "";
    assert.equal(draft, "Do not lose this message");
    assert.equal(info.message, UNCERTAIN_SEND_MESSAGE);
    assert.equal(info.isAmbiguous, true);
  });

  it("preserves successful takeover and release outcomes when subsequent refresh fails", async () => {
    let takeoverCalls = 0;
    const takeoverRes = await executeMutationWithRefresh({
      mutate: async () => {
        takeoverCalls += 1;
        return {
          conversation_id: "c-1",
          owner: "HUMAN",
          owner_version: 2,
          state: "HUMAN_HANDOFF",
          cancelled_job_count: 1,
          cancelled_outbox_message_count: 1,
          in_flight_ai_message_warning: true,
          taken_over_at: "2026-12-25T10:00:00Z",
        };
      },
      refresh: async () => {
        throw new Error("GET refresh 500");
      },
    });
    assert.equal(takeoverCalls, 1);
    assert.equal(takeoverRes.ok, true);
    assert.equal(takeoverRes.refreshFailed, true);
    const tOut = formatTakeoverOutcome(takeoverRes.data);
    assert.ok(tOut.summary.includes("owner v2"));
    assert.ok(tOut.inFlightWarning?.toLowerCase().includes("may still reach the customer"));

    let releaseCalls = 0;
    const releaseRes = await executeMutationWithRefresh({
      mutate: async () => {
        releaseCalls += 1;
        return {
          conversation_id: "c-1",
          owner: "AI",
          owner_version: 3,
          state: "HUMAN_HANDOFF",
          released_at: "2026-12-25T10:05:00Z",
        };
      },
      refresh: async () => false,
    });
    assert.equal(releaseCalls, 1);
    assert.equal(releaseRes.ok, true);
    assert.equal(releaseRes.refreshFailed, true);
    assert.ok(formatReleaseOutcome(releaseRes.data).includes("owner v3"));
  });
});
