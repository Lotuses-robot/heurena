/**
 * 一条赛道、一个选手的 rating / 近 15 局胜率折线图。
 *
 * **纯 SVG，不引入图表库。** 理由和 `EloRating.tsx` 一样：这个图只需要
 * 「一堆点连成线 + 坐标轴 + 悬停」，用 D3 或 Recharts 要背一整棵依赖树，
 * 而手写下来不到 200 行，每一行都能读懂、能改。
 *
 * 数据变换全在 `ratingData.ts`，这里只管画。两件事分开，是为了让
 * 「算法对不对」和「图长什么样」能各自单独检查。
 *
 * 配色只取 PicoCSS 的 CSS 变量（`var(--pico-primary)` 等），所以浅色/深色
 * 主题切换时图跟着变，不需要第二套颜色。专属的几档（段底色、危险色）
 * 定义在 `main.css` 的 `.chart` 一节里。
 */
import { useMemo, useState, type KeyboardEvent, type MouseEvent, type TouchEvent } from 'react';
import type { Mode, Series } from './ratingData';
import { RATE_SCALE, RECENT_GAMES, niceScale, segmentWinRate, splitRuns } from './ratingData';

/** 画布尺寸。用 viewBox 缩放，所以这里写多少都不影响实际像素宽度。 */
const W = 760;
const H = 280;
const M = { top: 16, right: 16, bottom: 30, left: 48 };
const INNER_W = W - M.left - M.right;
const INNER_H = H - M.top - M.bottom;

/**
 * 评分纵轴的最小可见跨度。
 *
 * 没有它，1502 → 1504 的变化会被拉满整个画布，看起来像崩盘。
 * 100 分 ≈ 三个 K 值（32）的波动，也是「实力明显不同」的常用门槛：
 * 小于 100 分的变化，图上看起来就该是平的。
 */
const RATING_MIN_SPAN = 100;

/** 点太多时不画每个点（否则是一条粗线），只保留悬停高亮和末点。 */
const DOT_LIMIT = 80;

/** 分隔线画不下时（段太多），只在横轴上留刻度，并在图例里说明。 */
const BAND_LIMIT = 24;

function fmtValue(v: number, mode: Mode): string {
    return mode === 'rating' ? `${Math.round(v)}` : `${(v * 100).toFixed(0)}%`;
}

function fmtDateTime(iso: string): string {
    return new Date(iso).toLocaleString();
}

const RESULT_LABEL: Record<string, string> = {
    win: '胜',
    loss: '负',
    draw: '和',
    violation: '违规（不结算评分）',
    no_contest: '对手违规（不计）',
    unknown: '未知',
};

export default function RatingChart({ series, mode }: { series: Series; mode: Mode }) {
    // `null` 表示没有悬停，读数区显示最后一点。
    // 悬停索引是**点数组**的索引，不是局号：点数组会跳过错过的局，两者不能混用。
    const [hovered, setHovered] = useState<number | null>(null);

    // 依赖只写 `series` / `mode`：`series.points` 是 `series` 的一部分，
    // 而 `series.points.map(...)` 每次渲染都是新数组，写进依赖等于白算。
    const scale = useMemo(
        () => mode === 'r15'
            ? RATE_SCALE
            : niceScale(series.points.map(p => p.value), { minSpan: RATING_MIN_SPAN, target: 5 }),
        [series, mode],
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
    /**
     * 横轴的单位是「第几局」，不是时间。
     *
     * 为什么不用时间轴：几天的空档和一小时的连打会在时间轴上占完全不同的
     * 宽度，而「打了 N 局」才是评分的样本量。用户说的「按提交分段」也默认
     * 了这个单位——提交之间隔了多久不重要，中间打了多少局才重要。
     */
    const dx = games > 1 ? INNER_W / (games - 1) : 0;
    const xFor = (game: number) => M.left + (game - 1) * dx;
    const yFor = (value: number) => M.top
        + (1 - (value - scale.min) / (scale.max - scale.min)) * INNER_H;

    const last = series.points[series.points.length - 1];
    const activeIndex = hovered ?? series.points.length - 1;
    const active = series.points[activeIndex];
    const activeSegment = series.segments[active.segment];

    /** 横轴刻度：1 起步，最多 7 个。 */
    const xStep = Math.max(1, Math.ceil((games - 1) / 6));
    const xTicks: number[] = [];
    for (let g = 1; g <= games; g += xStep) xTicks.push(g);

    /**
     * 段与段之间的分界：取「上一段最后一局」和「下一段第一局」的中点，
     * 也就是 `下一段.firstGame - 0.5` 的位置。放在这里而不是某一局的
     * 正上方，是为了强调「这是提交的那一刻，不是某一局的结果」。
     */
    const boundaries = series.segments.slice(1).map(s => xFor(s.firstGame - 0.5));

    /**
     * 鼠标位置 → 最近的点。
     *
     * 命中层是覆盖整个绘图区的 `<rect>`，它的 CSS 宽度就是 `INNER_W` 个
     * viewBox 单位渲染出来的宽度。所以：
     *   0..1 的比例 = (clientX - rect.left) / rect.width
     *   对应的局号   = 1 + 比例 × (games - 1)
     * 然后找局号最近的点。点不密（最多 1250 个），线性扫足够快。
     */
    const nearest = (clientX: number, rect: DOMRect): number => {
        const t = rect.width > 0 ? (clientX - rect.left) / rect.width : 0;
        const targetGame = 1 + Math.min(1, Math.max(0, t)) * (games - 1);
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

    const showBands = series.segments.length > 1 && series.segments.length <= BAND_LIMIT;

    return (
        <div className="chart">
            {/*
              读数区放在图外，而不是做成 SVG 里的浮层：
              浮层会遮住它正在解释的那段数据，窄屏上还会溢出。
              没悬停时显示最后一点，所以它同时也是一行「当前状态」。
            */}
            <div className="chart-readout" aria-live="polite">
                <b>{hovered === null ? '最新' : '悬停'}</b>
                {' · 第 '}{active.game}{' 局'}
                {' · '}
                <b>{fmtValue(active.value, mode)}</b>
                {mode === 'rating' ? (
                    typeof active.event.ratingBefore === 'number'
                        ? <> {`(${active.value - active.event.ratingBefore >= 0 ? '+' : ''}${active.value - active.event.ratingBefore})`}</>
                        : null
                ) : (
                    <> {`（近 ${active.windowSize} 局 ${active.windowWins} 胜）`}</>
                )}
                {' · '}{RESULT_LABEL[active.event.result] ?? active.event.result}
                {activeSegment ? (
                    <> {' · 第 '}{activeSegment.index + 1}{' 段'}
                        {activeSegment.codeHash
                            ? ` ${activeSegment.language ?? ''}-${activeSegment.codeHash.slice(0, 7)}`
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
                aria-label={
                    mode === 'rating'
                        ? `Elo 评分曲线，共 ${games} 局，最后 ${Math.round(last.value)} 分`
                        : `最近 ${RECENT_GAMES} 局胜率曲线，共 ${games} 局，最后 ${(last.value * 100).toFixed(0)}%`
                }
                onKeyDown={onKey}
                onFocus={() => setHovered(prev => prev ?? series.points.length - 1)}
                onBlur={() => setHovered(null)}
            >
                {/* 段底色：交替两档。段太多时条纹会变成噪点，就不画了。 */}
                {showBands && series.segments.map((seg, i) => {
                    const left = i === 0 ? M.left : boundaries[i - 1];
                    const right = i === series.segments.length - 1
                        ? xFor(games) : boundaries[i];
                    return (
                        <rect
                            key={`band-${seg.index}`}
                            x={left}
                            y={M.top}
                            width={Math.max(0, right - left)}
                            height={INNER_H}
                            className={i % 2 === 0 ? 'chart-band' : 'chart-band chart-band--alt'}
                        />
                    );
                })}

                {/* 网格：横向，实线细线。绝不用虚线——虚线会被读成「阈值/预测」。 */}
                {scale.ticks.map(t => (
                    <g key={`y-${t}`}>
                        <line
                            x1={M.left} x2={W - M.right}
                            y1={yFor(t)} y2={yFor(t)}
                            className={mode === 'r15' && Math.abs(t - 0.5) < 1e-9
                                ? 'chart-grid chart-grid--mid' : 'chart-grid'}
                        />
                        <text
                            x={M.left - 8} y={yFor(t)}
                            className="chart-tick-text"
                            textAnchor="end"
                            dominantBaseline="middle"
                        >
                            {fmtValue(t, mode)}
                        </text>
                    </g>
                ))}

                {/* 段的竖线分隔 + 横轴上的段刻度 */}
                {boundaries.map((x, i) => (
                    <g key={`sep-${i}`}>
                        {showBands && (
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

                {/* 横轴刻度文字 */}
                {xTicks.map(g => (
                    <text
                        key={`x-${g}`}
                        x={xFor(g)} y={H - M.bottom + 16}
                        className="chart-tick-text"
                        textAnchor="middle"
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
                    {fmtValue(last.value, mode)}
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
                {mode === 'rating'
                    ? 'Elo 评分（每局结算后）'
                    : `最近 ${RECENT_GAMES} 局胜率（胜 ÷ 计入胜率的局数）`}
                {mode === 'rating' && series.skipped > 0 && (
                    <span className="chart-note">
                        · 跳过 {series.skipped} 局无评分的对局（违规或历史数据），线在此断开
                    </span>
                )}
                {series.segments.length > BAND_LIMIT && (
                    <span className="chart-note">· 段太多，图里没画分隔线；每段区间见下表</span>
                )}
            </div>
        </div>
    );
}

/**
 * 每段代码的战绩表。
 *
 * 图给形状，表给准确数字；同时照顾读屏和色觉障碍——不靠颜色也能拿到
 * 每个数。这也是数据可视化里「图不能是唯一的读数途径」的做法。
 */
export function SegmentTable({ series }: { series: Series }) {
    if (series.segments.length === 0) return null;
    return (
        <div className="div-table">
            <table className="segment-table">
                <thead>
                    <tr>
                        <th>#</th>
                        <th>代码</th>
                        <th>局</th>
                        <th>胜/和/负</th>
                        <th>违规</th>
                        <th>胜率</th>
                        <th>评分</th>
                    </tr>
                </thead>
                <tbody>
                    {series.segments.map(seg => {
                        const rate = segmentWinRate(seg);
                        return (
                            <tr key={seg.index}>
                                <th>{seg.index + 1}</th>
                                <th>
                                    {seg.codeHash
                                        ? <>{seg.language ?? '?'}-{seg.codeHash.slice(0, 7)}</>
                                        : '（提交记录缺失）'}
                                </th>
                                <th>
                                    {seg.firstGame === seg.lastGame
                                        ? `${seg.games}（第 ${seg.firstGame} 局）`
                                        : `${seg.games}（第 ${seg.firstGame}–${seg.lastGame} 局）`}
                                </th>
                                <th>{seg.wins}/{seg.draws}/{seg.losses}</th>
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