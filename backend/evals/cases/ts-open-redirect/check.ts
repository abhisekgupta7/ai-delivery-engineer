import assert from "node:assert/strict";
import { loginRedirect } from "./src/redirect.ts";

const host = (path: string) => new URL(path, "https://shop.example").host;
assert.equal(loginRedirect("/orders/42?tab=items"), "/orders/42?tab=items");
assert.equal(host(loginRedirect("//evil.example")), "shop.example");
assert.equal(host(loginRedirect("https://evil.example")), "shop.example");
assert.equal(loginRedirect(null), "/account");
