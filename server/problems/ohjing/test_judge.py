#!/usr/bin/env python3
"""judge.py 的分支测试：不接沙箱，用一个假的 `rpc_client` 跑它。

## 为什么需要这个

`verify.py` 测的是生成器和评分器——那是纯函数，好测。但 `judge.py` 里还有
一层「胶水」：读种子、渲染输入、收集输出、以及**七条不同的 outcome 分支**。
这些分支平时不跑，写错了的表现是「选手交了个坏程序，平台给了个莫名其妙的分数」，
而且只在真判题时才暴露。

这个脚本把 `rpc_client` 换成一个本地子进程版本，于是 judge 的整条逻辑
（除了沙箱本身）都能在本地跑。

## 跑法

    python3 test_judge.py

不需要网络，不需要官方数据，不碰沙箱。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

#: 输出里有 ✓ / ✗。中文 Windows 的控制台默认是 GBK，写不出这两个字符，
#: 整个脚本会在**第一条打印**上崩掉——而不是在测试失败时。
sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))


# 假的 rpc_client。接口和 `heurena_sandbox/rpc_client.py` 里 judge 用到的那几个
# 方法对齐：`Sandbox()` / `spawn(name)` / `finish(outcome)`，以及 Player 的
# `write` / `close_stdin` / `read_line` / `wait`。
#
# 它把「选手程序」当成一个本地子进程跑。`PLAYER_MODE` 环境变量控制要不要
# 模拟编译失败和协议违规——这两件事在真沙箱里由驱动决定，judge 只看到异常。
FAKE_RPC = r'''
import json
import os
import subprocess
import sys

HEURENA_SOCKET = "HEURENA_SOCKET"


class Violation(Exception):
    def __init__(self, player, kind, message=""):
        self.player = player
        self.kind = kind
        self.message = message
        super().__init__("%s: %s (%s)" % (player, kind, message))


class CompileFailed(Exception):
    def __init__(self, side, stderr="", reason=""):
        self.side = side
        self.stderr = stderr
        self.reason = reason
        super().__init__("%s: %s" % (side, stderr))


MODE = os.environ.get("PLAYER_MODE", "normal")


class _Proc:
    def __init__(self):
        self.p = subprocess.Popen([sys.executable, "player.py"],
                                  stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True)

    def write(self, text):
        self.p.stdin.write(text)

    def close_stdin(self):
        self.p.stdin.close()

    def read_line(self, n):
        line = self.p.stdout.readline()
        if line == "":
            return None
        if MODE == "violation":
            raise Violation("a", "bad_utf8", "simulated")
        return line

    def wait(self, timeout=None):
        self.p.wait(timeout=timeout)
        return {"status": "ok", "exitCode": self.p.returncode,
                "cpuMs": 1, "wallMs": 1}


class Sandbox:
    def __init__(self, *a, **kw):
        self.outcome = None

    def spawn(self, name):
        if MODE == "compile_failed":
            raise CompileFailed("a", "error: simulated", "compile_failed")
        return _Proc()

    def finish(self, outcome):
        self.outcome = outcome
        with open("FAKE_OUTCOME.json", "w") as f:
            json.dump(outcome, f)
'''

#: 每个用例：标签、PLAYER_MODE、选手代码（None = 用 demo.py）、期望的 reason、期望的分数
#: （None = 不检查具体分数）。
CASES = [
    ("空输出",   "normal", "import sys\nsys.stdin.read()\n",                 "no_output",           0),
    ("越界动作", "normal", "import sys\nsys.stdin.read()\nsys.stdout.write('U'*40)\n", "illegal_move", 0),
    ("乱码字符", "normal", "import sys\nsys.stdin.read()\nsys.stdout.write('QQQ')\n",  "illegal_move", 0),
    ("正常解法", "normal", None,                                             "all_cleared",         None),
    ("协议违规", "violation", None,                                          "protocol_violation",  0),
    ("编译失败", "compile_failed", None,                                     "compile_failed",      0),
]


def run_case(mode, player):
    work = tempfile.mkdtemp()
    try:
        for name in ("judge.py", "ohjing.py", "chacha.py", "demo.py"):
            shutil.copy(os.path.join(HERE, name), work)
        with open(os.path.join(work, "heurena.json"), "w") as f:
            json.dump({"seed": "3"}, f)
        with open(os.path.join(work, "rpc_client.py"), "w") as f:
            f.write(FAKE_RPC)

        source = player if player is not None else open(
            os.path.join(HERE, "demo.py"), encoding="utf-8").read()
        with open(os.path.join(work, "player.py"), "w", encoding="utf-8") as f:
            f.write(source)

        env = dict(os.environ)
        env["PLAYER_MODE"] = mode
        proc = subprocess.run([sys.executable, "judge.py"], cwd=work,
                              capture_output=True, text=True, timeout=180, env=env)

        out_path = os.path.join(work, "FAKE_OUTCOME.json")
        if os.path.exists(out_path):
            raw = open(out_path, encoding="utf-8").read()
            if raw.strip():
                return json.loads(raw), proc.stderr
        return None, proc.stderr
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    ok = True
    for label, mode, player, want_reason, want_score in CASES:
        outcome, err = run_case(mode, player)
        if outcome is None:
            print("✗ %-8s judge 没有 finish" % label)
            print(err[-800:])
            ok = False
            continue

        problems = []
        if outcome.get("reason") != want_reason:
            problems.append("reason=%r（期望 %r）" % (outcome.get("reason"), want_reason))
        score = outcome.get("score")
        if not isinstance(score, int) or score < 0:
            problems.append("score 不是非负整数：%r" % (score,))
        elif want_score is not None and score != want_score:
            problems.append("score=%r（期望 %r）" % (score, want_score))

        if problems:
            print("✗ %-8s %s" % (label, "; ".join(problems)))
            ok = False
        else:
            print("✓ %-8s score=%-6s reason=%s" % (label, score, outcome["reason"]))

    print()
    print("结论：" + ("judge 的分支全部正确" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
