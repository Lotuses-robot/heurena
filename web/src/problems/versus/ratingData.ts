/** History 的数据半场：事件 → 分段与折线点。纯函数，脱离 React 可测：
 *
 *     node tools/check_rating_data.ts
 */
import type { HistoryGameEvent, HistorySubmitEvent } from './types';

// ── data: events to points and segments ─────────────────────────────
export type HistoryItem = HistorySubmitEvent | HistoryGameEvent;

/** 一段代码的对局区间：这次提交开始，下次提交之前。 */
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
    /** Elo 评分。 */
    value: number;
    /** 属于哪个 `Segment.index`。 */
    segment: number;
    event: HistoryGameEvent;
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


/** 遍历一次，得到分段和对局点。 */
export function buildSeries(items: HistoryItem[]): Series {
    const segments: Segment[] = [];
    let current = newSegment(0);
    const points: Point[] = [];
    let games = 0;
    let skipped = 0;

    for (const item of items) {
        if (item.type === 'submit') {
            // Every submit opens a segment, even when the previous one has no
            // games: a submission is a thing the player did, and hiding it
            // makes "I submitted three times and only see two rows" a puzzle.
            // Only the initial segment (no submission yet) is reused.
            if (current.submissionId !== null) {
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
    }

    // Same rule at the end: a submission with no games still happened, so it
    // still gets a row. The one exception is the initial segment, which only
    // exists to hold games that predate any submit in this response.
    if (current.submissionId !== null) segments.push(current);

    return { points, segments, games, skipped };
}

/** 按连续局号切成几段线：缺评分的局（违规）断开，不连过去。 */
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

type Scale = { min: number; max: number; step: number; ticks: number[] };

/** 1 / 2 / 5 × 10^k 里挑一个，让刻度落在人愿意读的数字上。 */
function niceStep(span: number, target: number): number {
    const rough = span / Math.max(1, target);
    const pow = 10 ** Math.floor(Math.log10(rough));
    const unit = rough / pow; // 1 <= unit < 10
    const mult = unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 5 ? 5 : 10;
    return mult * pow;
}

/** 算纵轴区间和刻度。`minSpan` 保证小幅波动不会被拉满画布。 */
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


