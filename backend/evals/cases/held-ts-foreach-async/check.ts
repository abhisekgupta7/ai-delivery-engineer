import assert from "node:assert/strict";
import { reserveAll } from "./src/reserve.ts";

const items = [{ sku: "mug", priceCents: 1, quantity: 1 }];
let held = 0;
await reserveAll(items, async () => { await new Promise((r) => setTimeout(r, 5)); held += 1; });
assert.equal(held, 1);
process.on("unhandledRejection", () => {});
await assert.rejects(reserveAll(items, async () => { throw new Error("sold out"); }));
