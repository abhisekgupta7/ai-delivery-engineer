export interface CartItem {
  sku: string;
  priceCents: number;
  quantity: number;
}

export function subtotalCents(items: CartItem[]): number {
  return items.reduce(
    (total, item) => total + item.priceCents * item.quantity,
    0,
  );
}

export function addItem(items: CartItem[], item: CartItem): CartItem[] {
  const existing = items.find((entry) => entry.sku === item.sku);
  if (!existing) return [...items, item];
  return items.map((entry) =>
    entry.sku === item.sku
      ? { ...entry, quantity: entry.quantity + item.quantity }
      : entry,
  );
}

/** Take a fixed amount off the cart. A total can never be negative. */
export function applyVoucher(items: CartItem[], voucherCents: number): number {
  return Math.max(0, subtotalCents(items) - voucherCents);
}
