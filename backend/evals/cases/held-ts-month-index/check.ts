import assert from "node:assert/strict";
import { monthStart } from "./src/months.ts";

assert.equal(monthStart("2026-03").toISOString(), "2026-03-01T00:00:00.000Z");
assert.equal(monthStart("2026-12").toISOString(), "2026-12-01T00:00:00.000Z");
