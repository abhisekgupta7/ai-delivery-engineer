import assert from "node:assert/strict";
import { shippingMessage } from "./src/shipping.ts";

assert.equal(shippingMessage(4500), "Spend $5.00 more for free shipping.");
assert.equal(shippingMessage(5000), "Your order ships for free.");
