"use strict";

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");

const {
  validateChatSetup,
  validateChatMessage,
  getSafeChatErrorMessage,
} = require("../.test-dist/lib/chat/validation.js");
const {
  startEvalConversation,
  sendEvalMessage,
  fetchEvalConversationContext,
  publicChatApiClient,
} = require("../.test-dist/lib/api/chat.js");

describe("Customer /chat validation helpers", () => {
  it("rejects empty AWB, overlong AWB, and blank TMS API key", () => {
    const empty = validateChatSetup("   ", "  ");
    assert.equal(empty.valid, false);
    assert.ok(empty.errors.awb);
    assert.ok(empty.errors.tmsApiKey);

    const longAwb = validateChatSetup("A".repeat(65), "valid-key");
    assert.equal(longAwb.valid, false);
    assert.ok(longAwb.errors.awb);

    const ok = validateChatSetup("  DL12345  ", "  eval-secret-key  ");
    assert.equal(ok.valid, true);
    assert.equal(ok.awb, "DL12345");
    assert.equal(ok.tmsApiKey, "eval-secret-key");
  });

  it("validates English, Hindi, and Hinglish messages and rejects empty/overlong", () => {
    assert.equal(validateChatMessage("   ").valid, false);
    assert.equal(validateChatMessage("x".repeat(4001)).valid, false);
    assert.equal(validateChatMessage("Kal afternoon deliver kar dena").valid, true);
    assert.equal(validateChatMessage("कृपया कल सुबह डिलीवर करें").valid, true);
  });

  it("maps HTTP statuses to safe customer-facing error copy", () => {
    assert.match(getSafeChatErrorMessage(401, "x"), /rejected/i);
    assert.match(getSafeChatErrorMessage(404, "x"), /No open NDR/i);
    assert.match(getSafeChatErrorMessage(429, "x"), /Too many requests/i);
    assert.match(getSafeChatErrorMessage(502, "x"), /delivery service/i);
    assert.equal(getSafeChatErrorMessage(418, "Fallback"), "Fallback");
  });
});

describe("Public customer chat API client", () => {
  it("posts exact /api/eval payloads with credentials omit, no-store, and no key in URL", async () => {
    const calls = [];
    const origFetch = global.fetch;
    publicChatApiClient.setCsrfToken("should-not-matter");

    global.fetch = async (url, init) => {
      calls.push({ url: String(url), init });
      if (String(url).endsWith("/api/eval/conversations")) {
        return new Response(
          JSON.stringify({
            conversation_id: "11111111-1111-1111-1111-111111111111",
            messages: [{ text: "Namaste! How can I help?" }],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (String(url).endsWith("/context")) {
        return new Response(
          JSON.stringify({
            conversation_id: "11111111-1111-1111-1111-111111111111",
            awb: "AWBSYNC01",
            brand_name: "DemoBrand",
            customer_name: null,
            customer_phone_masked: "******",
            city: "Jaipur",
            pincode_masked: "****01",
            ndr_reason_code: "COD_NOT_READY",
            attempt_no: 1,
            payment_mode: "COD",
            cod_amount_inr: 799,
            items: [],
            detected_language: "hinglish",
            state: "WAITING_FOR_CUSTOMER",
            owner: "AI",
            workflow: {
              active_intent: null,
              workflow_state: "WAITING_FOR_CUSTOMER",
              collected_date: null,
              collected_slot: null,
              missing_fields: [],
              last_successful_action: null,
            },
            messages: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ messages: [{ text: "Got it, scheduled for tomorrow." }] }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    try {
      const created = await startEvalConversation({
        awb: " AWBSYNC01 ",
        tms_api_key: " eval-top-secret-key ",
      });
      assert.equal(created.conversation_id, "11111111-1111-1111-1111-111111111111");
      assert.equal(created.messages[0].text, "Namaste! How can I help?");

      const reply = await sendEvalMessage(created.conversation_id, {
        text: " Kal morning bhejna ",
      });
      assert.equal(reply.messages[0].text, "Got it, scheduled for tomorrow.");

      assert.equal(calls.length, 2);
      assert.ok(calls[0].url.endsWith("/api/eval/conversations"));
      assert.equal(calls[0].url.includes("eval-top-secret-key"), false);
      assert.equal(calls[0].init.credentials, "omit");
      assert.equal(calls[0].init.cache, "no-store");
      assert.deepEqual(JSON.parse(calls[0].init.body), {
        awb: "AWBSYNC01",
        tms_api_key: "eval-top-secret-key",
      });

      assert.ok(
        calls[1].url.endsWith(
          "/api/eval/conversations/11111111-1111-1111-1111-111111111111/messages",
        ),
      );
      assert.equal(calls[1].init.credentials, "omit");
      assert.deepEqual(JSON.parse(calls[1].init.body), {
        text: "Kal morning bhejna",
      });
      const ctx = await fetchEvalConversationContext(created.conversation_id);
      assert.equal(ctx.awb, "AWBSYNC01");
      assert.equal(calls.length, 3);
      assert.ok(
        calls[2].url.endsWith(
          "/api/eval/conversations/11111111-1111-1111-1111-111111111111/context",
        ),
      );
      assert.equal(calls[2].init.credentials, "omit");
      assert.equal(calls[2].init.cache, "no-store");
    } finally {
      global.fetch = origFetch;
      publicChatApiClient.setCsrfToken(null);
    }
  });
});
