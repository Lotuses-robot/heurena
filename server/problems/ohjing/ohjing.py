"""AHC059「Stack to Match Pairs」——生成器与评分器。

**没有 judge 依赖。** 这个模块就是一道纯函数题：给种子产出输入，给输入和
选手输出产出分数。`judge.py` 只负责把两边接起来。这样做的理由是：判题逻辑
错了最难查，把它从沙箱、RPC、进程管理里摘出来，就能在本地拿官方数据对拍。

来源是官方工具包的 `tools/src/lib.rs`（2026-11-29 下载核对）：

    https://img.atcoder.jp/ahc059/b8ckwh7N.zip

两个函数各自对应 Rust 里同名的那个：

    `gen(seed)`            <-> `pub fn gen(seed: u64) -> Input`
    `score(n, cells, cmds)` <-> `pub fn compute_score` / `State::apply`

---

题目（一句话）：20x20 的格子上每种卡片各两张，你要走过去、捡起来、凑成对消掉，
用尽量少的**移动**把 400 张全部消完。

输出是一串字符，每个字符一个动作：

    U D L R   走到相邻格子。**只有这个计入得分**
    Z         捡起当前格子的卡片，放到牌堆顶；牌堆顶两张相同就自动消掉
    X         把牌堆顶的卡片放到当前空格上

得分：全部消完时 `N^2 + 2*N^3 - 移动次数`，否则 `N^2 - 剩余卡片数`。
N = 20 时满分是 16400，最低是 0。
"""

# --------------------------------------------------------------------------
# 生成器
# --------------------------------------------------------------------------
#
# 官方实现是 `ChaCha20Rng::seed_from_u64(seed)` 之后对 400 个元素做一次
# `shuffle`。那个随机数生成器不能直接 import，所以 `chacha.py` 里有一份
# 逐字节等价的移植。它是**这道题最经不起出错的部分**——错了不会报错，
# 只会让所有输入变成别的东西，然后分数莫名其妙。

import chacha

N = 20
CARDS = N * N
PAIRS = CARDS // 2

#: 动作数上限：`2N^3 = 16000`。官方的 `parse_output` 在**读到第 16000 个动作时**
#: 就拒绝（`if out.len() >= 2*N*N*N`），所以合法输出最多 **15999** 个动作。
#:
#: 这一格之差是真的：写成 `> MAX_OPS` 会放过 16000 个动作，而官方判它
#: `Too many commands`（0 分）。`verify.py` 里有一条断言钉住这个边界。
MAX_OPS = 2 * N * N * N

#: 一个输出里最多能出现多少个动作。官方是 `>=`，所以比 `MAX_OPS` 少一个。
MAX_COMMANDS = MAX_OPS - 1


def gen(seed):
    """按种子生成一局的地图。

    `seed` **可以是字符串也可以是整数**。题包里 `meta.json` 的 `seeds` 按
    契约是字符串数组（u64 超过 JSON number 的 2^53 安全范围，
    见 `契约-工程题接口.md` §十），而 `heurena.json` 里传过来的同样是字符串。
    这个函数自己转换，调用方不用记得。

    返回 `list[int]`，长度 400，每格是卡片编号（0..199），每个编号恰好出现两次。
    顺序是行优先：下标 `i * N + j` 对应格子 `(i, j)`。
    """
    if isinstance(seed, str):
        seed = int(seed, 10)
    rng = chacha.ChaCha20Rng(chacha.seed_from_u64(seed))
    cells = [i // 2 for i in range(CARDS)]
    chacha.shuffle(rng, cells)
    return cells


# --------------------------------------------------------------------------
# 评分器
# --------------------------------------------------------------------------

DIRS = {"U": (-1, 0), "D": (1, 0), "L": (0, -1), "R": (0, 1)}

EMPTY = -1


class IllegalMove(Exception):
    """选手的某个动作不合法。按官方规则，整次输出得 0 分。"""


def score(cells, moves):
    """按官方规则算分。

    `cells` 是 `gen()` 的返回值，不会被修改（这里拷一份）。
    `moves` 是动作字符串；空白字符会被忽略，所以「一行一个字符」和
    「一行一串字符」两种写法都接受。

    返回 `(分数, 动作数)`。分数是非负整数。

    合法性问题**不抛异常**，而是返回 0 分——官方 `compute_score` 的行为是
    出错时 `score = 0`，而不是让评测崩掉。只有调用方传错了参数才会看到
    `IllegalMove`，见 `validate_output`。
    """
    board = list(cells)
    i = j = 0
    deck = []
    move_count = 0
    ops = 0

    for ch in moves:
        if ch.isspace():
            continue
        ops += 1
        # 官方在第 16000 个动作上就报 `Too many commands`（`out.len() >= 2N^3`
        # 在 push 之前判），所以合法上限是 `MAX_COMMANDS`，不是 `MAX_OPS`。
        if ops > MAX_COMMANDS:
            return 0, move_count

        if ch in DIRS:
            di, dj = DIRS[ch]
            i += di
            j += dj
            if not (0 <= i < N and 0 <= j < N):
                return 0, move_count
            move_count += 1
        elif ch == "Z":
            p = i * N + j
            if board[p] == EMPTY:
                return 0, move_count
            deck.append(board[p])
            board[p] = EMPTY
            if len(deck) >= 2 and deck[-1] == deck[-2]:
                deck.pop()
                deck.pop()
        elif ch == "X":
            p = i * N + j
            if board[p] != EMPTY:
                return 0, move_count
            if not deck:
                return 0, move_count
            board[p] = deck.pop()
        else:
            return 0, move_count

    remaining = len(deck) + sum(1 for v in board if v != EMPTY)
    if remaining == 0:
        return N * N + 2 * N * N * N - move_count, move_count
    return N * N - remaining, move_count


def validate_output(cells, text):
    """把选手输出解析成动作串，同时给出第一个错误的位置。

    返回 `(动作串, 错误说明或 None)`。

    **为什么要单独一个函数**：`score()` 返回 0 分时，选手和出题人都想知道
    「是哪里错了」。官方的错误串（`Illegal action: ...`）值得原样保留，
    因为它和官方本地测试器的输出一致，选手能对照。
    """
    moves = []
    for ch in text:
        if ch.isspace():
            continue
        if ch not in ("U", "D", "L", "R", "Z", "X"):
            return "".join(moves), f"无法识别的字符 {ch!r}（只允许 U D L R Z X）"
        moves.append(ch)

    if len(moves) > MAX_COMMANDS:
        return "".join(moves), (
            f"动作数 {len(moves)} 超过上限 {MAX_COMMANDS}"
            f"（官方：2N^3 = {MAX_OPS} 个动作就已经是 Too many commands）")

    # 逐条重放，找到第一个非法动作。逻辑和 `score()` 里的一样，但这里
    # 保留「第几个动作」这个信息——对选手有用，而 `score()` 不需要它。
    board = list(cells)
    i = j = 0
    deck = []
    for t, ch in enumerate(moves):
        if ch in DIRS:
            di, dj = DIRS[ch]
            i += di
            j += dj
            if not (0 <= i < N and 0 <= j < N):
                return "".join(moves), f"第 {t + 1} 个动作越界：{ch}"
        elif ch == "Z":
            p = i * N + j
            if board[p] == EMPTY:
                return "".join(moves), f"第 {t + 1} 个动作：格子 ({i}, {j}) 是空的，不能捡"
            deck.append(board[p])
            board[p] = EMPTY
            if len(deck) >= 2 and deck[-1] == deck[-2]:
                deck.pop()
                deck.pop()
        else:  # "X"
            p = i * N + j
            if board[p] != EMPTY:
                return "".join(moves), f"第 {t + 1} 个动作：格子 ({i}, {j}) 已经有卡片"
            if not deck:
                return "".join(moves), f"第 {t + 1} 个动作：牌堆是空的，没有东西可放"
            board[p] = deck.pop()

    return "".join(moves), None
