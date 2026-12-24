import assert from "node:assert/strict";
import test from "node:test";
import { NextRequest } from "next/server";
import { proxy } from "../proxy";

test("unauthenticated project deep links retain the requested project after login", () => {
  const response = proxy(new NextRequest("http://localhost:8091/projects?project=8"));
  const target = new URL(response.headers.get("location")!);
  assert.equal(target.pathname, "/login");
  assert.equal(target.searchParams.get("redirect"), "/projects?project=8");
});

test("authenticated navigation still passes the protected route", () => {
  const response = proxy(new NextRequest("http://localhost:8091/projects?project=8", {
    headers: { cookie: "auth-token=test-session" },
  }));
  assert.equal(response.headers.get("location"), null);
  assert.equal(response.headers.get("x-middleware-next"), "1");
});
