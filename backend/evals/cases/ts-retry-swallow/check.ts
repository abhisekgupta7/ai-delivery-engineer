import assert from "node:assert/strict";
import { withRetry } from "./src/retry.ts";

console.warn = () => {};
let calls = 0;
assert.equal(await withRetry(async () => { calls += 1; if (calls < 3) throw new Error("no"); return "ok"; }), "ok");
await assert.rejects(withRetry(async () => { throw new Error("down"); }));
