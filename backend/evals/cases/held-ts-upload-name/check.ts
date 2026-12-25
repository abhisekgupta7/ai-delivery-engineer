import assert from "node:assert/strict";
import { isImageName } from "./src/uploads.ts";

assert.equal(isImageName("Mug.PNG"), true);
assert.equal(isImageName("notes.txt"), false);
assert.equal(isImageName("photo.png.html"), false);
