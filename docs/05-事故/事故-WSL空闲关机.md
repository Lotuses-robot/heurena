# 事故：WSL 在空闲时自行关机，沙箱反复被杀

> 2026-11-26。已修（`.wslconfig` 加 `vmIdleTimeout`）。
> 症状看起来像「沙箱挂了」，实际是**整个发行版在关机**。

---

## 一、症状

`/api/sandbox/status` 反复显示 `online: false`，间隔几分钟。玩家侧的表现是：
提交了，评测不动，过一会儿又重新开始。

沙箱日志的规律：

```
10:25:40 I sandbox starting: boxes 1000..1999
10:25:48 W signal 15: stopping
10:25:48 I stopped
10:29:28 I sandbox starting: boxes 1000..1999
```

运行 8 秒、40 秒、60 秒，然后 `signal 15`。`Restart=always` 也没用——它重启了，
但几秒后又被杀。

## 二、不是崩溃，是关机

第一反应是 OOM 或 segfault。查内核日志，没有 panic、没有 oops。查上一个 boot
的末尾：

```
systemd[1]: Reached target shutdown.target - System Shutdown.
systemd[1]: Finished systemd-poweroff.service - System Power Off.
systemd[1]: Shutting down.
```

**是一次干净的 poweroff。** 而 `journalctl --list-boots` 显示每 3~4 分钟就是一个
新 boot：

```
-3  10:18:03 → 10:18:28   (25 秒)
-2  10:21:08 → 10:21:28   (20 秒)
-1  10:25:29 → 10:25:49   (20 秒)
 0  10:29:28 → 至今
```

## 三、根因

WSL 在没有附加会话时会关停发行版。沙箱跑在 systemd 里，看起来是「后台服务」，
但对 WSL 来说它不算会话——最后一个 `wsl.exe ... bash -c` 返回后，倒计时开始，
发行版关机，systemd 连同它管理的一切一起消失。

`Restart=always` 在这里无能为力：systemd 自己不在了。

`.wslconfig` 里原来只有：

```ini
[experimental]
hostAddressLoopback=true
networkingMode=Mirrored
```

没有 `vmIdleTimeout`，于是用的是默认值。

## 四、修法

```ini
[wsl2]
vmIdleTimeout=2147483647
```

`vmIdleTimeout` 只在 `[wsl2]` 段下有效——放进 `[experimental]` 会被拒绝并打印
`wsl: 无法识别的配置`。2147483647 ms 是文档允许的最大值（约 24.8 天），是表达
「不要空闲关机」的通常写法。

**必须 `wsl --shutdown` 才会重新读**，改文件本身不影响正在运行的发行版。

## 五、为什么之前没发现

主机上有个叫 `HeurenaWslKeepAlive` 的计划任务，动作是
`wsl.exe -d Ubuntu-24.04 --user root -- sleep infinity`——看起来正是为了防这个。

但它 **`Triggers.Count = 0`**：没有触发器，只能手工启动，开机也不会自己跑。上次
运行结果是 `1`（失败）。也就是说这个任务从来没起过作用，而它的存在让人以为这件
事已经被处理了。

修好 `vmIdleTimeout` 之后它是冗余的，但留着也无害——前提是有人给它加触发器。不加
的话它只是一块牌子。

## 六、代价

- 每次关机都会打断正在跑的评测（`judge_crashed`）或让它超时后重派
- 派发窗口里没有沙箱轮询时，记录要等到 `deadline_at` 才被回收，玩家看到的是
  「卡住了」
- 玩家侧**没有任何数据损坏**：中断的记录会被重派并正常结算，rating 不受影响

验尸时确认过：`records` 里 `dispatched` 的那一条最终都变成 `finished`，
`versus_records.outcome` 没有 `judge_crashed` 残留。