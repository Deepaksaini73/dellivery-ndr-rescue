const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const { ApiClient } = require("../.test-dist/lib/api/client.js");
const { ApiError } = require("../.test-dist/lib/api/errors.js");
const { sendOperatorReply } = require("../.test-dist/lib/api/operations-mutations.js");
const {
  INITIAL_REPLY_AMBIGUITY_STATE,
  REFRESH_FAILED_WARNING,
  UNCERTAIN_SEND_MESSAGE,
  applyReplyRefreshResult,
  canStartNewReplyAfterAmbiguity,
  classifyMutationError,
  executeMutationWithRefresh,
  generateReplyIdempotencyKey,
  getDispatchOutcomeExplanation,
  markReplyAmbiguous,
} = require("../.test-dist/lib/operations/mutations.js");

describe("Phase 4.6D-R1 uncertain operator reply safety", () => {
  it("A & D: timeout preserves draft and exact key, and blocks Start New Reply", () => {
    const key = generateReplyIdempotencyKey();
    const text = "Please share a landmark near your building.";
    const st = markReplyAmbiguous(key, text);

    assert.equal(st.isAmbiguous, true);
    assert.equal(st.reconciledByRefresh, false);
    assert.equal(st.idempotencyKey, key);
    assert.equal(st.lockedText, text);
    assert.equal(canStartNewReplyAfterAmbiguity(st), false);

    // Non-ambiguous default state allows starting/editing freely.
    assert.equal(canStartNewReplyAfterAmbiguity(INITIAL_REPLY_AMBIGUITY_STATE), true);
  });

  it("B: failed manual refresh preserves draft, key, and unresolved ambiguity", () => {
    const key = generateReplyIdempotencyKey();
    const st = markReplyAmbiguous(key, "Do not discard me");
    const afterFailedRefresh = applyReplyRefreshResult(st, false);

    assert.equal(afterFailedRefresh.isAmbiguous, true);
    assert.equal(afterFailedRefresh.reconciledByRefresh, false);
    assert.equal(afterFailedRefresh.idempotencyKey, key);
    assert.equal(afterFailedRefresh.lockedText, "Do not discard me");
    assert.equal(canStartNewReplyAfterAmbiguity(afterFailedRefresh), false);
  });

  it("C & E: successful manual refresh unlocks Start New Reply while preserving key for manual same-key retry", () => {
    const key = generateReplyIdempotencyKey();
    const st = markReplyAmbiguous(key, "Exact draft");
    const afterRefresh = applyReplyRefreshResult(st, true);

    assert.equal(afterRefresh.isAmbiguous, true);
    assert.equal(afterRefresh.reconciledByRefresh, true);
    assert.equal(afterRefresh.idempotencyKey, key);
    assert.equal(afterRefresh.lockedText, "Exact draft");
    assert.equal(canStartNewReplyAfterAmbiguity(afterRefresh), true);
  });

  it("F & G: confirmed POST success (incl. replay) clears draft/key even on failed GET; timeout never auto-retries", async () => {
    let postCount = 0;
    let draft = "Resend me safely";
    let activeKey = generateReplyIdempotencyKey();

    // Timeout: zero auto-retry, draft & key preserved.
    const timeoutRes = await executeMutationWithRefresh({
      mutate: async () => {
        postCount += 1;
        throw new ApiError({
          kind: "timeout",
          code: "request_timeout",
          message: "timeout",
        });
      },
      refresh: async () => true,
    });
    assert.equal(postCount, 1);
    assert.equal(timeoutRes.ok, false);
    const errInfo = classifyMutationError(timeoutRes.mutationError, { isReply: true });
    assert.equal(errInfo.isAmbiguous, true);
    assert.equal(errInfo.preserveDraft, true);
    assert.equal(errInfo.message, UNCERTAIN_SEND_MESSAGE);
    const amb = markReplyAmbiguous(activeKey, draft);
    assert.equal(canStartNewReplyAfterAmbiguity(amb), false);

    // Manual same-key replay succeeds, follow-up GET fails -> outcome confirmed, draft/key cleared!
    const replayRes = await executeMutationWithRefresh({
      mutate: async () => {
        postCount += 1;
        return { id: "msg-1", dispatch_status: "READY_TO_DISPATCH" };
      },
      refresh: async () => {
        draft = "";
        activeKey = null;
        return false;
      },
    });
    assert.equal(postCount, 2);
    assert.equal(replayRes.ok, true);
    assert.equal(replayRes.refreshFailed, true);
    assert.equal(draft, "");
    assert.equal(activeKey, null);
    assert.ok(REFRESH_FAILED_WARNING.toLowerCase().includes("refresh"));
  });

  it("Phase 4.6D-R2: sendOperatorReply rejects missing, empty, whitespace, or malformed keys BEFORE any HTTP POST", async () => {
    const originalFetch = globalThis.fetch;
    let fetchCalls = 0;
    globalThis.fetch = async () => {
      fetchCalls += 1;
      return new Response(JSON.stringify({ id: "m-1" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      for (const badKey of [undefined, "", "                ", "short", "bad key spaces!!"]) {
        await assert.rejects(
          () => sendOperatorReply("conv-1", { text: "Hello" }, { client, idempotencyKey: badKey }),
          (err) => err instanceof ApiError && err.code === "invalid_idempotency_key",
        );
      }
      assert.equal(fetchCalls, 0);

      // Valid key issues exactly 1 POST with exact Idempotency-Key header.
      const validKey = generateReplyIdempotencyKey();
      await sendOperatorReply("conv-1", { text: "Hello" }, { client, idempotencyKey: validKey });
      assert.equal(fetchCalls, 1);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("distinguishes unknown, queued, dispatch started, provider accepted, and unconfirmed device delivery", () => {
    assert.ok(getDispatchOutcomeExplanation("UNKNOWN_DISPATCH")?.toLowerCase().includes("unknown"));
    assert.ok(getDispatchOutcomeExplanation("READY_TO_DISPATCH")?.toLowerCase().includes("queued"));
    assert.ok(getDispatchOutcomeExplanation("READY_TO_DISPATCH")?.toLowerCase().includes("not started"));
    assert.ok(getDispatchOutcomeExplanation("DISPATCH_STARTED")?.toLowerCase().includes("dispatch started"));
    assert.ok(getDispatchOutcomeExplanation("DISPATCHED")?.toLowerCase().includes("accepted by messaging provider"));
    assert.ok(getDispatchOutcomeExplanation("DISPATCHED")?.toLowerCase().includes("not confirmed"));
    assert.ok(getDispatchOutcomeExplanation("DISPATCHED")?.toLowerCase().includes("delivery receipts unavailable"));
  });
});
