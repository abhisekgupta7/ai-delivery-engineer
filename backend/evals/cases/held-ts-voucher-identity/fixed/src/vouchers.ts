export interface Voucher {
  code: string;
  cents: number;
}

/** Add a voucher to the order. Each code can be used once per order. */
export function addVoucher(applied: Voucher[], voucher: Voucher): Voucher[] {
  if (applied.some((entry) => entry.code === voucher.code)) return applied;
  return [...applied, voucher];
}
