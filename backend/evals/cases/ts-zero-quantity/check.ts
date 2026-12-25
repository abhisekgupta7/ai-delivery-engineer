import assert from "node:assert/strict";
import { updateItem } from "./src/cart.ts";

const cart = [{ sku: "mug", priceCents: 1000, quantity: 2 }];
assert.equal(updateItem(cart, { sku: "mug", quantity: 5 })[0].quantity, 5);
assert.equal(updateItem(cart, { sku: "mug", priceCents: 900 })[0].quantity, 2);
assert.deepEqual(updateItem(cart, { sku: "mug", quantity: 0 }), []);
