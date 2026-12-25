import assert from "node:assert/strict";
import { groupBySeller } from "./src/groups.ts";

const item = (sku: string, sellerId: string) => ({ sku, sellerId, priceCents: 1, quantity: 1 });
const groups = groupBySeller([item("a", "s1"), item("b", "s2"), item("c", "s1")]);
assert.deepEqual([...groups.keys()], ["s1", "s2"]);
assert.deepEqual(groups.get("s1")!.map((entry) => entry.sku), ["a", "c"]);
