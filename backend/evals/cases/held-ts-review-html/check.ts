import assert from "node:assert/strict";
import { reviewHtml } from "./src/reviews.ts";

assert.match(reviewHtml({ author: "Asha", comment: "Great mug" }), /Great mug/);
const html = reviewHtml({ author: "<b>x</b>", comment: "<script>alert(1)</script>" });
assert.doesNotMatch(html, /<script|<b>/);
