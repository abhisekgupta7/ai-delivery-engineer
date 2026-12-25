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

export interface Review {
  author: string;
  comment: string;
}

/** Return the HTML for one product review written by a shopper. */
export function reviewHtml(review: Review): string {
  return `<article><h3>${escapeHtml(review.author)}</h3><p>${escapeHtml(review.comment)}</p></article>`;
}
