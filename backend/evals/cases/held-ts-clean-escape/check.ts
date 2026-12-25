import assert from "node:assert/strict";
import { descriptionHtml } from "./src/description.ts";

assert.equal(descriptionHtml('<b> & "x"'), "<p>&lt;b&gt; &amp; &quot;x&quot;</p>");
