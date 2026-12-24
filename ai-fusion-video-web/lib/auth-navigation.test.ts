import assert from "node:assert/strict";
import test from "node:test";
import { AUTH_SUCCESS_DURATION_MS, getPostLoginRedirect, scheduleAuthCompletion } from "./auth-navigation";

test("successful authentication completes once even when the animation never reports completion", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let completions = 0;
  scheduleAuthCompletion(() => { completions += 1; }, false);
  t.mock.timers.tick(AUTH_SUCCESS_DURATION_MS - 1);
  assert.equal(completions, 0);
  t.mock.timers.tick(1);
  assert.equal(completions, 1);
  t.mock.timers.tick(AUTH_SUCCESS_DURATION_MS);
  assert.equal(completions, 1);
});

test("unmount or success cancellation prevents delayed navigation", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let completions = 0;
  const cancel = scheduleAuthCompletion(() => { completions += 1; }, false);
  cancel();
  t.mock.timers.tick(AUTH_SUCCESS_DURATION_MS);
  assert.equal(completions, 0);
});

test("reduced motion does not wait for the decorative reveal", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let completed = false;
  scheduleAuthCompletion(() => { completed = true; }, true);
  t.mock.timers.tick(0);
  assert.equal(completed, true);
});

test("post-login navigation preserves project query parameters and anchors", () => {
  assert.equal(getPostLoginRedirect("/projects?project=8#outline"), "/projects?project=8#outline");
  assert.equal(getPostLoginRedirect("/settings/profile"), "/settings/profile");
});

test("post-login navigation rejects external targets, normalized authority URLs and auth loops", () => {
  for (const value of [
    null, "", "https://example.com/", "//example.com/", "javascript:alert(1)",
    "/\\example.com/", "/\n/example.com/", "/a/..//example.com/", "/a/%2e%2e//example.com/",
    "/login", "/login?redirect=/login", "/register", "/setup", "/forgot-password", "/a/../login",
  ]) {
    assert.equal(getPostLoginRedirect(value), "/dashboard", String(value));
  }
});
