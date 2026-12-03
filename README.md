# Heurena

启发式竞赛的竞技场：同一批实例、同一把尺子、可比较的分数。
题目可能没有正解，选手用各种方式逼近最优，平台负责测量。

## 两个仓库

| 仓库 | 是什么 |
|---|---|
| **本仓库** `heurena` | 平台本体：账号、题目、提交、匹配、调度、评分、前端 |
| [`heurena-sandbox`](https://github.com/Lotuses-robot/heurena-sandbox) | 执行层：在隔离环境里跑选手代码、编译、计资源、给出对局结果 |

两者完全解耦，只通过 HTTP 契约相连：执行层向平台拉 `GET /api/sandbox/work`、
把结果推回 `POST /api/sandbox/result`。平台不知道 `heurena-sandbox` 的内部，
执行层也不知道 Heurena 的存在——那是刻意的黑箱边界。

```
heurena/
├── docs/          改代码前要照做的文档，和出题教程
├── server/        平台 Server。Python + FastAPI
└── web/           前端。TypeScript + React，Vite
```

## 技术栈

| | |
|---|---|
| 后端 | Python + FastAPI，async 单事件循环 |
| 前端 | TypeScript + React，独立工程，Vite 构建 |
| 契约 | HTTP + JSON |

## 怎么跑

**Server**（需要 Python 3.10+，不需要 root）：

```sh
cd server
./install.sh                                        # 建 .venv，装 fastapi/uvicorn
PYTHONPATH=src .venv/bin/python -m heurena_server \
    --db /var/lib/heurena/heurena.db \
    --problems-dir ./problems \
    --port 8801
```

数据库文件不能放在 9p / 网络挂载上（SQLite 的锁与 WAL 不可靠），放在原生盘。

**前端**（需要 Node）：

```sh
cd web
npm install
npm run dev        # 5173，/api 代理到后端
```

**执行层**：见 [`heurena-sandbox`](https://github.com/Lotuses-robot/heurena-sandbox)。
它跑在 WSL / Linux 上、需要 root（碰 cgroup），装好后指向 Server 的地址。

## 出题

两种题型：**对战**（两名选手的程序互相对局，判官看谁赢）与 **工程**（候选人
提交程序，平台在一批固定实例上评测打分）。

题包不在本仓库里——题包的种子就是答案，公开就等于泄题。出题入口是
[`docs/出题教程.md`](docs/出题教程.md)，从空目录走到验证通过，两种题型各走一遍。
`server/problems/` 只标记 Server 到哪找题包。

## 文档

| 文件 | 什么时候看 |
|---|---|
| [`docs/出题教程.md`](docs/出题教程.md) | 要做一道新题 |
| [`docs/api.md`](docs/api.md) | 改任何 HTTP 接口 |
| [`docs/server-模块划分.md`](docs/server-模块划分.md) | 不确定某个 import 该不该有 |
| [`docs/server-数据模型.md`](docs/server-数据模型.md) | 动数据库 |
| [`docs/server-架构设计.md`](docs/server-架构设计.md) | 想改模块边界 |
| [`docs/前端-风格约定.md`](docs/前端-风格约定.md) | 动前端 |

## License

MIT，见 [`LICENSE`](LICENSE)。
