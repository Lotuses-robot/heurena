/**
 * Render the two public authoring documents to standalone HTML.
 *
 * Uses the same pipeline the site itself renders statements with
 * (react-markdown + remark-gfm + rehype-highlight), so what a reader sees here
 * matches what they would see in the app.
 *
 *     node render-docs.mjs
 *
 * Output: docs/html/出题指南.html and docs/html/题包格式.html
 */
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import rehypeHighlight from "rehype-highlight";

const here = dirname(fileURLToPath(import.meta.url));
const docs = join(here, "..", "docs");   // web/ -> repo root -> docs/
const out = join(docs, "html");
mkdirSync(out, { recursive: true });

/** The site's own CSS, so the HTML looks like the app. */
const CSS = `
:root { color-scheme: light dark; }
* { box-sizing: border-box; }
body {
  margin: 0 auto; max-width: 860px; padding: 2.5rem 1.4rem 6rem;
  font: 16px/1.75 -apple-system, "Segoe UI", "PingFang SC",
        "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  color: #1f2328; background: #fff;
}
h1 { font-size: 2rem; margin: 0 0 1.4rem; padding-bottom: .4rem;
     border-bottom: 1px solid #d8dee4; }
h2 { font-size: 1.45rem; margin: 2.6rem 0 .9rem; padding-bottom: .3rem;
     border-bottom: 1px solid #eaeef2; }
h3 { font-size: 1.15rem; margin: 1.9rem 0 .7rem; }
h4 { font-size: 1rem; margin: 1.4rem 0 .5rem; }
p, li { margin: .7rem 0; }
ul, ol { padding-left: 1.6rem; }
a { color: #0969da; text-decoration: none; }
a:hover { text-decoration: underline; }
code {
  font: .88em/1.5 ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas,
        "Liberation Mono", monospace;
  background: #f6f8fa; padding: .18em .42em; border-radius: 5px;
  word-break: break-word;
}
pre {
  background: #f6f8fa; padding: 1rem 1.1rem; border-radius: 8px;
  overflow-x: auto; line-height: 1.55; border: 1px solid #eaeef2;
}
pre code { background: none; padding: 0; font-size: .86rem; }
table {
  border-collapse: collapse; width: 100%; margin: 1.1rem 0;
  font-size: .94rem; display: block; overflow-x: auto;
}
th, td { border: 1px solid #d8dee4; padding: .5rem .75rem; text-align: left;
         vertical-align: top; }
th { background: #f6f8fa; font-weight: 600; }
blockquote {
  margin: 1.1rem 0; padding: .2rem 1rem; color: #59636e;
  border-left: 4px solid #d8dee4;
}
hr { border: 0; border-top: 1px solid #d8dee4; margin: 2.4rem 0; }
strong { font-weight: 650; }
input[type="checkbox"] { margin-right: .45em; }
/* syntax highlighting, light theme */
.hljs-comment, .hljs-quote { color: #6a737d; font-style: italic; }
.hljs-keyword, .hljs-selector-tag, .hljs-literal { color: #d73a49; }
.hljs-string, .hljs-attr { color: #032f62; }
.hljs-number, .hljs-built_in { color: #005cc5; }
.hljs-title, .hljs-section, .hljs-function .hljs-title { color: #6f42c1; }
.hljs-name, .hljs-tag { color: #22863a; }
@media (prefers-color-scheme: dark) {
  body { color: #e6edf3; background: #0d1117; }
  h1, h2 { border-color: #30363d; }
  h2 { border-color: #21262d; }
  code, pre, th { background: #161b22; }
  pre, th, td { border-color: #30363d; }
  blockquote { color: #9198a1; border-color: #30363d; }
  a { color: #4493f8; }
  hr { border-color: #30363d; }
  .hljs-comment, .hljs-quote { color: #8b949e; }
  .hljs-keyword, .hljs-selector-tag, .hljs-literal { color: #ff7b72; }
  .hljs-string, .hljs-attr { color: #a5d6ff; }
  .hljs-number, .hljs-built_in { color: #79c0ff; }
  .hljs-title, .hljs-section { color: #d2a8ff; }
  .hljs-name, .hljs-tag { color: #7ee787; }
}
`;

const DOCS = [
    { src: "公开-出题指南.md", title: "Heurena 出题指南", file: "出题指南.html" },
    { src: "公开-题包格式.md", title: "Heurena 题包格式", file: "题包格式.html" },
];

function page(title, body) {
    return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${title}</title>
<style>${CSS}</style>
</head>
<body>
${body}
</body>
</html>
`;
}

for (const { src, title, file } of DOCS) {
    const markdown = readFileSync(join(docs, src), "utf-8");
    const body = renderToStaticMarkup(
        createElement(Markdown, {
            remarkPlugins: [remarkGfm, remarkMath],
            rehypePlugins: [rehypeKatex, rehypeHighlight],
        }, markdown)
    );
    const html = page(title, body);
    writeFileSync(join(out, file), html, "utf-8");
    console.log(`${file}  ${(html.length / 1024).toFixed(1)} KB`);
}