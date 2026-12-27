const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const { ApiClient, CSRF_HEADER_NAME } = require("../.test-dist/lib/api/client.js");
const { ApiError } = require("../.test-dist/lib/api/errors.js");
const {
  canAccessNavItem,
  hasAnyPermission,
  hasPermission,
} = require("../.test-dist/lib/auth/permissions.js");
const {
  INITIAL_AUTH_STATE,
  authReducer,
  shouldRedirectFromLogin,
  shouldRedirectToLogin,
} = require("../.test-dist/lib/auth/session-state.js");
const { validateLoginForm } = require("../.test-dist/lib/auth/validation.js");

const makeUser = (overrides = {}) => ({
  id: "u-1",
  tenant_id: "t-1",
  email: "op@example.test",
  full_name: "Test Op",
  role: "OPERATOR",
  is_active: true,
  permissions: ["view_shipments", "view_conversations", "view_metrics", "takeover", "reply"],
  ...overrides,
});

describe("validateLoginForm", () => {
  it("rejects empty email and password", () => {
    const errs = validateLoginForm("   ", "");
    assert.ok(errs.email);
    assert.ok(errs.password);
  });

  it("rejects malformed email", () => {
    const errs = validateLoginForm("not-an-email", "ValidPassword!12");
    assert.ok(errs.email);
    assert.equal(errs.password, undefined);
  });

  it("accepts valid email and password", () => {
    const errs = validateLoginForm("operator@example.test", "ValidPassword!12");
    assert.deepEqual(errs, {});
  });
});

describe("RBAC permissions & navigation gating", () => {
  it("grants only listed permissions and default-denies unknown permissions", () => {
    const op = makeUser();
    assert.equal(hasPermission(op, "view_metrics"), true);
    assert.equal(hasPermission(op, "manage_operators"), false);
    assert.equal(hasPermission(op, "resolve_unknown"), false);
    assert.equal(hasPermission(op, "made_up_permission"), false);
    assert.equal(hasAnyPermission(op, ["manage_operators", "view_shipments"]), true);
    assert.equal(hasAnyPermission(op, ["manage_operators", "resolve_unknown"]), false);
  });

  it("denies inactive or null users", () => {
    assert.equal(hasPermission(null, "view_metrics"), false);
    assert.equal(hasPermission(makeUser({ is_active: false }), "view_metrics"), false);
  });

  it("gates navigation items by requiredPermission", () => {
    const settingsItem = {
      id: "settings",
      label: "Settings",
      href: "/settings",
      icon: "settings",
      status: "planned",
      requiredPermission: "manage_operators",
    };
    const op = makeUser();
    const admin = makeUser({ role: "ADMIN", permissions: ["view_metrics", "manage_operators"] });
    assert.equal(canAccessNavItem(op, settingsItem), false);
    assert.equal(canAccessNavItem(admin, settingsItem), true);
  });
});

describe("Session state machine & redirect guards", () => {
  it("transitions cleanly across hydration, login, expiry, and logout", () => {
    const user = makeUser();
    assert.equal(INITIAL_AUTH_STATE.status, "loading");

    const authed = authReducer(INITIAL_AUTH_STATE, { type: "AUTHENTICATED", user });
    assert.equal(authed.status, "authenticated");
    assert.equal(authed.user?.email, user.email);

    const expired = authReducer(authed, { type: "SESSION_EXPIRED" });
    assert.equal(expired.status, "unauthenticated");
    assert.equal(expired.user, null);
    assert.ok(expired.errorMessage?.includes("expired"));

    const loggedOut = authReducer(authed, { type: "UNAUTHENTICATED" });
    assert.equal(loggedOut.status, "unauthenticated");
    assert.equal(loggedOut.user, null);

    const errored = authReducer(INITIAL_AUTH_STATE, { type: "ERROR", message: "Network down" });
    assert.equal(errored.status, "error");
    assert.equal(errored.errorMessage, "Network down");
  });

  it("avoids redirect loops on /login", () => {
    assert.equal(shouldRedirectToLogin("unauthenticated", "/"), true);
    assert.equal(shouldRedirectToLogin("unauthenticated", "/login"), false);
    assert.equal(shouldRedirectToLogin("loading", "/"), false);
    assert.equal(shouldRedirectFromLogin("authenticated", "/login"), true);
    assert.equal(shouldRedirectFromLogin("authenticated", "/"), false);
  });
});

describe("ApiClient cookies, CSRF, 401/403 & AbortSignal", () => {
  it("includes credentials, captures CSRF in memory, attaches it only on writes, and handles 401/403", async () => {
    const originalFetch = globalThis.fetch;
    const calls = [];
    let unauthorizedTriggered = 0;

    globalThis.fetch = async (url, init) => {
      calls.push({ url: String(url), init });
      if (String(url).endsWith("/api/v1/auth/me")) {
        return new Response(JSON.stringify(makeUser()), {
          status: 200,
          headers: {
            "content-type": "application/json",
            [CSRF_HEADER_NAME]: "csrf-abc-123",
          },
        });
      }
      if (String(url).endsWith("/api/v1/protected-write")) {
        return new Response(
          JSON.stringify({ error: { code: "forbidden", message: "secret internal detail" } }),
          { status: 403, headers: { "content-type": "application/json" } },
        );
      }
      if (String(url).endsWith("/api/v1/expired")) {
        return new Response(
          JSON.stringify({ error: { code: "unauthenticated", message: "dead" } }),
          { status: 401, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(null, { status: 204 });
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      client.setUnauthorizedHandler(() => {
        unauthorizedTriggered += 1;
      });

      await client.get("/api/v1/auth/me", { skipAuthCallback: true });
      assert.equal(calls[0].init.credentials, "include");
      assert.equal(new Headers(calls[0].init.headers).get(CSRF_HEADER_NAME), null);
      assert.equal(client.getCsrfToken(), "csrf-abc-123");

      await assert.rejects(
        () => client.post("/api/v1/protected-write", { ok: true }),
        (err) => {
          assert.ok(err instanceof ApiError);
          assert.equal(err.status, 403);
          assert.ok(!err.message.includes("secret internal detail"));
          return true;
        },
      );
      assert.equal(new Headers(calls[1].init.headers).get(CSRF_HEADER_NAME), "csrf-abc-123");

      await assert.rejects(
        () => client.get("/api/v1/expired"),
        (err) => err instanceof ApiError && err.status === 401,
      );
      assert.equal(unauthorizedTriggered, 1);
      assert.equal(client.getCsrfToken(), null);

      const controller = new AbortController();
      controller.abort();
      globalThis.fetch = async () => {
        throw new DOMException("Aborted", "AbortError");
      };
      await assert.rejects(
        () => client.get("/api/v1/auth/me", { signal: controller.signal, skipAuthCallback: true }),
        (err) => err instanceof ApiError && err.isAborted === true,
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("routes requests through window.location.origin when useSameOriginProxy is enabled", async () => {
    const originalFetch = globalThis.fetch;
    const originalWindow = globalThis.window;
    const seenUrls = [];
    globalThis.window = { location: { origin: "https://demo.vercel.app" } };
    globalThis.fetch = async (url) => {
      seenUrls.push(String(url));
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    };

    try {
      const client = new ApiClient({
        baseUrl: "https://api.onrender.com",
        useSameOriginProxy: true,
      });
      await client.get("/api/v1/auth/me", { skipAuthCallback: true });
      assert.equal(seenUrls[0], "https://demo.vercel.app/api/v1/auth/me");
    } finally {
      globalThis.fetch = originalFetch;
      globalThis.window = originalWindow;
    }
  });
});
