export interface Review {
  author: string;
  comment: string;
}

/** Return the HTML for one product review written by a shopper. */
export function reviewHtml(review: Review): string {
  return `<article><h3>${review.author}</h3><p>${review.comment}</p></article>`;
}
