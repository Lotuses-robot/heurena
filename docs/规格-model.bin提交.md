# 规格：`model.bin` 提交

> 2026-11-25。**已定，待实施。** 名字统一用 `model.bin`。
>
> 前置决策来自用户，不再讨论：
> 单次 64 MiB、累计 512 MiB、只保留最新一份、每人内存 512 MB、
> multipart 上传、覆盖也扣配额、一次提交 = 代码 + 模型。

---

## 零、一句话

选手可以在提交代码的同时上传一个可选的 `model.bin`（≤ 64 MiB）。
每人每题累计 512 MiB 配额，覆盖也扣。平台只保留每人每题最新的那一份。

**这是跨两个仓库的重构。** 三处不改就走不通，都在执行层。

---

## 一、三个硬阻塞（必须最先做）

### 1.1 沙箱读缓冲是二次方的

**位置**：`heurena-execution/heurena-sandbox/src/heurena_sandbox/rpc.py:212`

```python
self._buffer += chunk          # bytes 不可变，每次复制整个缓冲
```

**实测**（`server/tools/dev/probe_rpc_buffer.py`）：

| 总量 | `bytes +=` | `bytearray` |
|---|---|---|
| 64 MiB | 10 919 ms | 206 ms |
| **171 MiB** | **70 703 ms** | **572 ms** |

**评测墙钟只有 40–80 秒。** 不修的话，171 MiB 的信封在传输阶段就被墙钟杀掉，
结果只是 `wall_killed`——**每一局都失败，而提交显示成功。**

**修法（已验证）**：`self._buffer = bytearray()`，`+=` 改成 `.extend()`。
`_take_line` 的切片**不用改**（每请求只切一次，实测 572 vs 577 ms，无差别）。

### 1.2 信封上限装不下

**位置**：`heurena-sandbox/src/heurena_sandbox/config.py:137`

```python
MAX_FILES_BYTES = 64 << 20      # 64 MiB，validate.py:120 在解码后计数
```

**算术**（实测题包大小）：

| 项 | 字节 |
|---|---|
| `gomoku` 题包（6 个文件） | 60,330 |
| `gomoku-reverse` 题包 | 64,505 |
| 两个玩家的 `model.bin` | 2 × 64 MiB = 134,217,728 |
| 两个玩家的源码 | 各 ≤ 256 KiB |
| `heurena.json` | ~64 |
| **合计** | **≈ 171.2 MiB** |

**改成 `192 << 20`**（留 20 MiB 余量，取整）。

### 1.3 `files` 只接受字符串

**位置**：`heurena-sandbox/src/heurena_sandbox/validate.py:114`

```python
if not isinstance(content, str):
    raise InvalidTask(f"files[{name!r}] is {type(content).__name__}, not a string")
```

**改成接受**：

```python
{"text": "..."}      # 文本（现有行为，也用这个）
{"base64": "..."}    # 二进制
```

**向后兼容**：裸字符串仍然当 `{"text": ...}`。

**同时要改**：
- `validate.py:120` `total += len(content.encode())` → 二进制没有 `.encode()`
- `evaluation.py:192` `open(path, "w", encoding="utf-8")` → 按类型选 `wb`/`w`
- `unisolate/src/unisolate/shim.py:253` 同上（**一行**）

---

## 二、内存：每玩家 512 MB

### 2.1 改什么

`heurena-sandbox/src/heurena_sandbox/languages.py:133,163,182`：

```python
"python": limits=lambda base: dict(base),                              # ← 改成 512
"cpp":    limits=lambda base: {**base, "memMb": max(base.get("memMb", 0), 512)},
"c":      limits=lambda base: {**base, "memMb": max(base.get("memMb", 0), 512)},
```

**三种语言统一 `max(base, 512)`。** 现在的 Python 是 `dict(base)`，即用题包的
256/128——改成 512。

### 2.2 总预算不用改

```
两个玩家 512 × 2 = 1024
judge 开销         64
合计             1088  ≤  1152（现有 totalMemoryMb）
```

**两个题包的 `totalMemoryMb` 保持 1152 不变。**

### 2.3 `checkpack` 要跟着改

`server/src/heurena_server/core/checkpack.py` 的 `DEFAULT_LANGUAGE_MEM_MB`：

```python
DEFAULT_LANGUAGE_MEM_MB = {"python": 512, "cpp": 512, "c": 512}   # 加 python
```

**必须与 `languages.py` 一致**，两边各写一行注释指向对方，
`tests/test_languages.py` 已有的跨仓库一致性测试会验证。

---

## 三、Server 侧

### 3.1 迁移 011

```sql
ALTER TABLE submissions ADD COLUMN model BLOB;                        -- 老行 NULL
ALTER TABLE submissions ADD COLUMN model_hash TEXT;                   -- 老行 NULL
ALTER TABLE submissions ADD COLUMN model_bytes INTEGER NOT NULL DEFAULT 0;

CREATE TABLE upload_quota (
  user_id    INTEGER NOT NULL REFERENCES users(id),
  problem_id TEXT    NOT NULL,
  used_bytes INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, problem_id)
);
```

**不需要回填。** `resolve_files` 只 `SELECT code`，从没碰过 `model` 列。

### 3.2 名字统一 `model.bin`

全链路一个名字：

| 层 | 名字 |
|---|---|
| 数据库列 | `model` / `model_hash` / `model_bytes` |
| 上传字段 | `model`（multipart part 名） |
| 派发给沙箱的 files 键 | **`model.bin`** |
| 玩家目录里的文件名 | **`model.bin`** |
| 题面 | `model.bin` |

### 3.3 上传：multipart/form-data

**新依赖**：`python-multipart>=0.0.9` 加进 `requirements.txt`。

`PUT /api/problem/{id}/tracks/{track}/mysubmission` 接受**两种** content-type：

| Content-Type | body | 用途 |
|---|---|---|
| `application/json` | `{"code": ..., "language": ...}` | 老客户端，向后兼容 |
| `multipart/form-data` | `code` / `language` / `model`（可选文件） | 新客户端 |

**`model` 缺省或 0 字节 → 不写文件，`model = NULL`。**

**不要写 0 字节的 `model.bin`**：选手的 `os.path.exists()` 会返回 True，
然后 `np.load` 抛一个和"文件不存在"完全不同的错误。

### 3.4 请求体上限（新增）

`server/src/heurena_server/api/app.py:145-152` 的 `body_of` **没有任何上限**。

**必须在读之前检查 `Content-Length`**，超过 `code_max_bytes + model_max_bytes + 1 MiB`
直接 413。

**理由**（实测）：64 MiB 上传在 `json.loads` 处峰值 **170.7 MiB**，
base64 解码再 149.3 MiB。multipart 流式解析会好很多，但**上限仍然要有**。

### 3.5 配额：覆盖也扣，不去重

**用户的决定：服务器不做去重，哈希只给用户侧校验。**

```python
# put_submission 里，和插入同一事务
if model is not None:
    used = SELECT used_bytes FROM upload_quota
           WHERE user_id=? AND problem_id=?
    if used + len(model) > 512 MiB:
        raise ApiError(409, "upload_budget_exhausted",
                       "这道题的上传额度用完了")
    UPDATE upload_quota SET used_bytes = used_bytes + len(model)
```

**不查 `model_hash` 是否出现过。** 传两次同一份，扣两次。

**`model_hash` 存 sha256，只用于**：
- 前端显示
- 返回给选手确认

### 3.6 清理：无在飞记录引用才清

**不能用「不是最新就清」。**

**理由**（实测，record #157）：`_require_not_in_match` 只挡**本人**，
对手随时能重交。record 157 的 player_b 在派发前 25 秒被替换，
如果那时清掉旧 blob，派发时他拿不到 `model.bin` → 读文件失败 →
被判违规 → **冻结他本人**。他没做错任何事。

**判据**：

```
可以清 blob 当且仅当：
    is_active = 0
AND 没有任何 state ∈ {created, dispatched} 的 record 引用这个 submission id
```

**行永远不删。** 只把 `model` 置 NULL、保留 `model_hash`（用户明确要求：
「删 bin 时保留哈希，bin 可以和 submission 绑定」）。

**触发时机**：每次 `submit()` 时，对新行以外的、满足判据的行执行清理。

### 3.7 派发

`versus/api.py:318` `resolve_files`：有 `model` 时多产出一个条目：

```python
resolved["model.bin"] = {"base64": base64.b64encode(model).decode()}
```

**但 Judge 拿不到它**——`judge.py:664` 的 `spawn` 只交出
`lang.files(source)` 和 `resource_files`。

**所以 `languages.py` 的 `files()` 要接受附加文件**：

```python
def _python(source, extra=None):
    return {"main.py": source, **(extra or {})}
```

Judge 里把 `model.bin` 从 record 里读出来传给 `lang.files()`。
**两个 Judge 各改一处，但逻辑在 `languages.py`，只有一份。**

---

## 四、前端

**只读不改**——等用户自己决定。API 先做出来。

给用户的说明：

| 改动 | 位置 |
|---|---|
| 提交表单加文件选择 | `web/src/pages/Problem.tsx` |
| 提交改成 `FormData` | `web/src/pages/Problem.action.ts` |
| 显示配额余量 | 新的接口字段 |

---

## 五、验证

| # | 验证 | 通过标准 |
|---|---|---|
| 1 | 单元测试（WSL `.venv`） | 全过（现在 591） |
| 2 | `rpc.py` 修好 | 171 MiB 一行读取 < 1 s |
| 3 | 信封 171 MiB 能过 | 真沙箱端到端一局 |
| 4 | 64 MiB 模型能跑完一局 | 真沙箱，C++ + 26.5M 参数 |
| 5 | 空 model.bin | 不写文件，`exists()` 返回 False |
| 6 | 配额 | 超 512 MiB 时 409 |
| 7 | 覆盖也扣 | 连传同一份两次，配额减两次 |
| 8 | 清理不伤在飞记录 | 造一条 in-flight 记录，验证不被清 |
| 9 | 老客户端仍能提交 | `application/json` 路径不回归 |
| 10 | 沙箱重启 | `ActiveEnterTimestamp` 晚于文件 mtime |

---

## 六、部署顺序（反了就全挂）

```
1. 执行层：rpc.py → bytearray
2. 执行层：MAX_FILES_BYTES 64 → 192 MiB
3. 执行层：validate.py / evaluation.py / shim.py 接受二进制
4. 执行层：languages.py 三种语言都是 512
5. ./install.sh + systemctl restart heurena-sandbox    ← 必须
6. 验证 171 MiB 信封能过
7. Server：迁移 011 + multipart + 配额 + 清理
8. 重启 Server
```

**第 5 步不能跳。** 2026-11-25 的生产故障就是装了包没重启。

**第 6 步必须在第 7 步之前。** 反了的话 Server 发出 171 MiB、
老沙箱拒收，**每局都失败而提交显示成功**——最难查的那种。

---

## 七、不在这次范围

| 项 | 为什么 |
|---|---|
| 前端改动 | 用户自己写 |
| 编译缓存 | 独立问题 |
| 资源档位（Small/Medium/Large） | 已被本方案取代 |
| zip 提交 | 已被本方案取代 |
| `data.bin` 这个名字 | 全部改成 `model.bin` |

---

## 八、给实现的人

**先做执行层第 1 步（`rpc.py`），单独验证 171 MiB 的读取耗时。**
那一行不修，其余全部白做——评测会在传输阶段被墙钟杀掉。

**不要按「不是最新就清」。** 用 §3.6 的判据。record #157 是实测反例。