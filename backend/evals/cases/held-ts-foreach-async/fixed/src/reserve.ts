import type { CartItem } from "./cart.ts";

export type Reserve = (sku: string, quantity: number) => Promise<void>;

/** Reserve every item. Resolves once all items are held, or rejects. */
export async function reserveAll(
  items: CartItem[],
  reserve: Reserve,
): Promise<void> {
  await Promise.all(
    items.map((item) => reserve(item.sku, item.quantity)),
  );
}
