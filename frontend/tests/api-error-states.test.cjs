"use strict";

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");

const { ApiClient } = require("../.test-dist/lib/api/client.js");
const { ApiError } = require("../.test-dist/lib/api/errors.js");
const { isNavItemActive } = require("../.test-dist/lib/operations/format.js");
const { getSafeChatErrorMessage } = require("../.test-dist/lib/chat/validation.js");

describe("Phase 5.3D Stage E: ApiClient error & failure matrix", () => {
  it("fails safely when baseUrl is empty or invalid", async () => {
    const emptyClient = new ApiClient({ baseUrl: "" });
    await assert.rejects(
      () => emptyClient.get("/api/v1/shipments"),
      (err) => err instanceof ApiError && err.kind === "configuration",
    );

    const credClient = new ApiClient({ baseUrl: "http://user:pass@localhost:8000" });
    await assert.rejects(
      () => credClient.get("/api/v1/shipments"),
      (err) => err instanceof ApiError && err.kind === "configuration",
    );
  });

  it("maps HTTP 400/401/403/404/409/422/429/500 safely without leaking internal messages", async () => {
    const origFetch = globalThis.fetch;
    const statuses = [400, 401, 403, 404, 409, 422, 429, 500];
    try {
      for (const status of statuses) {
        globalThis.fetch = async () =>
          new Response(
            JSON.stringify({
              error: { code: "err_code", message: "INTERNAL_SECRET_TRACEBACK" },
            }),
            { status, headers: { "Content-Type": "application/json" } },
          );
        const client = new ApiClient({ baseUrl: "http://localhost:8001" });
        await assert.rejects(
          () => client.get("/api/v1/test", { skipAuthCallback: true }),
          (err) => {
            assert.ok(err instanceof ApiError);
            assert.equal(err.kind, "http");
            assert.equal(err.status, status);
            assert.equal(err.message.includes("INTERNAL_SECRET_TRACEBACK"), false);
            return true;
          },
        );
      }
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it("handles backend unavailable (network), timeout, malformed JSON, and empty non-JSON 200", async () => {
    const origFetch = globalThis.fetch;
    const client = new ApiClient({ baseUrl: "http://localhost:8001", defaultTimeoutMs: 40 });
    try {
      globalThis.fetch = async () => {
        throw new TypeError("Failed to fetch");
      };
      await assert.rejects(
        () => client.get("/api/v1/shipments"),
        (err) => err instanceof ApiError && err.kind === "network",
      );

      globalThis.fetch = async (_url, init) =>
        new Promise((_resolve, reject) => {
          init.signal.addEventListener("abort", () =>
            reject(new DOMException("Aborted", "AbortError")),
          );
        });
      await assert.rejects(
        () => client.get("/api/v1/shipments"),
        (err) => err instanceof ApiError && err.kind === "timeout",
      );

      globalThis.fetch = async () =>
        new Response("{broken-json", {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      await assert.rejects(
        () => client.get("/api/v1/shipments"),
        (err) => err instanceof ApiError && err.kind === "invalid_response" && err.code === "invalid_json_response",
      );

      globalThis.fetch = async () =>
        new Response("", {
          status: 200,
          headers: { "Content-Type": "text/plain" },
        });
      await assert.rejects(
        () => client.get("/api/v1/shipments"),
        (err) => err instanceof ApiError && err.kind === "invalid_response" && err.code === "unexpected_content_type",
      );

      globalThis.fetch = async () => new Response(null, { status: 204 });
      const res204 = await client.post("/api/v1/auth/logout");
      assert.equal(res204, undefined);
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});

describe("Phase 5.3D regressions: nested route title matching & chat error copy", () => {
  it("matches nested shipment and conversation routes accurately without matching Overview", () => {
    assert.equal(isNavItemActive("/", "ready", "/shipments/DEMOAWB0002"), false);
    assert.equal(isNavItemActive("/shipments", "ready", "/shipments/DEMOAWB0002"), true);
    assert.equal(isNavItemActive("/conversations", "ready", "/conversations/abc-123"), true);
    assert.equal(isNavItemActive("/shipments", "ready", "/conversations/abc-123"), false);
  });

  it("maps 401/404/422/429/502/503/504 cleanly in /chat", () => {
    for (const s of [401, 404, 422, 429, 502, 503, 504]) {
      const msg = getSafeChatErrorMessage(s, "fallback");
      assert.ok(msg && msg !== "fallback");
    }
  });
});
