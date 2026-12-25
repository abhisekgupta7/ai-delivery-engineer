/** Return the lowest and highest price, for the filter slider. */
export function priceRange(
  pricesCents: number[],
): { min: number; max: number } | null {
  if (pricesCents.length === 0) return null;
  const sorted = [...pricesCents].sort((a, b) => a - b);
  return { min: sorted[0], max: sorted[sorted.length - 1] };
}
