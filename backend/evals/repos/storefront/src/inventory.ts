export interface Inventory {
  available(sku: string): Promise<number>;
}

export async function isInStock(
  inventory: Inventory,
  sku: string,
  quantity: number,
): Promise<boolean> {
  return (await inventory.available(sku)) >= quantity;
}
