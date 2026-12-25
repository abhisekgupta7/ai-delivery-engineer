import type { CartItem } from "./cart.ts";

export interface SellerItem extends CartItem {
  sellerId: string;
}

/** Group items by seller, keeping the order in which they were added. */
export function groupBySeller(items: SellerItem[]): Map<string, SellerItem[]> {
  const groups = new Map<string, SellerItem[]>();
  for (const item of items) {
    const group = groups.get(item.sellerId);
    if (group) group.push(item);
    else groups.set(item.sellerId, [item]);
  }
  return groups;
}
