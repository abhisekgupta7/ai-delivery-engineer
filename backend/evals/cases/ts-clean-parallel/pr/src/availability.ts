import type { CartItem } from "./cart.ts";
import type { Inventory } from "./inventory.ts";

/** Return the SKUs that can no longer be bought in the chosen quantity. */
export async function unavailableSkus(
  items: CartItem[],
  inventory: Inventory,
): Promise<string[]> {
  const available = await Promise.all(
    items.map((item) => inventory.available(item.sku)),
  );
  return items
    .filter((item, index) => available[index] < item.quantity)
    .map((item) => item.sku);
}
