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
