"""Rust `rand_chacha` / `rand` 的随机数移植，用于复现官方输入的生成。

**为什么要有这个文件。** 每道 AHC 题都带一个 Rust 生成器 `gen.rs`，判题时
如果拿不到官方预生成的输入（它们几十 MB，题包上限是 4 MiB），就只能自己
按种子重新生成。生成器用的是 Rust 的 `ChaCha20Rng::seed_from_u64(seed)`
加 `shuffle`，Python 没有现成等价物。

**验证方式不是「读起来对」，是拿官方数据对拍。** AHC059 的官方工具包里
`in/0000.txt` … `in/0099.txt` 是 `seeds.txt` 里 100 个种子生成的输入，
`verify.py` 会逐个比对。

---

## 三个容易写错、而且错了不报错的地方

**① `seed_from_u64` 里的 `as u32` 是截断，不是取模。**

    let xorshifted = (((state >> 18) ^ state) >> 27) as u32;

不写 `& 0xFFFFFFFF` 会得到一个完全不同的 32 字节种子。程序不会报错，
只是所有输入都变成别的。

**② ChaCha 的状态字布局是 `counter counter stream_id stream_id`。**

`rand_chacha` 用的是 Bernstein 原始布局，不是 RFC 7539 的 IETF 布局
（`counter nonce nonce nonce`）。两者在**第 0 块输出完全相同**，从第 1 块
开始分岔——所以只测前 16 个 32 位整数会全部通过。

**③ `shuffle` 的抽样公式。**

`rand 0.8` 用 `v * range >> 32` 的乘法拒绝采样；`rand 0.9` 换成了把若干
小范围随机数打包进一个 u32 的 chunked 算法。**两代的输出完全不同。**
AHC059 用的是 0.8（见官方 `Cargo.toml`），这里只实现 0.8 那一套。

---

参考的 Rust 源码（都在 crates.io 上，2026-11-29 核对过）：

    rand_core-0.6.4/src/lib.rs              seed_from_u64 的 pcg32
    rand_chacha-0.3.1/src/chacha.rs         状态字布局
    rand-0.8.5/src/distr/uniform_int.rs     拒绝采样
    rand-0.8.5/src/seq/slice.rs             Fisher-Yates
"""

MASK32 = 0xFFFFFFFF
MASK64 = 0xFFFFFFFFFFFFFFFF

#: ChaCha20 的四个常量，是小端序的字符串 "expand 32-byte k"。
CONSTANTS = (0x61707865, 0x3320646E, 0x79622D32, 0x6B206574)

#: `rand_core` 0.6.4 的 PCG32 参数。
PCG_MUL = 6364136223846793005
PCG_INC = 11634580027462260723


def _rotl32(x, n):
    return ((x << n) | (x >> (32 - n))) & MASK32


def _quarter(s, a, b, c, d):
    """ChaCha 的四分之一轮。四个操作一一对应算法定义。"""
    s[a] = (s[a] + s[b]) & MASK32
    s[d] ^= s[a]
    s[d] = _rotl32(s[d], 16)

    s[c] = (s[c] + s[d]) & MASK32
    s[b] ^= s[c]
    s[b] = _rotl32(s[b], 12)

    s[a] = (s[a] + s[b]) & MASK32
    s[d] ^= s[a]
    s[d] = _rotl32(s[d], 8)

    s[c] = (s[c] + s[d]) & MASK32
    s[b] ^= s[c]
    s[b] = _rotl32(s[b], 7)


def seed_from_u64(seed):
    """`rand_core::SeedableRng::seed_from_u64`：用 PCG32 填满 32 字节。

    逐行对应 `rand_core-0.6.4/src/lib.rs:335-364`。
    """
    state = seed
    out = bytearray()
    for _ in range(8):                      # 32 字节 / 每次 4 字节
        state = (state * PCG_MUL + PCG_INC) & MASK64
        # 这句里的 `& MASK32` 就是 Rust 的 `as u32`。少了它全盘皆错。
        xorshifted = (((state >> 18) ^ state) >> 27) & MASK32
        rot = state >> 59                   # 0..31，不需要再掩
        x = ((xorshifted >> rot) | (xorshifted << ((32 - rot) & 31))) & MASK32
        out += x.to_bytes(4, "little")
    return bytes(out)


class ChaCha20Rng:
    """`rand_chacha::ChaCha20Rng`，一个块 16 个 u32，一次生成 4 块共 64 个。

    缓冲区大小是性能问题，不是正确性问题——只要**按顺序**吐 u32，
    多大的缓冲区都不影响结果。这里照抄 Rust 的 4 块，是为了让 `next_u64`
    的拼法和它对得上。
    """

    def __init__(self, seed):
        if len(seed) != 32:
            raise ValueError("seed 必须是 32 字节")
        self.key = [int.from_bytes(seed[i:i + 4], "little") for i in range(0, 32, 4)]
        self.counter = 0
        self._buf = []
        self._idx = 0

    def _block(self, counter):
        # 布局：常量 4 个字 + 密钥 8 个字 + [计数器低, 计数器高, 流号低, 流号高]。
        # from_seed 把流号设为 0，所以后两个永远是 0。
        s = list(CONSTANTS) + list(self.key) + [
            counter & MASK32,
            (counter >> 32) & MASK32,
            0,
            0,
        ]
        x = list(s)
        for _ in range(10):                 # 20 轮 = 10 次双轮
            _quarter(x, 0, 4, 8, 12)
            _quarter(x, 1, 5, 9, 13)
            _quarter(x, 2, 6, 10, 14)
            _quarter(x, 3, 7, 11, 15)
            _quarter(x, 0, 5, 10, 15)
            _quarter(x, 1, 6, 11, 12)
            _quarter(x, 2, 7, 8, 13)
            _quarter(x, 3, 4, 9, 14)
        return [(x[i] + s[i]) & MASK32 for i in range(16)]

    def _refill(self):
        words = []
        for _ in range(4):                  # rand_chacha 的 BUF_BLOCKS
            words += self._block(self.counter)
            self.counter += 1
        self._buf = words
        self._idx = 0

    def next_u32(self):
        if self._idx >= len(self._buf):
            self._refill()
        v = self._buf[self._idx]
        self._idx += 1
        return v

    def next_u64(self):
        # rand_core 的 BlockRng：先取低 32 位，再取高 32 位。
        lo = self.next_u32()
        hi = self.next_u32()
        return (hi << 32) | lo

    def gen_range_u32(self, ubound):
        """`rand 0.8.5` 的 `UniformInt::<u32>::sample_single_inclusive(0, ubound-1)`。

        `ubound` 是开区间上界，即要取 `0..ubound` 里均匀的一个。

        算法是 Lemire 的乘法拒绝采样：
          - `v * ubound` 得到一个 64 位数，高 32 位是候选值，低 32 位是偏差量
          - 低 32 位如果落在「拒绝区」`[0, zone]`，就重抽

        `zone` 的算法照抄 Rust：

            let zone = (range << range.leading_zeros()).wrapping_sub(1);

        `leading_zeros` 在这里等价于 `32 - bit_length()`（ubound > 0 时）。
        """
        if ubound == 0:
            return self.next_u32()          # 调用方不会这么用；留着防除零
        zone = ((ubound << (32 - ubound.bit_length())) - 1) & MASK32
        while True:
            v = self.next_u32()
            prod = v * ubound
            if (prod & MASK32) <= zone:
                return prod >> 32


def shuffle(rng, arr):
    """`rand 0.8.5` 的 `SliceRandom::shuffle`：从后往前的 Fisher-Yates。

    等价于 `for i in (1..len).rev() { let j = rng.gen_range(0..=i); arr.swap(i, j); }`。
    """
    for i in range(len(arr) - 1, 0, -1):
        j = rng.gen_range_u32(i + 1)
        arr[i], arr[j] = arr[j], arr[i]
