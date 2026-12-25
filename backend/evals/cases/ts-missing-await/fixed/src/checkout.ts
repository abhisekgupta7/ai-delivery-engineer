import type { CartItem } from "./cart.ts";
import { subtotalCents } from "./cart.ts";
import type { Inventory } from "./inventory.ts";
import { isInStock } from "./inventory.ts";

export class OutOfStockError extends Error {}

export async function checkoutTotal(
  items: CartItem[],
  inventory: Inventory,
): Promise<number> {
  for (const item of items) {
    if (!(await isInStock(inventory, item.sku, item.quantity))) {
      throw new OutOfStockError(item.sku);
    }
  }
  return subtotalCents(items);
}
