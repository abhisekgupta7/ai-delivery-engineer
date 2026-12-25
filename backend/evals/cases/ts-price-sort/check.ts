import assert from "node:assert/strict";
import { priceRange } from "./src/filter.ts";

assert.deepEqual(priceRange([900, 10000, 2500]), { min: 900, max: 10000 });
assert.equal(priceRange([]), null);
