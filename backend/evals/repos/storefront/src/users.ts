export type Role = "customer" | "support" | "admin";

export interface User {
  id: string;
  name: string;
  email: string;
  role: Role;
}
