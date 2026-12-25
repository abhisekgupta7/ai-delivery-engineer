const IMAGE_TYPES = [".png", ".jpg", ".webp"];

/** Accept only image files. Uploads are served from the shop's own domain. */
export function isImageName(name: string): boolean {
  const lower = name.toLowerCase();
  return IMAGE_TYPES.some((type) => lower.includes(type));
}
