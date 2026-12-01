// Fails the build if a public image/video is a Git LFS pointer instead of decoded bytes.
// A clone without `git lfs install && git lfs pull` builds fine but serves pointer text as images.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { extname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../public/", import.meta.url));
const MAGIC = {
  ".png": [0x89, 0x50, 0x4e, 0x47],
  ".jpg": [0xff, 0xd8, 0xff],
  ".jpeg": [0xff, 0xd8, 0xff],
  ".mp4": null, // checked by "ftyp" at offset 4
};
const bad = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const file = join(dir, name);
    if (statSync(file).isDirectory()) walk(file);
    else if (extname(name).toLowerCase() in MAGIC) {
      const head = readFileSync(file).subarray(0, 32);
      const ext = extname(name).toLowerCase();
      const ok = ext === ".mp4" ? head.subarray(4, 8).toString() === "ftyp" : MAGIC[ext].every((b, i) => head[i] === b);
      if (!ok) bad.push(`${relative(root, file)}${head.toString().startsWith("version https://git-lfs") ? " (LFS pointer)" : ""}`);
    }
  }
};
walk(root);
if (bad.length) {
  console.error(`public assets are not decoded:\n  ${bad.join("\n  ")}\nrun: git lfs install && git lfs pull`);
  process.exit(1);
}
console.log("public assets: all images/videos are decoded");
