import assert from "node:assert/strict";
import { addVoucher } from "./src/vouchers.ts";

const once = addVoucher([], { code: "SAVE5", cents: 500 });
assert.equal(once.length, 1);
assert.equal(addVoucher(once, { code: "SAVE5", cents: 500 }).length, 1);
assert.equal(addVoucher(once, { code: "GIFT", cents: 100 }).length, 2);
