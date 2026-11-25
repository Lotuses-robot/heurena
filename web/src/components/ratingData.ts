/**
 * 把 `GET .../history` 的事件流变成能直接画的两条曲线。
 *
 * **这个文件里没有 React。** 所有坐标、分段、窗口都在这里算好，
 * `RatingChart.tsx` 只负责把它们画成 SVG。分开的理由：
 * 算法可以单独读懂、单独改，不用在一堆 `<path>` 里找。
 *
 * 输入的形状见 `api/types.ts` 的 `HistoryResponse`：
 * 按时间排好序的 `submit` / `game` 事件，`result` 已经是**这个人的视角**。
 */
import type { HistoryGameEvent, HistorySubmitEvent, OwnResult } from '../api/types';

export type HistoryItem = HistorySubmitEvent | HistoryGameEvent;

/** 两种展示模式：Elo 评分，或近 N 局胜率。 */
export type Mode = 'rating' | 'r15';

/**
 * 「最近 N 局」的 N。用户的要求是 15。
 *
 * 它是导出常量而不是写死在函数里，因为「改成 20」应该是改一个数字，
 * 而不是改一段算法。
 */
export const RECENT_GAMES = 15;

/**
 * 一段代码的对局区间：从这次提交开始，到下一次提交之前。
 *
 * 为什么按提交分段而不是按时间：选手真正想知道的是「换代码前后有没有变好」，
 * 而换代码的时刻就是提交事件。时间轴上的空白（几天没打）不携带这个信息。
 */
export type Segment = {
    index: number;
    /** 这一段跑的提交 id / 代码哈希 / 语言；段开头没有提交事件时为 null。 */
    submissionId: number | null;
    codeHash: string | null;
    language: string | null;
    /** 1 起的首局 / 末局；没有对局的段是 0 / 0。 */
    firstGame: number;
    lastGame: number;
    /** 这一段的全部对局数（含违规）。 */
    games: number;
    wins: number;
    draws: number;
    losses: number;
    /** `violation` + `no_contest`：不结算评分、也不进胜率分母的局。 */
    voided: number;
    /** 这一段第一局结算后 / 最后一局结算后的评分，没有则 null。 */
    ratingFirst: number | null;
    ratingLast: number | null;
};

/** 折线上的一个点。 */
export type Point = {
    /** 1 起的第几局（含被跳过的局，所以是真实的局号）。 */
    game: number;
    /** rating 模式是 Elo；r15 模式是 0..1 的胜率。 */
    value: number;
    /** 属于哪个 `Segment.index`。 */
    segment: number;
    event: HistoryGameEvent;
    /** r15 模式：这个点用了多大的窗口、其中赢了几局。rating 模式为 undefined。 */
    windowWins?: number;
    windowSize?: number;
};

export type Series = {
    points: Point[];
    segments: Segment[];
    /** 对局总数（含违规）。 */
    games: number;
    /** rating 模式下因为没有评分而没画的局数。 */
    skipped: number;
};

function newSegment(index: number): Segment {
    return {
        index,
        submissionId: null,
        codeHash: null,
        language: null,
        firstGame: 0,
        lastGame: 0,
        games: 0,
        wins: 0,
        draws: 0,
        losses: 0,
        voided: 0,
        ratingFirst: null,
        ratingLast: null,
    };
}

/**
 * 这一局算不算进胜率。
 *
 * **只有 `win` / `loss` / `draw` 算。`violation` 和 `no_contest` 不算。**
 * 理由不是「我觉得」，是平台自己的账本就这么记的：
 *
 * - 违规局**不结算评分**（决议 L24，`settle.py` 里 `is_violation` 直接走
 *   `_void`，不调 `elo.new_ratings`），也**不计入匹配的十局**
 *   （L26，`outcomes.effective_game_sql`）。平台把它当作「这场没发生」。
 * - 对**被违规的一方**（`no_contest`）来说，他什么都没做错。把他算成输，
 *   等于替对手的违规连坐。
 * - 榜单那一列 Win Rate 用的也是同一个定义
 *   （`membership.wins_sql / losses_sql / draws_sql` 都套了
 *   `effective_game_sql`），分母是「胜 + 和 + 负」。
 *   如果这里换个算法，同一个人的胜率在榜单和图上会给出两个数——
 *   同一个词两个意思，比数字本身更糟。
 *
 * 和棋**进分母**（不算赢也不算输），这也是榜单的算法和国际象棋的惯例。
 *
 * 想让违规算输：把这里改成 `r === 'win' || r === 'loss' || r === 'draw'
 * || r === 'violation'`，再把 `else` 分支的计数改掉。只改这一个函数，
 * 图表和表格会一起变。
 */
function countsTowardWinRate(result: OwnResult): boolean {
    return result === 'win' || result === 'loss' || result === 'draw';
}

/**
 * 一次遍历，同时得到分段和对局点。
 *
 * 为什么只遍历一次：`items` 是按时间排好的，边扫边分段比「先分组再排序」
 * 少一次排序，也少一个「顺序不一致」的可能。
 */
export function buildSeries(items: HistoryItem[], mode: Mode): Series {
    const segments: Segment[] = [];
    let current = newSegment(0);
    const points: Point[] = [];
    /** r15 的滚动窗口：只装算进胜率的局，最多 RECENT_GAMES 个。 */
    const window: OwnResult[] = [];
    let games = 0;
    let skipped = 0;

    for (const item of items) {
        if (item.type === 'submit') {
            // 前面的段已经有对局了，提交才是真正的分界；否则（连续两次提交、
            // 或者第一局之前就提交过）把身份更新到当前段上——后一次提交说了算。
            if (current.games > 0) {
                segments.push(current);
                current = newSegment(segments.length);
            }
            current.submissionId = item.submissionId;
            current.codeHash = item.codeHash;
            current.language = item.language;
            continue;
        }

        games += 1;
        const seg = current;
        seg.games += 1;
        if (seg.firstGame === 0) seg.firstGame = games;
        seg.lastGame = games;

        if (item.result === 'win') seg.wins += 1;
        else if (item.result === 'loss') seg.losses += 1;
        else if (item.result === 'draw') seg.draws += 1;
        else seg.voided += 1;

        // 违规局的 ratingBefore/After 是 null（不结算），不能当成 0 画下去。
        if (typeof item.ratingAfter === 'number' && Number.isFinite(item.ratingAfter)) {
            if (seg.ratingFirst === null) seg.ratingFirst = item.ratingAfter;
            seg.ratingLast = item.ratingAfter;
        }

        if (mode === 'rating') {
            if (typeof item.ratingAfter === 'number' && Number.isFinite(item.ratingAfter)) {
                points.push({
                    game: games,
                    value: item.ratingAfter,
                    segment: seg.index,
                    event: item,
                });
            } else {
                skipped += 1;
            }
        } else {
            if (countsTowardWinRate(item.result)) {
                window.push(item.result);
                if (window.length > RECENT_GAMES) window.shift();
            }
            if (window.length > 0) {
                let wins = 0;
                for (const r of window) if (r === 'win') wins += 1;
                points.push({
                    game: games,
                    value: wins / window.length,
                    segment: seg.index,
                    event: item,
                    windowWins: wins,
                    windowSize: window.length,
                });
            }
        }
    }

    // 末尾那段没有对局就不进列表：它在图上是零宽度，在表里是一行空数据。
    // 注意它并没有丢——没有对局的提交本来也没有「换代码之后」可言。
    if (current.games > 0) segments.push(current);

    return { points, segments, games, skipped };
}

/**
 * 把点按「连续局号」切成几段折线。
 *
 * 为什么不画一条穿到底的线：rating 模式下缺评分的局（违规、历史数据）
 * 中间会留空。把左右两点直接连起来，等于声称那几局的评分是线性变化的，
 * 而实际上它根本没结算。断开比撒谎好。
 */
export function splitRuns(points: Point[]): Point[][] {
    const runs: Point[][] = [];
    let run: Point[] = [];
    for (const p of points) {
        if (run.length > 0 && p.game !== run[run.length - 1].game + 1) {
            runs.push(run);
            run = [];
        }
        run.push(p);
    }
    if (run.length > 0) runs.push(run);
    return runs;
}

export type Scale = { min: number; max: number; step: number; ticks: number[] };

/** 1 / 2 / 5 × 10^k 里挑一个，让刻度落在人愿意读的数字上。 */
function niceStep(span: number, target: number): number {
    const rough = span / Math.max(1, target);
    const pow = 10 ** Math.floor(Math.log10(rough));
    const unit = rough / pow; // 1 <= unit < 10
    const mult = unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 5 ? 5 : 10;
    return mult * pow;
}

/**
 * 给一组值算纵轴：包含全部值的「好看」区间和刻度。
 *
 * `minSpan` 是**最小可见跨度**。没有它，一段 1502 → 1504 的评分会被拉满
 * 整个画布，看起来像大起大落。给一个下限，等于承诺「小于这个幅度的变化
 * 看起来就是平的」。
 *
 * `min` / `max` 用来卡死边界，胜率用它锁在 0..100%。
 */
export function niceScale(
    values: number[],
    options: { minSpan?: number; target?: number; min?: number; max?: number } = {},
): Scale | null {
    if (values.length === 0) return null;
    const target = options.target ?? 4;
    const minSpan = options.minSpan ?? 0;
    const clampMin = options.min ?? -Infinity;
    const clampMax = options.max ?? Infinity;

    let lo = Math.min(...values);
    let hi = Math.max(...values);
    if (hi - lo < minSpan) {
        const mid = (lo + hi) / 2;
        lo = mid - minSpan / 2;
        hi = mid + minSpan / 2;
    }
    lo = Math.max(lo, clampMin);
    hi = Math.min(hi, clampMax);
    if (hi - lo < 1e-9) {
        // 所有值都贴在边界上（比如胜率恒为 100%）：往回让一格，否则除零。
        const room = Math.max(minSpan, 0.1);
        if (hi >= clampMax) lo = Math.max(clampMin, hi - room);
        else hi = Math.min(clampMax, lo + room);
    }

    const step = niceStep(hi - lo, target);
    const min = Math.floor(lo / step) * step;
    const max = Math.ceil(hi / step) * step;
    const count = Math.min(20, Math.round((max - min) / step));
    const ticks = Array.from(
        { length: count + 1 },
        (_, i) => Number((min + i * step).toFixed(6)),
    );
    return { min, max, step, ticks };
}

/** 一段代码在表里的胜率（0..1），没有计分局时返回 null。 */
export function segmentWinRate(seg: Segment): number | null {
    const counted = seg.wins + seg.draws + seg.losses;
    return counted > 0 ? seg.wins / counted : null;
}

/**
 * 胜率模式的纵轴：**固定 0%..100%**，不随数据伸缩。
 *
 * 为什么不和 rating 一样自适应：胜率本身就有天然的两个端点，
 * 而自适应会让不同的人、不同的时间段各用一把尺子——「60% 的线在图上很高」
 * 和「60% 的线在图上很矮」都取决于同一张图里的最大值，读起来会误判。
 * 固定 0..100 之后，任何一张胜率图之间的高低都可以直接比较。
 *
 * 代价是胜率波动通常只占中间一小段。这是诚实的代价：15 局里多赢一局
 * 就是 6.7 个百分点，本来就该看起来是「一点变化」，不是「陡壁」。
 */
export const RATE_SCALE: Scale = {
    min: 0,
    max: 1,
    step: 0.2,
    ticks: [0, 0.2, 0.4, 0.6, 0.8, 1],
};