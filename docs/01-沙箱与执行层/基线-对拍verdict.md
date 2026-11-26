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

> **§五 的勘误改了这一节第 1、2 条里的 `player-crashes` 两行。**
> 那两行现在应复现 `a_violation / crashed`，不是 `unresponsive`。

1. **gomoku 的 7 行 verdict**：6 行逐字一致，`player-crashes` 是
   `a_violation / crashed`（§五）。
2. **reverse 的 7 行 verdict**：同上（含那 3 个「FAIL」行）。
3. **`recovers-from-outage` 仍然 19 秒左右**——它是唯一测长轮询恢复的用例。
4. **`player-burns-cpu` 是 `a_violation / limit:cpu`**——这是 CPU 预算的锚点。
   注意 gomoku 10.1 s、reverse 5.1 s，**这正是两个包 `cpuMs` 不同的体现**
   （10000 和 5000），迁移后应保持同样的比例。

   > **2026-11-26 更正：结果名后来改了。** 超 CPU 现在结算为**输一局**
   > （`b_win / limit:cpu`），不再是 `a_violation`。原因是 `a_violation` 会冻结
   > 提交并中止整场比赛（L22/L25），而题面和 `judge.py` 的 `play` 文档一直写着
   > 「跑完 CPU 是这一局输，不是违规」——代码与它自己的文档矛盾。生产库里 7 局
   > `limit:cpu` 被误判成违规。**这一行的耗时（10.1 s / 5.1 s）仍然是有效锚点**，
   > 变的只是结果名。详见 `server/problems/gomoku/judge.py` 的 `_refine`。
5. **跑完 `/var/lib/isolate` 和 cgroup 全空**（隔离层换了，泄漏判据不变）。

**外加一条 §五 之后新增的**：

6. **正常结束的对局，双方玩家有真实的 `cpuMs` / `memPeakKb`**。
   这是验收查出的 B1（`kill()` 用 SIGKILL 导致 isolate 没写 meta），
   已修（执行层 `2c0bbdf`）。判据：`cpuMs > 0` 且 `status != internal_error`。

---

## 四、顺带查出的一条生产风险

第一次跑用了 `4035728`（`languages.py` 之前的执行层 commit），
**7 个用例全部 `judge_crashed: ModuleNotFoundError: No module named 'languages'`**。

原因：主仓库已经在 `gomoku/judge.py:45` 写了 `import languages`，
而执行层那个 commit 还没把 `languages.py` 复制进评测目录。**两个改动分属两个 commit。**

**教训**：跨仓库的配套改动不能分两次上线。这次两个 commit 都在了（`8d20728` + `86ea996`），
生产没问题，但下次要一次做完、一起验。

---

## 五、勘误：`player-crashes` 那两行（2026-11-25）

**这张表里有两行不是「设计的行为」，是竞态的副产品。** 原文保留在下面，
但这张表的这两行不再作为判据。

| 包 | 本表记录的 | 迁移后实际 |
|---|---|---|
| gomoku | `a_violation / unresponsive` | `a_violation / crashed` |
| gomoku-reverse | `a_violation / unresponsive` | `a_violation / crashed` |

### 为什么说新值才是对的

**判据不是「新代码跑出来什么」，是 `judge.py` 自己想要什么。** 两处证据：

**证据一，`DEATHS` 表的注释（`problems/gomoku/judge.py:63-65`）**：

> `killed` 和 `ok` **故意不在表里**。`killed` 表示 judge 结束了进程
> （对局结束时它杀掉双方），`ok` 表示它干净退出——**两者都不是「对局中死亡」**。

**证据二，`_refine` 的注释（`judge.py:446-448`）**：

> 事实里有具体原因时就写具体原因；**`crashed` 读起来比一个泛泛的词好**，
> 写提交的人值得知道那是 CPU 超限还是段错误。

`unresponsive` 是 `DEATHS.get(status, "unresponsive")` 的**兜底**——给「状态不在表里」
留的出口，不是给某个场景设计的答案。

### 旧值是怎么来的

`kill()` 在子进程死后 **0 ms** 到达时，读到 `killed`；**50 ms** 到达时读到 `nonzero_exit`。
这个竞态 `judge.py:415-419` 自己写了实测记录。旧实现撞 0 ms → `killed` →
不在 `DEATHS` 里 → 兜底 `unresponsive`。

**玩家其实已经崩溃了（`NameError`，exit 1）**，只是诊断数据被 `kill()` 抢了先。

### 实测的确定性

**新实现连跑 20 次，20 次都是 `crashed`。**

**旧实现连跑 10 次，8 次 `unresponsive`、2 次 `crashed`。**

```
old run 1:   ok  player-crashes  0.3s  a_violation / unresponsive
old run 2:   ok  player-crashes  0.3s  a_violation / unresponsive
...
old run 8:   ok  player-crashes  0.2s  a_violation / crashed      ← 抽到了另一侧
old run 9:   ok  player-crashes  0.3s  a_violation / crashed      ←
old run 10:  ok  player-crashes  0.3s  a_violation / unresponsive
```

**这张表本身就是结论。** 旧实现在**同一份代码、同一个 session 里**给出两个不同的
reason——所以「基线值」不是一个确定的行为，是**一次抽样**。

更关键的是：**旧实现偶尔也给出 `crashed`**。所以 `crashed` 不是「新实现的行为」，
是**这个竞态里正确的那一侧**，只是旧实现经常抢不到（`kill()` 先到）。

> **一个方法论上的教训。** 我第一次跑这个对照实验是无效的：拿旧引擎去跑
> **已经迁移过的题包**（`box.spawn("a")`，旧驱动拒绝），20 次全是 90 秒超时，
> 一次 verdict 都没有。要不是回头看了输出，我会拿 20 个零当证据。
> **旧引擎必须配迁移前的题包**（`git archive 8d20728`）。

### 所以

**判据表改成：这两行应复现 `a_violation / crashed`。**

理由不是「新代码就这样」，是**旧值来自一个自己都不稳定的竞态，而新值正是
`DEATHS` 表写的、且是旧实现有时也会给出的那一侧**。两者判负方向完全一致
（都是 `a_violation`），只有 reason 的措辞变了——而题面只说「程序崩溃或异常退出」
（`statement.md:96`），两种措辞都在这个描述内。

**改基线不等于降低标准。** 如果**新**实现给出的是 `unresponsive`，那才是回归——
说明它又掉回兜底了，而且是不稳定的。