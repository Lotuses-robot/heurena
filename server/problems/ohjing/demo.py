#!/usr/bin/env python3
"""AHC059 的示范解法：贪心配对。

**这不是好解法**，是一个能跑完、能拿分的起点。它的全部价值在于：你不用自己
写输入解析，直接把 `IO` 换成你的算法就行。

## 它怎么做的

1. 把每张卡片的位置记下来（每种卡两张）。
2. 从 0 号卡片开始，按编号顺序：走到第一张、捡起来、走到第二张、捡起来。
   牌堆顶两张相同就自动消掉，所以按「成对地连续捡」的方式永远不会卡住。
3. 走法用曼哈顿距离直走，不绕路。

## 它的得分

全消完之后，得分 = 16400 − 移动次数。seed 0 上实测 **5668 次移动，得 10732 分**。

顺序是任意的，所以移动次数主要花在「从上一对的终点走到下一对的起点」上。
按编号顺序走会来回折返很多次——这正是可以省的地方。

## 怎么改进

- **顺序**：编号顺序是任意的。按「距离近的优先」或者「会绕路的排前面」能省很多移动。
- **中间放牌**：牌堆是后进先出。先捡 A 再捡 B，B 就压在 A 上面。
  如果你需要先消别的，可以把 A 临时放到一个空格上，等会儿再捡回来。
  这等于自己给自己修路，**是拉开差距的主要手段**。
- **路径**：走到目标格子的最短路可能不止一条。绕开有牌的位置？不一定——
  捡牌不扣分，只有移动扣分。

## 输入输出

- 从标准输入读 20x20 的地图。
- 往标准输出写动作，**一行一个字符**：
  `U` 上、`D` 下、`L` 左、`R` 右、`Z` 捡起、`X` 放下。
- 输出完立刻退出即可。**记得 flush**（用 `sys.stdout.write` + 最后 flush 也行）。
"""

import sys


def read_input():
    """读 20x20 的地图，返回 `cells[i*20 + j]` 形式的列表。"""
    data = sys.stdin.read().split()
    n = int(data[0])
    cells = [int(x) for x in data[1:1 + n * n]]
    return n, cells


def main():
    n, cells = read_input()

    # 每种卡片出现的两个位置
    positions = {}
    for idx, card in enumerate(cells):
        positions.setdefault(card, []).append((idx // n, idx % n))

    out = []
    i = j = 0

    def walk_to(ti, tj):
        """从 (i, j) 直线走到 (ti, tj)，把动作写进 out。"""
        nonlocal i, j
        while i < ti:
            out.append("D")
            i += 1
        while i > ti:
            out.append("U")
            i -= 1
        while j < tj:
            out.append("R")
            j += 1
        while j > tj:
            out.append("L")
            j -= 1

    # 按卡片编号顺序，成对地捡。捡起第二张时牌堆顶两张相同，自动消掉。
    for card in sorted(positions):
        for (ti, tj) in positions[card]:
            walk_to(ti, tj)
            out.append("Z")

    sys.stdout.write("\n".join(out))
    sys.stdout.write("\n")
    sys.stdout.flush()


main()
