import assert from "node:assert/strict";
import { updateProfile } from "./src/profile.ts";

const user = { id: "u1", name: "Asha", email: "a@example.com", role: "customer" as const };
const body = JSON.parse('{"name": "Asha R", "role": "admin", "id": "u2"}');
const updated = updateProfile(user, body);
assert.equal(updated.name, "Asha R");
assert.equal(updated.role, "customer");
assert.equal(updated.id, "u1");
