import { build } from "esbuild";
import { copyFile, mkdir } from "node:fs/promises";

await mkdir("dist", { recursive: true });
await build({
  entryPoints: ["src/main.jsx"],
  outfile: "dist/teacher.js",
  loader: {".woff2":"file",".woff":"file",".ttf":"file"},
  assetNames: "fonts/[name]",

  bundle: true,
  minify: true,
  target: "es2020",
  define: { "process.env.NODE_ENV": '"production"' },
});
await build({
  entryPoints: ["src/phone.jsx"],
  outfile: "dist/phone.js",
  loader: {".css":"text"},
  bundle: true,
  minify: true,
  target: "es2020",
  define: { "process.env.NODE_ENV": '"production"' },
});
await copyFile("node_modules/katex/LICENSE", "dist/KaTeX-LICENSE.txt");
await copyFile("index.html", "dist/index.html");
await copyFile("node_modules/react/LICENSE", "dist/React-LICENSE.txt");
await copyFile("node_modules/diff/LICENSE", "dist/diff-LICENSE.txt");
