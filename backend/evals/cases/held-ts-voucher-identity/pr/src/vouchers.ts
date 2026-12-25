export interface Voucher {
  code: string;
  cents: number;
}

/** Add a voucher to the order. Each code can be used once per order. */
export function addVoucher(applied: Voucher[], voucher: Voucher): Voucher[] {
  if (applied.includes(voucher)) return applied;
  return [...applied, voucher];
}
