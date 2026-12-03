# docs/

Two kinds of file here: the ones you must follow when changing code, and the
authoring guide.

## Follow these

| File | When |
|---|---|
| `server-模块划分.md` | unsure whether an import belongs; where a table lives |
| `server-数据模型.md` | changing the database |
| `server-架构设计.md` | changing module boundaries or the process model |
| `api.md` | changing any HTTP endpoint |

`api.md` is generated from the running code and checked against a live server,
so where any older description disagrees with it, `api.md` is right.

## Writing a problem

`出题教程.md` is the entry point: it walks both problem kinds (a two-player
match and a submit-and-score engineering problem) from an empty directory to a
verified pack, and every code sample in it ran in a real sandbox. Start there.

## Front-end notes

`前端-风格约定.md` is the style contract for `web/`; read it before touching a
page or component.

## Not here

This repository holds the platform, not its design history. The decision logs,
the per-feature design batches, the incident write-ups, and the deployment notes
for the author's own server live outside it; what remains is what a reader needs
to build against the current code.
