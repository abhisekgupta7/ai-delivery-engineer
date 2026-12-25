import assert from "node:assert/strict";
import { canRefund } from "./src/permissions.ts";

const user = (role: "admin" | "support" | "customer") => ({ id: "1", name: "A", email: "a@example.com", role });
assert.equal(canRefund(user("admin")), true);
assert.equal(canRefund(user("support")), true);
assert.equal(canRefund(user("customer")), false);
