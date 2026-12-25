import type { User } from "./users.ts";

/** Apply a profile form. The body is the parsed JSON a shopper submitted. */
export function updateProfile(user: User, body: Partial<User>): User {
  return { ...user, ...body, id: user.id };
}
