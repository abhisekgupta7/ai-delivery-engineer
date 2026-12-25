import { formatCents } from "./format.ts";

const FREE_SHIPPING_CENTS = 5000;

/** Tell the shopper how much more to spend for free shipping. */
export function shippingMessage(subtotalCents: number): string {
  const missing = FREE_SHIPPING_CENTS - subtotalCents;
  return missing > 0
    ? `Spend ${formatCents(missing)} more for free shipping.`
    : "Your order ships for free.";
}
