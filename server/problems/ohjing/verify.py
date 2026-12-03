#!/usr/bin/env python3
"""题包自检：三层，从「最底层会不会错」到「整条链路跑不跑得通」。

**为什么这个文件存在。** 这道题最容易犯的错，不是 judge 里那几十行，
而是生成器或评分器的某一行写错了——**不会报错，只会默默算出一个错的分数**。
所以每一层都要有一个能被机器检查的断言，而不是「我看着对」。

跑法（在题包目录里）：

    python3 verify.py            # 三层全跑
    python3 verify.py rng        # 只跑生成器对拍
    python3 verify.py score      # 只跑评分器对拍
    python3 verify.py e2e        # 只跑端到端

官方数据从哪来：`python3 verify.py fetch`（会从 atcoder.jp 下载工具包）。
下载过的放在 `.official/`，不用每次重下。**这个目录不进仓库**——
它有几 MB，而且官方数据不该混进题包。
"""

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

import ohjing
import chacha

HERE = os.path.dirname(os.path.abspath(__file__))
OFFICIAL = os.path.join(HERE, ".official")
TOOLS_URL = "https://img.atcoder.jp/ohjing/b8ckwh7N.zip"
TOOLS_ZIP = os.path.join(OFFICIAL, "tools.zip")
TOOLS_DIR = os.path.join(OFFICIAL, "tools")


# --------------------------------------------------------------------------
# 取官方数据
# --------------------------------------------------------------------------


def fetch():
    """下载并解压官方工具包。已经下过就不重下。"""
    os.makedirs(OFFICIAL, exist_ok=True)
    if os.path.isdir(os.path.join(TOOLS_DIR, "in")):
        print("官方数据已经在了：", TOOLS_DIR)
        return

    if not os.path.isfile(TOOLS_ZIP):
        print("下载", TOOLS_URL, "…")
        req = urllib.request.Request(TOOLS_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
        with open(TOOLS_ZIP, "wb") as f:
            f.write(data)
        print("  %d 字节" % len(data))

    with zipfile.ZipFile(TOOLS_ZIP) as z:
        z.extractall(OFFICIAL)
    print("解压到", TOOLS_DIR)


def _require_official():
    if not os.path.isdir(os.path.join(TOOLS_DIR, "in")):
        sys.exit("缺官方数据。先跑：python3 verify.py fetch")


def _parse_official_input(path):
    with open(path, encoding="utf-8") as f:
        n = int(f.readline())
        cells = []
        for _ in range(n):
            cells += [int(x) for x in f.readline().split()]
    return n, cells


# --------------------------------------------------------------------------
# 第一层：生成器
# --------------------------------------------------------------------------


def check_rng():
    """逐字节比对 100 个官方输入。**这是整份题包的地基。**"""
    _require_official()
    seeds_path = os.path.join(TOOLS_DIR, "seeds.txt")
    with open(seeds_path, encoding="utf-8") as f:
        seeds = [int(x) for x in f if x.strip()]

    failures = []
    for idx, seed in enumerate(seeds):
        path = os.path.join(TOOLS_DIR, "in", "%04d.txt" % idx)
        n, expected = _parse_official_input(path)
        got = ohjing.gen(seed)
        if n != ohjing.N or got != expected:
            failures.append(idx)

    if failures:
        print("✗ 生成器：%d/%d 个输入对不上，前几个：%s"
              % (len(failures), len(seeds), failures[:5]))
        return False

    print("✓ 生成器：%d/%d 个官方输入逐字节一致" % (len(seeds), len(seeds)))

    # 种子从 `meta.json` 读出来是**字符串**，但官方 `seeds.txt` 是整数。
    # 2026-11-29 这里真出过 bug：`gen()` 直接拿字符串去算，MemoryError。
    # 断言两种写法得到同一张地图。
    if ohjing.gen(0) != ohjing.gen("0"):
        print("✗ 生成器：种子 0 和 \"0\" 生成了不同的地图")
        return False
    print("✓ 生成器：整数种子和字符串种子等价")
    return True


# --------------------------------------------------------------------------
# 第二层：评分器
# --------------------------------------------------------------------------


def _ref_score(cells, moves):
    """照着 Rust 的 `State::apply` 再写一遍，用来和 `ohjing.score` 对拍。

    **这不是重复劳动。** 两份独立实现同时写错同一个地方的概率，比一份
    实现自测高得多；而且这份的特性是「直接照抄 Rust 的控制流」，
    `ohjing.score` 那份是可读版。

    动作数上限也照抄了：官方的 `parse_output` 在读到第 `2*N^3` 个动作时
    就返回 `Too many commands`，所以合法输出最多 `2*N^3 - 1` 个。
    """
    DIJ = {"U": (-1, 0), "D": (1, 0), "L": (0, -1), "R": (0, 1)}
    a = [list(cells[r * 20:(r + 1) * 20]) for r in range(20)]
    i = j = 0
    deck = []
    K = 0
    ops = 0
    for c in moves:
        ops += 1
        if ops >= 20 * 20 * 20 * 2:
            return 0
        if c in DIJ:
            i += DIJ[c][0]
            j += DIJ[c][1]
            if i < 0 or i >= 20 or j < 0 or j >= 20:
                return 0
            K += 1
        elif c == "Z":
            if a[i][j] == -1:
                return 0
            deck.append(a[i][j])
            a[i][j] = -1
            if len(deck) >= 2 and deck[-1] == deck[-2]:
                deck.pop()
                deck.pop()
        elif c == "X":
            if a[i][j] != -1:
                return 0
            if not deck:
                return 0
            a[i][j] = deck.pop()
        else:
            return 0
    X = len(deck) + sum(1 for r in a for v in r if v != -1)
    if X == 0:
        return 20 * 20 + 2 * 20 * 20 * 20 - K
    return 20 * 20 - X


def _run_demo_on(cells):
    """用 demo.py 跑一份输入，返回它的输出文本。

    demo 是**子进程**跑的：它从 stdin 读、往 stdout 写，和真选手的处境一样。
    """
    n = ohjing.N
    lines = [str(n)]
    for i in range(n):
        lines.append(" ".join(str(v) for v in cells[i * n:(i + 1) * n]))
    stdin_text = "\n".join(lines) + "\n"

    proc = subprocess.run(
        [sys.executable, os.path.join(HERE, "demo.py")],
        input=stdin_text, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError("demo.py 退出码 %d：%s" % (proc.returncode, proc.stderr[:500]))
    return proc.stdout


def check_score():
    """三层：空输出、demo 输出、以及两份实现的一致性。"""
    ok = True

    # ① 空输出必须是 0 分。这条能抓住「没输出却给了分」这类灾难性错误。
    cells = ohjing.gen(0)
    got, _ = ohjing.score(cells, "")
    if got != 0 or _ref_score(cells, "") != 0:
        print("✗ 评分器：空输出应该 0 分，实际", got)
        ok = False
    else:
        print("✓ 评分器：空输出得 0 分")

    # ② demo 的输出，两份实现必须算出一模一样的分数。
    text = _run_demo_on(cells)
    moves, err = ohjing.validate_output(cells, text)
    if err is not None:
        print("✗ 评分器：demo 的输出被判非法：", err)
        return False

    a_score, k = ohjing.score(cells, moves)
    b_score = _ref_score(cells, moves)
    if a_score != b_score:
        print("✗ 评分器：两份实现不一致：%d vs %d" % (a_score, b_score))
        ok = False
    else:
        print("✓ 评分器：两份实现一致（seed 0，demo 得 %d 分，%d 次移动）"
              % (a_score, k))

    # ③ demo 必须能把牌全部消掉。消不掉说明题面或 demo 有一边错了。
    full = 20 * 20 + 2 * 20 * 20 * 20
    if a_score + k != full:
        print("✗ 评分器：demo 没有消完（分数 %d + 移动 %d != 满分 %d）"
              % (a_score, k, full))
        ok = False
    else:
        print("✓ 评分器：demo 把牌全部消完了")

    # ④ 非法动作要被抓到，而且指对位置。
    bad, err = ohjing.validate_output(cells, "U" * 30)
    if err is None:
        print("✗ 校验器：30 个 U 应该越界，没报错")
        ok = False
    else:
        print("✓ 校验器：越界被抓到 ——", err)

    # ⑤ 拿一个必然输错的动作，确认 0 分。
    got, _ = ohjing.score(cells, "XXX")
    if got != 0:
        print("✗ 评分器：从空牌堆放牌应该 0 分，实际", got)
        ok = False
    else:
        print("✓ 评分器：空牌堆放牌得 0 分")

    # ⑥ 「清没清完」的判据不能撞车。
    #
    # judge 用 `分数 == 16400 - 移动数` 判断是否全部清空。如果两个分支
    # 的分数区间有重叠，这个判断就会撒谎。这里把区间算出来钉住：
    #   清完：K ∈ [0, MAX_COMMANDS] → 分数 ∈ [401, 16400]
    #   没清完：X ∈ [1, 400]        → 分数 ∈ [0, 399]
    full = 20 * 20 + 2 * 20 * 20 * 20
    lowest_cleared = full - ohjing.MAX_COMMANDS
    highest_uncleared = 20 * 20 - 1
    if lowest_cleared <= highest_uncleared:
        print("✗ 评分器：两个分支的分数区间重叠了（%d <= %d）"
              % (lowest_cleared, highest_uncleared))
        ok = False
    else:
        print("✓ 评分器：清完 [%d, %d] 与没清完 [0, %d] 不重叠"
              % (lowest_cleared, full, highest_uncleared))

    # ⑦ 动作数上限的边界。官方是 `out.len() >= 2N^3`，所以第 16000 个动作
    #    就超限；写成 `>` 会多放一个，而那一例在官方是 0 分。
    unit = "RL"

    def legal(n):
        return unit * (n // 2) + ("R" if n % 2 else "")

    at_limit = ohjing.MAX_COMMANDS
    over = ohjing.MAX_OPS
    e_ok = ohjing.validate_output(cells, legal(at_limit))[1]
    e_bad = ohjing.validate_output(cells, legal(over))[1]
    s_ok, _ = ohjing.score(cells, legal(at_limit))
    s_bad, _ = ohjing.score(cells, legal(over))
    if e_ok is not None or e_bad is None or s_bad != 0:
        print(f"✗ 评分器：动作数边界错了 "
              f"（{at_limit} 个：{e_ok!r}，{over} 个：{e_bad!r}，score={s_bad}）")
        ok = False
    else:
        print(f"✓ 评分器：{at_limit} 个动作合法、{over} 个超限（官方 2N^3 = {over}）")

    return ok


# --------------------------------------------------------------------------
# 第三层：端到端
# --------------------------------------------------------------------------


def check_e2e():
    """不接沙箱，把 judge 里「读种子 → 生成 → 喂输入 → 收集输出 → 算分」
    这一整段在本地跑一遍。

    **它测不到沙箱**，但能测到 judge 自己的逻辑——而 judge 的错误是最贵的，
    因为它只在真判题时才暴露。
    """
    seeds = json.load(open(os.path.join(HERE, "meta.json"), encoding="utf-8"))["seeds"]
    total = 0
    worst = None
    for seed in seeds[:5]:                  # 5 个够了，全部跑太慢
        cells = ohjing.gen(seed)
        text = _run_demo_on(cells)
        moves, err = ohjing.validate_output(cells, text)
        if err is not None:
            print("✗ 端到端：seed %s 的 demo 输出非法：%s" % (seed, err))
            return False
        s, k = ohjing.score(cells, moves)
        total += s
        if worst is None or s < worst[1]:
            worst = (seed, s, k)
        print("  seed %-3s 分数 %5d  移动 %5d" % (seed, s, k))

    print("✓ 端到端：前 5 个种子全部跑通，合计 %d 分，最差是 seed %s（%d 分）"
          % (total, worst[0], worst[1]))
    return True


# --------------------------------------------------------------------------


def main(argv):
    what = argv[1] if len(argv) > 1 else "all"

    if what == "fetch":
        fetch()
        return 0

    if what not in ("all", "rng", "score", "e2e"):
        print("用法：python3 verify.py [all|rng|score|e2e|fetch]")
        return 2

    all_ok = True

    if what in ("all", "rng"):
        all_ok = check_rng() and all_ok
        print()

    if what in ("all", "score"):
        all_ok = check_score() and all_ok
        print()

    if what in ("all", "e2e"):
        all_ok = check_e2e() and all_ok
        print()

    if what == "all":
        print("结论：" + ("全部通过" if all_ok else "有失败，见上面 ✗"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
