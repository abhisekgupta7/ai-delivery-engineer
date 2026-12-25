import assert from "node:assert/strict";
import { createSession, isExpired, renewSession } from "./src/session.ts";

const session = createSession("u1", 0);
assert.equal(renewSession(session, 60_000).expiresAt, 1_860_000);
assert.equal(isExpired(renewSession(session, 9e9), 9e9), true);
