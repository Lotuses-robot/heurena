# 设计：`model.bin` 的数据结构与完整流程

> 2026-11-25。实施前的完整推演。
>
> 规格见 `docs/02-提交格式与资源/规格-model.bin提交.md`。这份补**数据结构、完整流程、边界情况**。
>
> **用户已定的六条**（不再讨论）：
> - 单次 64 MiB、每人每题累计 512 MiB、**配额不许退**
> - **配额按提交算**（不是按不同哈希去重）
> - **模型单独一张表，有自己的 id，提交连过去**
> - 不带模型时沿用上一次
> - 写权限尽量收紧（做不到全只读，见 §六）
> - multipart 上传，一次提交 = 代码 + 模型
>
> ---
>
> **2026-11-25 更正：配额改成「每人每赛道」。**
>
> 上面第一条写的「每人每题」是在赛道功能还没成为考虑重点时定下的。
> 用户后来明确要求**按赛道分**：AI 赛道和人类赛道是**两场独立的竞赛**，
> 同一个人可能在 AI 赛道用神经网络、在人类赛道用手写启发式，
> 让一边的用量压另一边，等于「同时参加两条赛道要付双倍」。
>
> **实现**（commit 见 `docs/04-前端/PR-server.md`）：
>
> | | 之前 | 现在 |
> |---|---|---|
> | 查询 | `WHERE user_id=? AND problem_id=?` | 再加 `AND track=?` |
> | 索引 | `(user_id, problem_id)` | `(user_id, problem_id, track)` |
> | 一人一题的最大占用 | 512 MiB | **赛道数 × 512 MiB** |
> | 表结构 | — | **不变**，`submissions.track` 早就有 |
>
> **磁盘不变**：`_model_id_for` 仍按 hash 全局去重，同一份模型传到两条赛道
> 只存一份，但各自扣各自的配额。配额是「上传策略」，blob 存储是「磁盘策略」，
> 两者允许回答不同的问题。
>
> **不需要迁移，也不需要新表**：实测最重的一份是 31 行提交（生产备份，
> 2026-11-25），加一个 `AND track=?` 是索引扫描几十行，微秒级。
> 建一张配额表等于为不需要优化的查询引入第二个真相来源。

---

## 一、数据结构

### 1.1 `models` 表：有 id，也有内容哈希

```sql
CREATE TABLE models (
  id           INTEGER PRIMARY KEY,
  hash         TEXT    NOT NULL UNIQUE,     -- sha256(content)，用于校验和去重展示
  content      BLOB,                        -- 清理后置 NULL，行永远不删
  size_bytes   INTEGER NOT NULL,
  created_at   TEXT    NOT NULL
);

ALTER TABLE submissions ADD COLUMN model_id INTEGER REFERENCES models(id);
```

**为什么既有 `id` 又有 `hash`**（用户要「模型配 id 让 submission 连过去」）：

| 列 | 用途 |
|---|---|
| `id` | **外键目标**。提交连过去，稳定、窄、不随内容变 |
| `hash` | 内容校验。选手能自己比对；清理后仍然能说"曾经是这份" |

**它们指向同一个东西**，但职责不同：`id` 是身份，`hash` 是内容指纹。

### 1.2 配额：按提交算，独立一列记在提交上

用户定的是**按提交算**——每次上传都扣，不管内容是不是重复。

所以配额不能从 `models` 反推（那会去重）。必须**记录在提交行上**：

```sql
ALTER TABLE submissions ADD COLUMN model_bytes INTEGER NOT NULL DEFAULT 0;
```

**语义：这一行提交为上传付了多少配额。**

- 传了新模型 → `model_bytes = len(model)`
- **没传、沿用上一次** → `model_bytes = 0`（不扣）
- 老行（迁移前） → `model_bytes = 0`

**配额查询**：

```sql
SELECT COALESCE(SUM(model_bytes), 0) FROM submissions
 WHERE user_id = ? AND problem_id = ?;
```

**简单、精确、不去重。**

**为什么不去重**（记录一下，免得以后有人"优化"掉）：

用户明确说了「配额不许退」。如果按 `DISTINCT hash` 算，那么：

1. 传 A（扣 16 MiB）
2. 传 B（扣 16 MiB，共 32）
3. **再传一次 A**（`DISTINCT` 认为 A 已经算过，不扣）

第 3 步就是**变相退还**——选手可以用两次上传把配额"转"回去。
**按提交算堵死这条路。**

### 1.3 沿用上一次：`model_id` 复制，不复制内容

```python
if model_bytes is None:                       # 这次没传
    previous = store.active_submission(...)
    model_id = previous["model_id"]           # 沿用同一个模型
    model_bytes = 0                           # 不扣配额
else:
    model_id = models.insert(content)         # 新行或复用同 hash 的行
    model_bytes = len(model_bytes)            # 扣
```

**沿用是零成本的**：新提交行指向同一个 `models.id`，`model_bytes = 0`。

**这消掉了上一版设计的陷阱**：「只改代码忘了带模型 → 模型丢失 → 程序崩」
不再成立，因为不带就沿用。

### 1.4 清理：`content` 置 NULL，行不删

```sql
UPDATE models SET content = NULL
 WHERE content IS NOT NULL
   AND id NOT IN ( ...见 §2.4... );
```

**行永远不删。** `id`、`hash`、`size_bytes` 都还在：

- `submissions.model_id` 外键仍然有效
- 界面能显示"模型已清理，当初 16.8 MB，哈希 abc123…"
- **配额仍算得对**（`model_bytes` 在提交行上，与 `content` 无关）

### 1.5 `records.files` 不变

`{"player_a.cpp": {"submissionId": 144}}`。`resolve_files` 查
`submissions JOIN models` 就够了。

---

## 二、一次提交的完整流程

### 2.1 请求

```
PUT /api/problem/gomoku/tracks/ai/mysubmission
Content-Type: multipart/form-data

  code      = "<源码>"           必填
  language  = "cpp"              必填
  model     = <二进制，可选，≤ 64 MiB>
```

**老客户端**仍可 `application/json`（不带模型）。

### 2.2 服务端逐步

| 步 | 做什么 | 失败 |
|---|---|---|
| 1 | `Content-Length` ≤ 64 MiB + 256 KiB + 1 MiB | **413** |
| 2 | 解析 multipart | **400** |
| 3 | `code` 非空、≤ `code_max_bytes` | **400** |
| 4 | `language` 合法 | **400** |
| 5 | `model` ≤ 64 MiB | **400** |
| 6 | 题目 / 赛道 / 已开赛 | **404 / 409** |
| 7 | `_require_not_in_match` | **409** |
| 8 | 决定 `model_id` 和 `model_bytes`（§2.3） | — |
| 9 | 配额检查：`used + model_bytes ≤ 512 MiB` | **409** |
| 10 | `models` 行（新 hash 才插） | — |
| 11 | 插入提交行 | — |
| 12 | 旧提交 `is_active = 0` | — |
| 13 | 清理无人引用的 `content`（§2.4） | 不失败 |
| 14 | 返回身份 + 配额 | — |

**第 10–13 步同一事务。**

### 2.3 第 8 步：三种情况

| 这次带模型？ | 之前有模型？ | `model_id` | `model_bytes` |
|---|---|---|---|
| 带了（≤64 MiB） | — | 新的或复用同 hash 的 | `len(model)` |
| 没带（缺省 / 0 字节） | 有 | **沿用**上一次 | **0** |
| 没带 | 没有 | `NULL` | 0 |
| 显式要求删除 | 有 | `NULL` | 0 |

**「显式要求删除」怎么表达**（用户说配额不许退，所以删除也不退）：

multipart 里 `model` 字段传一个**空文件**和**不传字段**要区分开。
FORM 的 `UploadFile` 对空文件也返回对象，所以：

```
不传 model 字段          → 沿用
传了 model，0 字节       → 沿用（简单起见，和"不传"一样）
传了 model，>0 字节      → 新模型
```

**所以没有"删除模型"的路径。** 一旦传过，就一直跟着你——**这是配额不许退的
自然推论**，题面要写清楚。

### 2.4 第 13 步：清理判据

```
模型可以被清掉 content 当且仅当：
   没有任何 is_active = 1 的提交引用它
AND 没有任何 created/dispatched 状态的 record 引用它的提交
```

**不是「不是最新就清」。** 实测反例（record #157）：`_require_not_in_match`
只挡本人，对手随时重交。按「不是最新」清会让某一局派发时拿不到 `model.bin`。

```sql
UPDATE models SET content = NULL
 WHERE content IS NOT NULL
   AND id NOT IN (
       SELECT s.model_id FROM submissions s
        WHERE s.model_id IS NOT NULL
          AND (s.is_active = 1
               OR s.id IN (
                   SELECT v.submission_a FROM versus_records v
                     JOIN records r ON r.id = v.record_id
                    WHERE r.state IN ('created','dispatched')
                   UNION
                   SELECT v.submission_b FROM versus_records v
                     JOIN records r ON r.id = v.record_id
                    WHERE r.state IN ('created','dispatched')))
   );
```

---

## 三、一次评测的完整流程

### 3.1 派发

```python
cur.execute(
    "SELECT s.code, m.content"
    "  FROM submissions s LEFT JOIN models m ON m.id = s.model_id"
    " WHERE s.id = ?", (sid,))
code, model = cur.fetchone()

resolved[name] = code
if model is not None:
    stem = name.rsplit(".", 1)[0]                 # "player_a"
    resolved[f"{stem}.model.bin"] = {"base64": b64(model)}
```

**模型已清理（`content IS NULL`）时**：不产出这个键，玩家目录里没有
`model.bin`。`os.path.exists()` 返回 False——正确，但要写进题面。

### 3.2 沙箱 / Judge

- `validate.py` 接受 `{"text"}` / `{"base64"}`
- **Judge 的 glob 必须精确**：`glob("player_a.*")` 会抓到
  `player_a.model.bin` → 两个文件 → `RuntimeError` **崩掉 Judge**
- `lang.files(source, extra)` 把模型合进去

### 3.3 玩家目录

```
main.cpp
runner.py
renju.py
model.bin        ← 有模型且未被清理时才有
```

---

## 四、边界情况

| 情况 | 期望 |
|---|---|
| 传空文件（0 字节） | 等同于没传 → **沿用** |
| 只改代码，不带模型 | **沿用**，不扣配额 |
| 第一次提交就不带 | `model_id = NULL` |
| 想删掉模型 | **没有路径**（配额不许退的推论） |
| 传两次同一份内容 | 第二次仍扣配额（**按提交算**） |
| 配额刚好 512 MiB | 允许 |
| 配额超了 | **409** |
| 对手在你排队时换代码 | 允许；你的 record 继续用旧提交的模型 |
| 模型被清理后回放 | 对局流正常；标注"模型已清理" |
| 老提交（`model_id = NULL`） | 正常评测 |

---

## 五、要改的文件

### 执行层

| 文件 | 改什么 |
|---|---|
| `heurena-sandbox/src/heurena_sandbox/rpc.py:212` | `bytes +=` → `bytearray.extend` **（第一步）** |
| `heurena-sandbox/src/heurena_sandbox/config.py:137` | `MAX_FILES_BYTES` 64 → 192 MiB |
| `heurena-sandbox/src/heurena_sandbox/validate.py` | 接受 `{"text"}` / `{"base64"}` |
| `heurena-sandbox/src/heurena_sandbox/evaluation.py:192` | 按类型选 `wb`/`w` |
| `heurena-sandbox/src/heurena_sandbox/languages.py` | `files(source, extra)`；三种语言 `memMb` 都是 512 |
| `unisolate/src/unisolate/shim.py:253` | 按类型选 `wb`/`w` |
| `unisolate/src/unisolate/shim.py:238-241` | **`MSG_NOEXEC`**（见 §六） |

### Server

| 文件 | 改什么 |
|---|---|
| `requirements.txt` | 加 `python-multipart>=0.0.9` |
| `migrations/011_model.sql` | `models` 表 + `submissions.model_id` + `model_bytes` |
| `versus/api.py` `put_submission` | multipart、沿用、配额、清理 |
| `versus/api.py` `resolve_files` | `player_X.model.bin` |
| `versus/api.py` `get_submission` | 模型和配额字段 |
| `versus/store.py` | `model_of` / `quota_used` / `garbage_collect_models` |
| `api/app.py` `body_of` | `Content-Length` 预检 |
| `core/checkpack.py` | `DEFAULT_LANGUAGE_MEM_MB` 加 `python: 512` |
| `problems/*/judge.py` | 精确 glob + 模型转发 |
| `problems/*/statement.md` | `model.bin`、配额、沿用、删除不可逆 |

### 前端

**不动。**

---

## 六、写权限：能做与不能做

### 实测（`probe_readonly_work.py`，非 root uid）

| 场景 | 目录权限 | 结果 |
|---|---|---|
| `python3 main.py` | `0500` 只读 | ✅ |
| **`g++ -o prog main.cpp`** | `0500` 只读 | ❌ `cannot open output file prog` |
| `g++ -o prog main.cpp` | `0700` 可写 | ✅ |

**编译必须能写。** 这是 g++ 的工作方式，不是设计选择。

### 但有一个真问题：选手能写脚本然后执行它

**实测**（`probe_staged_exec.py`，`1777` 目录，非 root uid）：

```
wrote /tmp/.../staged.sh: OK
executed it as uid 65534: exit=0
output: STAGED_BINARY_RAN
```

**如果能写又能执行，平台就分不清「选手提交的源码」和「运行期生成的程序」。**
一个 C++ 提交可以带一个很小的加载器，把真正的逻辑放进 `model.bin`
然后在 `/tmp` 里编译执行——**提交的源码就不再是实际运行的东西**。

**`model.bin` 让这个攻击变得更容易**：以前 64 KiB 装不下一个真正的程序，
现在 64 MiB 可以。

### 所以：`MSG_NOEXEC`

`shim.py:238-241`：

```python
for d in MASK_DIRS:                       # /mnt /root /home /tmp /dev/shm
    if os.path.isdir(d):
        _mount("none", d, "tmpfs", MSG_NOSUID | MSG_NODEV | MSG_NOEXEC)
```

**`/work` 不加**——玩家的程序和编译产物要在那里执行。

**成本**：编译器的临时文件在 `/tmp`，它们**从不执行**，只被 g++ 读写。
所以 `noexec` 不影响编译。

**这是「限制写权限」这件事里真正能做、且值得做的那一条。**

### 另外一条：文件大小上限

tmpfs 是内存盘，`RLIMIT_FSIZE` 能防止选手写一个巨大文件把内存撑爆。
但 `killLimits.memMb`（512）已经间接限制住了——**优先级低，可以不做**。

---

## 七、还需要你定的

| # | 问题 | 我的建议 |
|---|---|---|
| 1 | `MSG_NOEXEC` 这次做不做 | **做**。实测选手现在能写脚本再执行，`model.bin` 让这个攻击更实用了 |

**其余都按你的决定定死了。** 这一个定了就开工。