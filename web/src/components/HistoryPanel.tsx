/**
 * 题目页的「History」标签页：某个选手在一条赛道上的曲线。
 *
 * 结构上是三块：选手选择 + 模式切换（上面），图（`RatingChart`）和
 * 每段代码的战绩表（`SegmentTable`）。
 *
 * **数据什么时候取**：切到这个标签、并且有用户名之后才取，而不是页面一进来
 * 就取。`/history` 一次返回整条时间线（最多 1250 个事件、约 200 KB），
 * 而大多数人打开题目页并不看曲线。
 *
 * 选手名的候选从榜单里取——那也是「这个赛道上有谁」的权威名单。
 * 取不到就只是没有候选，输入框照样能用。
 */
import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { HistoryResponse } from '../api/types';
import RatingChart, { SegmentTable } from './RatingChart';
import { buildSeries, type Mode } from './ratingData';

type FetchState = {
    /** 这份数据是哪个人、哪条赛道的——切人时旧数据立刻失效，不用等清空。 */
    key: string;
    loading: boolean;
    error: string | null;
    data: HistoryResponse | null;
};

const MODE_LABEL: Record<Mode, string> = {
    rating: 'Elo 评分',
    r15: '近 15 局胜率',
};

export default function HistoryPanel({ id, track, me }: {
    id: string;
    track: string;
    /** 当前登录的用户名；没登录时为 null。历史接口要登录才能读。 */
    me: string | null;
}) {
    // 默认看自己。换赛道时 `track` 变了，但选手不变——用户看的是「这个人
    // 在两条赛道上的对比」，把人名重置回自己反而添乱。
    const [user, setUser] = useState(me ?? '');
    const [mode, setMode] = useState<Mode>('rating');
    const [state, setState] = useState<FetchState>({
        key: '', loading: false, error: null, data: null,
    });
    const [players, setPlayers] = useState<string[]>([]);

    const key = `${id}\u0000${track}\u0000${user}`;

    // 候选名单：每个 (题, 赛道) 取一次。失败静默——它只是输入提示。
    useEffect(() => {
        let cancelled = false;
        api.problems_id_tracks_id_ladder(id, track)
            .then(res => res.json())
            .then(json => {
                if (cancelled) return;
                const names: string[] = Array.isArray(json?.items)
                    ? json.items.map((e: { username?: unknown }) => e.username)
                        .filter((v: unknown): v is string => typeof v === 'string')
                    : [];
                setPlayers(names);
            })
            .catch(() => { /* 没有候选不影响使用 */ });
        return () => { cancelled = true; };
    }, [id, track]);

    useEffect(() => {
        if (!me || !user) return;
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
        // 组件卸载或换人时丢弃迟到的响应：否则先发后到的旧请求会盖掉新数据。
        return () => { cancelled = true; };
    }, [id, track, user, me, key]);

    // 数据必须属于当前的 (题, 赛道, 人)，否则宁可不显示——半秒的错位数据
    // 比空白更容易让人读错。
    const current = state.key === key ? state : null;

    if (!me) {
        return (
            <div className="container">
                <p>对局历史需要登录后才能查看。</p>
            </div>
        );
    }

    const series = current?.data ? buildSeries(current.data.items, mode) : null;

    return (
        <div className="container history-panel">
            <div className="history-controls">
                <label className="history-user">
                    <span>选手</span>
                    <input
                        type="text"
                        value={user}
                        list="history-players"
                        placeholder="用户名"
                        onChange={e => setUser(e.target.value.trim())}
                    />
                    <datalist id="history-players">
                        {players.map(name => <option key={name} value={name} />)}
                    </datalist>
                </label>
                <div className="cluster">
                    {(Object.keys(MODE_LABEL) as Mode[]).map(m => (
                        <button
                            key={m}
                            type="button"
                            className={`tag${m === mode ? ' button-chosen' : ''}`}
                            aria-pressed={m === mode}
                            onClick={() => setMode(m)}
                        >
                            {MODE_LABEL[m]}
                        </button>
                    ))}
                </div>
            </div>

            {!user && <p className="muted">在上面填一个用户名。</p>}
            {user && current?.loading && <p className="muted">正在读取 {user} 的对局历史…</p>}
            {user && current?.error && <p className="error-text">{current.error}</p>}

            {series && (
                <>
                    <div className="history-summary">
                        <b>{user}</b>
                        {' · '}{track}{' · '}
                        {series.segments.length} 段代码，{series.games} 局
                    </div>
                    <RatingChart series={series} mode={mode} />
                    <details className="history-table-details" open>
                        <summary>每段代码的战绩</summary>
                        <SegmentTable series={series} />
                    </details>
                </>
            )}
        </div>
    );
}