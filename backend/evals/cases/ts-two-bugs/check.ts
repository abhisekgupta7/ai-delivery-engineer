import assert from "node:assert/strict";
import { applyVoucher } from "./src/cart.ts";
import { createSession, minutesLeft } from "./src/session.ts";

assert.equal(minutesLeft(createSession("u1", 0), 0), 30);
assert.equal(minutesLeft(createSession("u1", 0), 9e9), 0);
const cart = [{ sku: "mug", priceCents: 1000, quantity: 1 }];
assert.equal(applyVoucher(cart, 400), 600);
assert.equal(applyVoucher(cart, 5000), 0);
