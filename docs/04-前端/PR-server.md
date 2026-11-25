# PR · Server：`/work` 载荷、model.bin、题包迁移、前端

> 分支 `refactor/isolate-eval`，基线 `master`（`a1d2de2`）。
> 配套 PR 在另一个仓库：`heurena-execution` 同名分支（7 个 commit）。
> **未合并，未 push。**
>
> 最后更新：2026-11-25 深夜。

---

## 一、这个 PR 做了什么

五件事，按依赖顺序：

1. **`/work` 载荷重设计**——玩家代码只剩一个入口，顺带修掉 Z1。
2. **`model.bin`**——上传、配额（按赛道）、清理、派发引用、三个读接口的字段。
3. **题包迁移到新接口**——两个 judge 各减 100 行上下。
4. **前端**——multipart 上传、配额可视化、rating/r15 折线图。
5. **验收查出的修复**——`--models-dir`、基线勘误。

**27 个 commit，67 个文件，+8230 / −1216。**

---

## 二、逐 commit

### 基线与契约（做之前先立判据）

| hash | 内容 |
|---|---|
| `622c115` | **对拍基线**：迁移前录的 14 行真 verdict。`unisolate` 删掉之后录不了了 |
| `2ecbe78` | 队 D 简报 |

### Server 骨架

| hash | 内容 |
|---|---|
| `e88662d` | `meta.json` 的 `limits` 取代 `totalMemoryMb` / `languageMemMb` |
| `f56b341` | `/work` 改成契约 §1.1；**Z1 修复** |
| `64587bc` | model.bin 上传、配额、清理、`modelRef` |
| `104ef06` | model 落盘归组装点，`versus` 不 import `dispatch` |
| `7565ed9` | 契约补 `players.*.resources`，修正 `evaluationWallMs` 的自相矛盾 |
| `221eb75` | **跨仓库接缝测试** |
| `7fe23e9` | 并行实现台账 |
| `98490f7` | 内存表一致性测试改成反向断言 |
| `e3734f3` | 契约五处缺口 + 语言表测试重写 |

### 题包与测试

| hash | 内容 |
|---|---|
| `1d788aa` | 两个 judge 改成 `spawn(side)`（队 D） |
| `f8dd820` | 出题指南重写（队 D） |
| `b36c051` | 限额测试改从 `meta.json` 读 |
| `f1cd278` | 两个 `rpc_client` 桩补 `CompileFailed`，修 `report.entries` 笔误 |
| `52651f9` | 旧接口测试按新契约重写，687 全绿 |

### 验收之后的修复

| hash | 内容 |
|---|---|
| `fd62054` | 接口变更汇总 + 前端清单 |
| `c0cfd35` | **模型信息接进两个读接口**；代码上限补上理由 |
| `dbe94f7` | 前端清单更新 |
| `5be70d9` | **配额改成每人每赛道**，不按题 |
| `dfeeceb` | **`--models-dir` 可配置**，目录不可写时给出可读错误 |
| `164f228` | 验收报告补修复状态 |
| `e77e500` | **基线勘误**：`player-crashes` 那两行 |
| `4c8c332` | 两份 PR 文档 + 生产事故复盘 |

### 前端

| hash | 内容 |
|---|---|
| `8c4567e` | 模型上传、配额可视化、按选手的对局曲线（13 文件，+2594/−76） |
| `5d02896` | `ratingData` 自查脚本，Node 原生跑，零依赖 |
| `0fec574` | 基线补上旧实现的实测：8/10 对 2/10 |

---

## 三、五个值得单独说的改动

### 3.1 Z1：玩家代码能覆盖 judge（安全）

**改动前**（`dispatch/api.py:176`）：

```python
files = {**pack_files, **player_files}    # 同名时玩家赢
```

今天不可利用，因为玩家只有一个固定文件名、题包禁止占用它——**保护是偶然的**。
`model.bin` 或 zip 之后玩家可以提交一个叫 `judge.py` 的文件，
**以 root 运行、在沙箱外、握着 RPC socket**。

**改动后**：`pack.judge_files()` 只从题包构建；玩家代码只有一个入口
`players.<side>.source`；不认识的玩家文件名**跳过**而不是接受。

由 `221eb75` 的跨仓库接缝测试验证——那是唯一同时读两边的测试。

### 3.2 `totalMemoryMb` 的两义性

它同时在干两件不相干的事：cgroup 天花板（要 1152）和 admission 预留
（实测 p95 只要 147），**差 7.8 倍**。第三道题就会「5 槽位 / 6 需求」永久降速。

拆成 `limits.playerMemMb` + `judgeMemMb`。

### 3.3 配额按赛道分（`5be70d9`）

用户明确要求：AI 赛道和人类赛道是两场独立竞赛，一个人在 AI 赛道用神经网络、
在人类赛道用手写启发式，让一边压另一边等于「参加两条赛道付双倍」。

改动很小，因为 `submissions.track` 早就有：查询多一个 `AND track=?`，
索引改成三列。

**不需要迁移也不需要新表**——实测最重的一份是 31 行提交，
建配额表等于为不需要优化的查询引入第二个真相来源。

**磁盘不变**：`_model_id_for` 仍按 hash 全局去重，同一份模型传到两条赛道
只存一份，但各扣各的配额。配额是「上传策略」，blob 存储是「磁盘策略」。

### 3.4 模型信息接进读接口（`c0cfd35`）

`GET /mysubmission` 加四个字段，`GET /submission/{id}` 加两个。

**为什么必须有**：设计上「不再上传沿用上一次的模型」，而配额**永不退还**——
看不见就是误操作。公开接口只给大小和哈希，**不给内容、不给 `models.id`**
（内部主键会泄漏平台存过多少个模型）。

**一个容易读错的地方**：`modelBytes` 在两个接口里含义不同。
`GET /mysubmission` 是「这条提交扣了多少配额」（沿用上次时为 0），
`GET /submission/{id}` 是「模型真实多大」（`models.size_bytes`）。

### 3.5 `--models-dir`（`dfeeceb`，验收 A2）

默认 `/srv/heurena/models` 是 `root:root 755`，非 root 起 Server 时
**每一次带 model.bin 的提交都 500**，错误只有一个 `PermissionError` traceback。

加了 CLI 参数，并让不可写时给出可读的错误（告诉你两个出路）。

---

## 四、测试

```
Server:    Ran 699 tests in 17.0s    OK
前端:      npm run build   ✓ built in 313ms
           npm run lint    0 errors, 1 warning（改动前就有）
           node --experimental-strip-types tools/check_rating_data.ts
                           all checks passed
隔离层:    Ran 193 tests in 17.3s    OK（在另一个 PR）
```

命令：

```bash
# Server
MSYS_NO_PATHCONV=1 wsl -d Ubuntu-24.04 --user root -- bash -c \
  'cd /mnt/d/Fatalis/Projects/Heurena/server && \
   PYTHONPATH=src .venv/bin/python -m unittest discover -s tests'

# 前端
cd web && npm run build && npm run lint

# 图表算法（不需要浏览器）
cd web && node --experimental-strip-types tools/check_rating_data.ts
```

`--check-pack` 两个题包都过（各 1 个既有 warning：`statsTags` 没声明六个标签）。

---

## 五、验收结果（`docs/01-沙箱与执行层/验收报告-isolate.md`）

14 行基线 verdict：

- **12 行逐字复现**
- **2 行是基线勘误**（`player-crashes`），不是回归。旧实现跑 10 次给出
  **8 次 `unresponsive`、2 次 `crashed`**——基线记录的是抽样，`crashed` 是
  旧实现有时也给的、`DEATHS` 表写的那个值。

其余验收点全过：五种失败 kind、64 MiB model.bin 端到端（玩家进程读出
67108864 字节、sha256 逐字一致）、并发 8 局（峰值 24 个 box）、泄漏归零、
numpy 可用、`recovers-from-outage` 19.18s vs 基线 19.2s。

---

## 六、已知未做

| # | 项 | 原因 |
|---|---|---|
| 1 | **admission 实现** | `total_memory_mb` 语义已改好，但没有代码消费它 |
| 2 | `server/tools/baseline_verdicts.py` | 我写的桩，没实现。**要么实现要么删** |
| 3 | **上传进度条** | `fetch` 不支持上传进度，要上 `XMLHttpRequest`。局域网很快，先不做 |
| 4 | 攻击用例移植 | 19 个 `attack_suite.py` 用例仍写的是 unisolate 的 API。标了 RETIRED，不静默失败 |

---

## 七、部署注意（**按顺序**）

### 1. 两个仓库必须一起上线

题包依赖执行层的 `CompileFailed` 和 `languages.py`。**分开上会 `judge_crashed`**
——这件事今天发生了两次（`docs/05-事故/事故-生产题包被开发覆盖.md`）。

### 2. 部署执行层

```bash
cd <execution> && ./install.sh
systemctl restart heurena-sandbox
# 必须确认 MainPID 的属主不是 root
ps -o user:12,pid,cmd -p $(systemctl show heurena-sandbox -p MainPID --value)
```

systemd 单元要加 `User=heurena` / `Group=heurena`，且 `heurena` 在 `isolate` 组里
（本机已配好）。

**`install.sh` 装了不重启，服务还是旧模块**——今天已经踩过一次。

### 3. 部署 Server

```bash
# models_dir 必须可写，否则每个带 model 的提交都 500
python -m heurena_server --models-dir /var/lib/heurena/models ...
```

**Server 要重启**才会重新读题包——它在启动时加载进内存。

### 4. `server/problems/` 是运行时数据

不是普通源码。以后改题包**在 worktree 里做**，改完再合并。

---

## 八、一个方法论

**跨仓库的对照实验，两组必须版本匹配。**

我第一次跑旧实现的对照实验时，拿旧引擎去跑**已经迁移过的题包**
（`box.spawn("a")`，旧驱动拒绝），20 次全是 90 秒超时，**一次 verdict 都没有**。
要不是回头看了输出，我会拿 20 个零当证据。

旧引擎必须配迁移前的题包（`git archive 8d20728`）。