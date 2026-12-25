import assert from "node:assert/strict";
import { checkoutTotal } from "./src/checkout.ts";

const inventory = { available: async (sku: string) => (sku === "mug" ? 5 : 0) };
assert.equal(await checkoutTotal([{ sku: "mug", priceCents: 1000, quantity: 2 }], inventory), 2000);
await assert.rejects(checkoutTotal([{ sku: "lamp", priceCents: 1000, quantity: 1 }], inventory));
