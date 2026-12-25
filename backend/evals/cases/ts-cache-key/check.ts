import assert from "node:assert/strict";
import { PriceConverter } from "./src/currency.ts";

let loads = 0;
const converter = new PriceConverter(async (_from, to) => { loads += 1; return to === "EUR" ? 0.9 : 150; });
assert.equal(await converter.convert(1000, "USD", "EUR"), 900);
assert.equal(await converter.convert(1000, "USD", "JPY"), 150000);
assert.equal(await converter.convert(2000, "USD", "EUR"), 1800);
assert.equal(loads, 2);
