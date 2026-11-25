/** `/problem/:id/:track/history?user=<name>` */
import { useEffect, useMemo, useState, type KeyboardEvent, type MouseEvent, type TouchEvent } from 'react';
import { Link, useLoaderData } from 'react-router';
import { api } from '../api/client';
import { SubmissionLink } from '../components/Utils';
import type { HistoryGameEvent, HistoryResponse, HistorySubmitEvent } from '../api/types';
import EloRating from '../components/EloRating';


// ── data: events to points and segments ─────────────────────────────
type HistoryItem = HistorySubmitEvent | HistoryGameEvent;

/** 一段代码的对局区间：这次提交开始，下次提交之前。 */
type Segment = {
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
type Point = {
    /** 1 起的第几局（含被跳过的局，所以是真实的局号）。 */
    game: number;
    /** Elo 评分。 */
    value: number;
    /** 属于哪个 `Segment.index`。 */
    segment: number;
    event: HistoryGameEvent;
};

type Series = {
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
function buildSeries(items: HistoryItem[]): Series {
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
function splitRuns(points: Point[]): Point[][] {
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
function niceScale(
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


// ── drawing ──────────────────────────────────────────────────────────
/** 纯 SVG，不引图表库。颜色用 PicoCSS 变量，深浅主题自动跟随。 */

/** 画布尺寸。用 viewBox 缩放，所以这里写多少都不影响实际像素宽度。 */
const W = 760;
const H = 280;
const M = { top: 16, right: 16, bottom: 30, left: 48 };
const INNER_W = W - M.left - M.right;
const INNER_H = H - M.top - M.bottom;

/** 纵轴最小跨度，否则 2 分的变化会被拉满整个画布。 */
const RATING_MIN_SPAN = 100;

/** 点太多时不画每个点（否则是一条粗线），只保留悬停高亮和末点。 */
const DOT_LIMIT = 80;

function fmtValue(v: number): string {
    return `${Math.round(v)}`;
}

function fmtDateTime(iso: string): string {
    return new Date(iso).toLocaleString();
}


function RatingChart({ series, id }: { series: Series; id: string }) {
    // `null` = 没有悬停，显示最后一点。索引是点数组的，不是局号。
    const [hovered, setHovered] = useState<number | null>(null);

    // 依赖只写 `series`，`points.map` 每次都是新数组。
    const scale = useMemo(
        () => niceScale(series.points.map(p => p.value), { minSpan: RATING_MIN_SPAN, target: 5 }),
        [series],
    );

    const runs = useMemo(() => splitRuns(series.points), [series]);

    if (series.points.length === 0 || scale === null) {
        return (
            <div className="chart-empty">
                {series.games === 0
                    ? '还没有对局。打一局之后，这里会出现曲线。'
                    : `有 ${series.games} 局记录，但都没有评分（违规或历史数据），画不出线。`}
            </div>
        );
    }

    const games = series.games;
    // 横轴是局序号；真实局编号（recordId）在悬停读数里。
    const dx = games > 1 ? INNER_W / (games - 1) : 0;
    const xFor = (game: number) => M.left + (game - 1) * dx;
    const yFor = (value: number) => M.top
        + (1 - (value - scale.min) / (scale.max - scale.min)) * INNER_H;

    const last = series.points[series.points.length - 1];
    const activeIndex = hovered ?? series.points.length - 1;
    const active = series.points[activeIndex];
    const activeSegment = series.segments[active.segment];

    /** `1`, then evenly spaced; at most seven labels. */
    const xStep = Math.max(1, Math.ceil((games - 1) / 6));
    const xTicks: number[] = [];
    for (let g = 1; g <= games; g += xStep) xTicks.push(g);

    // 段边界落在两段之间的中点；中间没有对局，中点就是提交时刻。
    const boundaries = series.segments.slice(1).map(seg =>
        seg.firstGame > 0 ? xFor(seg.firstGame - 0.5) : null);

    // 鼠标位置按点击层宽度换算成局号，取最近的点。
    const nearest = (clientX: number, rect: DOMRect): number => {
        const ratio = rect.width > 0 ? (clientX - rect.left) / rect.width : 0;
        const targetGame = 1 + Math.min(1, Math.max(0, ratio)) * (games - 1);
        let best = 0;
        let bestDist = Infinity;
        for (let i = 0; i < series.points.length; i += 1) {
            const d = Math.abs(series.points[i].game - targetGame);
            if (d < bestDist) { bestDist = d; best = i; }
        }
        return best;
    };

    const onMove = (event: MouseEvent<SVGRectElement>) => {
        setHovered(nearest(event.clientX, event.currentTarget.getBoundingClientRect()));
    };
    const onTouch = (event: TouchEvent<SVGRectElement>) => {
        const touch = event.touches[0];
        if (!touch) return;
        setHovered(nearest(touch.clientX, event.currentTarget.getBoundingClientRect()));
    };
    /** 键盘也能读：左右键逐点移动，读屏会念 `aria-label`。 */
    const onKey = (event: KeyboardEvent<SVGSVGElement>) => {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        event.preventDefault();
        const delta = event.key === 'ArrowLeft' ? -1 : 1;
        setHovered(prev => {
            const from = prev ?? series.points.length - 1;
            return Math.min(series.points.length - 1, Math.max(0, from + delta));
        });
    };

    // Every submission gets its band, however many there are. Hiding them
    // past some count made "I submitted twenty times" look like ten.
    // One segment has nothing to divide, so the lines would only add noise.
    const showSeparators = series.segments.length > 1;

    return (
        <div className="chart">
            {/*
              读数区放在图外，而不是做成 SVG 里的浮层：
              浮层会遮住它正在解释的那段数据，窄屏上还会溢出。
              没悬停时显示最后一点，所以它同时也是一行「当前状态」。
            */}
            <div className="chart-readout" aria-live="polite">
                <Link className="chart-readout-link" to={`/problem/${id}/record/${active.event.recordId}`}>
                    #{active.event.recordId}
                </Link>
                {' · '}
                <b>{<EloRating rating={active.value}>{fmtValue(active.value)}</EloRating>}</b>
                {typeof active.event.ratingBefore === 'number'
                    ? <> {`(${active.value - active.event.ratingBefore >= 0 ? '+' : ''}${active.value - active.event.ratingBefore})`}</>
                    : null}
                {' · '}{active.event.result}
                {' · '}
                {activeSegment ? (
                    <> {'#'}{activeSegment.index + 1}
                        {activeSegment.codeHash
                            ? `/${activeSegment.language ?? ''}-${activeSegment.codeHash.slice(0, 7)}`
                            : ''}
                    </>
                ) : null}
                <span className="chart-readout-time"> · {fmtDateTime(active.event.at)}</span>
            </div>

            <svg
                viewBox={`0 0 ${W} ${H}`}
                className="chart-svg"
                role="img"
                tabIndex={0}
                aria-label={`Elo 评分曲线，共 ${games} 局，最后 ${Math.round(last.value)} 分`}
                onKeyDown={onKey}
                onFocus={() => setHovered(prev => prev ?? series.points.length - 1)}
                onBlur={() => setHovered(null)}
            >

                {/* One band per segment, alternating two shades so a code
                    change is visible at a glance.

                    Each band is bounded by **its own** first and last game,
                    not by the segment boundaries: a segment with no games has
                    no first game, and deriving its edges from the boundary
                    list made it fall back to the plot edges -- where it and
                    its neighbour each spanned the whole chart and overlapped,
                    washing the plot out. A zero-game segment draws nothing. */}
                {showSeparators && series.segments.map((seg, i) => {
                    if (seg.games === 0) return null;
                    // Half a game either side, so consecutive segments meet
                    // exactly and a real gap stays empty.
                    const left = Math.max(M.left, xFor(seg.firstGame - 0.5));
                    const right = Math.min(W - M.right, xFor(seg.lastGame + 0.5));
                    if (right <= left) return null;
                    return (
                        <rect
                            key={`band-${seg.index}`}
                            x={left}
                            y={M.top}
                            width={right - left}
                            height={INNER_H}
                            className={i % 2 === 0 ? 'chart-band' : 'chart-band--alt'}
                        />
                    );
                })}

                {/* 网格：横向，实线细线。绝不用虚线——虚线会被读成「阈值/预测」。 */}
                {scale.ticks.map(t => (
                    <g key={`y-${t}`}>
                        <line
                            x1={M.left} x2={W - M.right}
                            y1={yFor(t)} y2={yFor(t)}
                            className="chart-grid"
                        />
                        <text
                            x={M.left - 8} y={yFor(t)}
                            className="chart-tick-text"
                            textAnchor="end"
                            dominantBaseline="middle"
                        >
                            {fmtValue(t)}
                        </text>
                    </g>
                ))}

                {/* 段的竖线分隔 + 横轴上的段刻度 */}
                {boundaries.map((x, i) => x === null ? null : (
                    <g key={`sep-${i}`}>
                        {showSeparators && (
                            <line
                                x1={x} x2={x} y1={M.top} y2={M.top + INNER_H}
                                className="chart-separator"
                            />
                        )}
                        <line
                            x1={x} x2={x}
                            y1={M.top + INNER_H} y2={M.top + INNER_H + 4}
                            className="chart-axis-tick"
                        />
                    </g>
                ))}

                {/* X axis: the game number. */}
                {xTicks.map((g, i) => (
                    <text
                        key={`x-${g}`}
                        x={xFor(g)} y={H - M.bottom + 16}
                        className="chart-tick-text"
                        textAnchor={i === 0 ? 'start' : i === xTicks.length - 1 ? 'end' : 'middle'}
                    >
                        {g}
                    </text>
                ))}

                {/* 数据线：每个连续段一条 path。缺口就是「那几局没结算」。 */}
                {runs.map((run, i) => (
                    <path
                        key={`line-${i}`}
                        d={run.map((p, j) => `${j === 0 ? 'M' : 'L'}${xFor(p.game).toFixed(2)},${yFor(p.value).toFixed(2)}`).join(' ')}
                        className="chart-line"
                    />
                ))}

                {/* 点：点少时全画，点多时只画末点，避免把线糊成一条带子。 */}
                {series.points.length <= DOT_LIMIT && series.points.map((p, i) => (
                    <circle
                        key={`dot-${p.game}`}
                        cx={xFor(p.game)} cy={yFor(p.value)} r={3}
                        className={i === activeIndex ? 'chart-dot chart-dot--active' : 'chart-dot'}
                    />
                ))}

                {/* 末点直接标数值：一串点里只有最后一个带标签，不喧宾夺主。 */}
                <circle
                    cx={xFor(last.game)} cy={yFor(last.value)} r={4}
                    className="chart-dot chart-dot--active"
                />
                <text
                    x={xFor(last.game) + 8}
                    y={Math.max(yFor(last.value) - 8, M.top + 10)}
                    className="chart-end-label"
                    textAnchor={xFor(last.game) > W - M.right - 60 ? 'end' : 'start'}
                >
                    {fmtValue(last.value)}
                </text>

                {/* 悬停：十字线 + 高亮那个点 */}
                {hovered !== null && (
                    <line
                        x1={xFor(active.game)} x2={xFor(active.game)}
                        y1={M.top} y2={M.top + INNER_H}
                        className="chart-crosshair"
                    />
                )}
                {hovered !== null && (
                    <circle
                        cx={xFor(active.game)} cy={yFor(active.value)} r={5}
                        className="chart-dot chart-dot--active"
                    />
                )}

                {/* 命中层：盖住整个绘图区。比数据点大得多，鼠标不用瞄准。 */}
                <rect
                    x={M.left} y={M.top}
                    width={INNER_W} height={INNER_H}
                    fill="transparent"
                    onMouseMove={onMove}
                    onMouseLeave={() => setHovered(null)}
                    onTouchStart={onTouch}
                    onTouchMove={onTouch}
                    onTouchEnd={() => setHovered(null)}
                />
            </svg>

            <div className="chart-legend">
                <span className="chart-key" aria-hidden="true" />
                {'Elo Rating'}
            </div>
        </div>
    );
}

/** 每段代码的战绩表：图给形状，表给准确数字。 */
function SegmentTable({ series, id }: { series: Series; id: string }) {
    if (series.segments.length === 0) return null;
    return (
        <div className="div-table">
            <table className="segment-table">
                <thead>
                    <tr>
                        <th>#</th>
                        <th>Code</th>
                        <th>Games</th>
                        <th>W/L/D</th>
                        <th>Void</th>
                        <th>Winrate</th>
                        <th>Rating</th>
                    </tr>
                </thead>
                <tbody>
                    {series.segments.map(seg => {
                        const counted = seg.wins + seg.draws + seg.losses;
                        const rate = counted > 0 ? seg.wins / counted : null;
                        return (
                            <tr key={seg.index}>
                                <th>{seg.index + 1}</th>
                                <th>
                                    {seg.submissionId !== null && seg.codeHash
                                        ? <SubmissionLink id={id} sid={String(seg.submissionId)}>
                                              {`${seg.language ?? '?'}-${seg.codeHash.slice(0, 7)}`}
                                          </SubmissionLink>
                                        : '—'}
                                </th>
                                <th>{seg.games}</th>
                                <th>{`${seg.wins}/${seg.losses}/${seg.draws}`}</th>
                                <th>{seg.voided}</th>
                                <th>{rate === null ? '—' : `${(rate * 100).toFixed(1)}%`}</th>
                                <th>
                                    {seg.ratingFirst === null || seg.ratingLast === null
                                        ? '—'
                                        : seg.ratingFirst === seg.ratingLast
                                            ? `${seg.ratingLast}`
                                            : `${seg.ratingFirst} → ${seg.ratingLast}`}
                                </th>
                            </tr>
                        );
                    })}
                </tbody>
            </table>
        </div>
    );
}
// ── the page ─────────────────────────────────────────────────────────

type FetchState = {
    key: string;
    loading: boolean;
    error: string | null;
    data: HistoryResponse | null;
};

export default function History() {
    const data = useLoaderData();

    const problem = data.problem;
    const id: string = problem?.id ?? '';
    const track: string = data.track;
    // Whose curve: `?user=` when a link names someone, otherwise you.
    //
    // There is no picker and no candidate list -- the address is the only
    // way to name a person, so a link from the ladder or from a record is the
    // only way in. That keeps one source of truth: the page and the URL
    // cannot disagree because the URL *is* the input.
    const watched: string = data.watched;
    const me: string | null = data.user?.username ?? null;
    const user: string | null = watched || me;

    const [state, setState] = useState<FetchState>({
        key: '', loading: false, error: null, data: null,
    });

    const key = `${id}:${track}:${user ?? ''}`;

    useEffect(() => {
        if (!user || !id || !track) return;
        let cancelled = false;
        const load = async () => {
            setState({ key, loading: true, error: null, data: null });
            try {
                const res = await api.problems_id_tracks_id_history(id, track, user);
                const json = await res.json();
                if (cancelled) return;
                if (json && json.error) {
                    setState({ key, loading: false, error: json.error.message ?? '读取失败', data: null });
                } else {
                    setState({ key, loading: false, error: null, data: json as HistoryResponse });
                }
            } catch {
                if (!cancelled) {
                    setState({ key, loading: false, error: '网络错误，读不到对局历史。', data: null });
                }
            }
        };
        void load();
        return () => { cancelled = true; };
    }, [id, track, user, key]);

    // Stale data is worse than none: a half-second of the wrong person's
    // curve reads as fact.
    const current = state.key === key ? state : null;
    const series = current?.data ? buildSeries(current.data.items) : null;

    if (!me) {
        return (
            <div className="container">
                <p>Log in to see match history.</p>
            </div>
        );
    }

    return (
        <>
            <div className="container">
                <h2>
                    <Link to={`/problem/${id}/${track}`}>{problem?.title ?? id}</Link>
                    {' · '}{track}
                    {user && <> {' · '}{user}</>}
                </h2>
                {series && (
                    <p className="muted">
                        {series.segments.length} submissions, {series.games} games
                    </p>
                )}
            </div>
            <hr />

            <div className="container">
                {current?.loading && <p className="muted">Loading…</p>}
                {user && current?.error && <p className="error-text">{current.error}</p>}

                {series && (
                    <>
                        <RatingChart series={series} id={id} />
                        <SegmentTable series={series} id={id} />
                    </>
                )}
            </div>
        </>
    );
}