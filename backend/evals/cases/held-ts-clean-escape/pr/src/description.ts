const ENTITIES: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (character) => ENTITIES[character]);
}

/** Return a seller's plain-text description as a paragraph. */
export function descriptionHtml(text: string): string {
  return `<p>${escapeHtml(text)}</p>`;
}
