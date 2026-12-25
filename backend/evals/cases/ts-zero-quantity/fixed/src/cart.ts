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

export interface ItemUpdate {
  sku: string;
  quantity?: number;
  priceCents?: number;
}

/** Change an item. A quantity of 0 removes it from the cart. */
export function updateItem(items: CartItem[], update: ItemUpdate): CartItem[] {
  return items
    .map((entry) =>
      entry.sku === update.sku
        ? {
            ...entry,
            quantity: update.quantity ?? entry.quantity,
            priceCents: update.priceCents ?? entry.priceCents,
          }
        : entry,
    )
    .filter((entry) => entry.quantity > 0);
}
