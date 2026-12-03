# Heurena — 前端

React + TypeScript + Vite。`docs/前端-风格约定.md` 是风格契约，动页面前先读。

## 跑起来

```sh
npm install
npm run dev        # http://localhost:5173，/api 代理到 127.0.0.1:8081
npm run build      # tsc -b && vite build，产物在 dist/
npm run lint
```

`npm run dev` 的代理目标写死在 `vite.config.ts`（`127.0.0.1:8081`），后端换端口时改那里。

## 目录

```
src/api/        HTTP 客户端
src/pages/      路由页（题目列表、对局、提交、登录）
src/problems/   按题型分：versus（对战）、engineering（提交即评测）、shared
src/ui/         共用组件
src/lib/        工具
```

接口形状以 `docs/api.md` 为准；类型手写在 `src/problems/*/types.ts`，暂不从 OpenAPI 生成。

## 出题文档

`render-docs.mjs` 把 `docs/出题教程.md` 渲染成独立 HTML（站点同一套 markdown 管线）：

```sh
node render-docs.mjs    # 输出到 docs/html/，该目录不入库
```
