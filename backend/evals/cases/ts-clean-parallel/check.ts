import assert from "node:assert/strict";
import { unavailableSkus } from "./src/availability.ts";

const inventory = { available: async (sku: string) => (sku === "mug" ? 5 : 0) };
const items = ["mug", "lamp"].map((sku) => ({ sku, priceCents: 1, quantity: 1 }));
assert.deepEqual(await unavailableSkus(items, inventory), ["lamp"]);
