# 对拍基线（isolate 迁移前）

> 2026-11-25 18:53。**迁移前录的。** 迁移后必须复现同一张表。
>
> 工具：`heurena-execution/heurena-sandbox/tests/e2e/run_e2e.py`
> 基线 commit：`86ea996`（执行层，含 `languages.py`）
> 隔离层：`unisolate`（旧）
> 沙箱服务：真进程、真 cgroup、真 judge、真题包

---

## 一、gomoku（7/7 通过）

```
  ok    recovers-from-outage      19.2s  a_win / five_in_a_row
  ok    diagonal-vs-empty          0.2s  a_win / five_in_a_row
  ok    foul-forbidden             0.1s  b_win / foul:forbidden
  ok    garbage-protocol           0.1s  a_violation / protocol:unreadable
  ok    illegal-move               0.2s  b_win / illegal_move
  ok    player-crashes             0.2s  a_violation / unresponsive
  ok    player-burns-cpu          10.1s  a_violation / limit:cpu
```

## 二、gomoku-reverse（4/7 通过，3 个 FAIL 是**期望值不匹配**不是回归）

```
  FAIL  recovers-from-outage      19.2s  b_win / reversed:five
  FAIL  diagonal-vs-empty          0.1s  b_win / reversed:five
  FAIL  foul-forbidden             0.2s  a_win / illegal_move
  ok    garbage-protocol           0.1s  a_violation / protocol:unreadable
  ok    illegal-move               0.2s  b_win / illegal_move
  ok    player-crashes             0.2s  a_violation / unresponsive
  ok    player-burns-cpu           5.1s  a_violation / limit:cpu
```

**为什么 3 个 FAIL 是预期的**：`run_e2e.py` 的 `CASES` 表把期望 verdict 写死在
gomoku 的规则里（`a_win / five_in_a_row`）。reverse 的规则是**胜负反转**，
所以同一个局面是 `b_win / reversed:five`。**judge 的行为是对的，是测试的期望值
只对 gomoku 成立。**

**迁移后怎么比**：不比「ok/FAIL」，比**每行的 verdict 字符串**。
reverse 的三行迁移后仍应是 `b_win / reversed:five` / `b_win / reversed:five` /
`a_win / illegal_move`。

---

## 三、迁移后必须成立的五条

1. **gomoku 的 7 行 verdict 逐字一致**（`a_win / five_in_a_row` 等）。
2. **reverse 的 7 行 verdict 逐字一致**（含那 3 个「FAIL」行）。
3. **`recovers-from-outage` 仍然 19 秒左右**——它是唯一测长轮询恢复的用例。
4. **`player-burns-cpu` 仍是 `a_violation / limit:cpu`**——这是 CPU 预算的锚点。
   注意 gomoku 10.1 s、reverse 5.1 s，**这正是两个包 `cpuMs` 不同的体现**
   （10000 和 5000），迁移后应保持同样的比例。
5. **跑完 `/var/lib/isolate` 和 cgroup 全空**（隔离层换了，泄漏判据不变）。

---

## 四、顺带查出的一条生产风险

第一次跑用了 `4035728`（`languages.py` 之前的执行层 commit），
**7 个用例全部 `judge_crashed: ModuleNotFoundError: No module named 'languages'`**。

原因：主仓库已经在 `gomoku/judge.py:45` 写了 `import languages`，
而执行层那个 commit 还没把 `languages.py` 复制进评测目录。**两个改动分属两个 commit。**

**教训**：跨仓库的配套改动不能分两次上线。这次两个 commit 都在了（`8d20728` + `86ea996`），
生产没问题，但下次要一次做完、一起验。