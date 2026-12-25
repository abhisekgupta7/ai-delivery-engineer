/**
 * Return where to send a shopper after login. The target comes from the
 * "next" query parameter and must stay on this site.
 */
export function loginRedirect(target: string | null): string {
  if (target && /^\/(?![\\/])/.test(target)) return target;
  return "/account";
}
