import assert from "node:assert/strict";
import { AttemptLimiter } from "./src/limiter.ts";

const limiter = new AttemptLimiter(2);
assert.deepEqual([1, 2, 3].map(() => limiter.tryAttempt()), [true, true, false]);
