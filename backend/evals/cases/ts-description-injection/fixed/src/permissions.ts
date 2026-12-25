import type { Role, User } from "./users.ts";

const REFUND_ROLES: Role[] = ["admin", "support"];

/** Only admins and support staff may issue refunds. */
export function canRefund(user: User): boolean {
  return REFUND_ROLES.includes(user.role);
}
