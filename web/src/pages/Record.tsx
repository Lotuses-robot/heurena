import { useEffect, useState } from "react";
import { Link, useLoaderData, useParams } from "react-router";
import { CopyButton, DiffElement, TableRow } from "../components/Utils.js";
import EloRating from "../components/EloRating.js";
import { api } from "../api/client.js";

function Vanilla({ node }: { node: HTMLElement }) {
    return (
        <div ref={(host) => {
            if (!host) return;
            host.replaceChildren(node);          // 原子替换，不是 append
            return () => { host.replaceChildren(); };   // React 19 会调用它
        }} />
    );
}

/**
 * 一局里双方各带了多大的模型。
 *
 * **对局接口本身没有模型字段**（`/record/{rid}` 只给身份和结果），
 * 要单独读两条 `GET /submission/{id}`（清单 §3.3）。两个请求而不是一个，
 * 是因为接口按提交设计，没有批量版本——这一点没有绕过它。
 *
 * 公开接口，只要大小和哈希，不要内容。没有模型时显示「无模型」，
 * 因为「这局是 2 KiB 手写启发式 vs 60 MiB 神经网络」正是竞赛信息的一部分。
 */
function ModelCompare({ problemId, sidA, sidB, playerA, playerB }: {
    problemId: string;
    sidA: number | null;
    sidB: number | null;
    playerA: string;
    playerB: string;
}) {
    const [models, setModels] = useState<{
        a: { modelBytes: number, modelHash: string | null } | null,
        b: { modelBytes: number, modelHash: string | null } | null,
    }>({ a: null, b: null });

    useEffect(() => {
        let cancelled = false;
        const load = async (sid: number | null) => {
            if (sid === null) return null;
            try {
                const res = await api.problems_id_submission_sid(problemId, String(sid));
                if (!res.ok) return null;
                const json = await res.json();
                return {
                    modelBytes: json.modelBytes ?? 0,
                    modelHash: json.modelHash ?? null,
                };
            } catch {
                return null;
            }
        };
        void (async () => {
            const [a, b] = await Promise.all([load(sidA), load(sidB)]);
            if (!cancelled) setModels({ a, b });
        })();
        return () => { cancelled = true; };
    }, [problemId, sidA, sidB]);

    return (
        <TableRow
            a='Models'
            b={
                <>
                    <span title={playerA}>{models.a ? <ModelBadge {...models.a} /> : '…'}</span>
                    {' vs '}
                    <span title={playerB}>{models.b ? <ModelBadge {...models.b} /> : '…'}</span>
                </>
            }
        />
    );
}

export default function Record() {
    const data = useLoaderData();
    const {render, record, problem} = data;
    const params = useParams();
    const [board] = useState(() => data.record.data && render ? render.render(data.record.data, { replay: true }) : null);

    return (
        <div className="container lr-container">
            <div className="left-container">
                {
                    board ? <Vanilla node={board} /> : (<h2>本题没有渲染器，或记录过于古早，无详细对局信息</h2>)
                }
            </div>
            <div className="right-container">
                <h4>Game Imformations</h4>
                <table>
                    <tbody>
                        <TableRow a='Pid' b={ <Link to={`/problem/${params.id}`}>{problem?.title ?? params.id}</Link> } />
                        <TableRow a='Rid' b={params.rid ?? ''} />
                        <TableRow a='Track' b={record.track} />
                        <TableRow a={ <>A - <Link className="player-link" to={`/problem/${params.id}/${record.track}/history?user=${encodeURIComponent(record.playerA)}`}><EloRating rating={record.ratingAAfter}>{record.playerA}</EloRating></Link> · {record.languageA}</>} b={<DiffElement before={record.ratingABefore} after={record.ratingAAfter}></DiffElement>} />
                        <TableRow a={ <>B - <Link className="player-link" to={`/problem/${params.id}/${record.track}/history?user=${encodeURIComponent(record.playerB)}`}><EloRating rating={record.ratingBAfter}>{record.playerB}</EloRating></Link> · {record.languageB}</> } b={<DiffElement before={record.ratingBBefore} after={record.ratingBAfter}></DiffElement>} />
                        <TableRow a='Result' b={record.result} />
                        <TableRow a='End At' b={ new Date(record.finishedAt).toLocaleString() } />
                        {/* 老对局的 `submissionA/B` 是 null（L64 之前写的行），
                            此时两列都显示「…」——不猜，也不假装是「无模型」。 */}
                        <ModelCompare
                            problemId={params.id ?? ''}
                            sidA={record.submissionA ?? null}
                            sidB={record.submissionB ?? null}
                            playerA={record.playerA}
                            playerB={record.playerB}
                        />
                    </tbody>
                </table>
                <CopyButton text={JSON.stringify(record.data)}><>Copy Details</></CopyButton>
            </div>
        </div>
    )
}

/** Fixed MiB: quotas are always large numbers, so a unit that moves around
 * makes them hard to compare. */
function formatMiB(bytes: number): string {
    return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function ModelBadge({ modelBytes, modelHash }: {
    modelBytes: number;
    modelHash: string | null;
}) {
    if (!modelHash || modelBytes <= 0) {
        return <span className="muted">无模型</span>;
    }
    return (
        <span title={`sha256: ${modelHash}`}>
            {formatMiB(modelBytes)}
            {' '}<code className="model-hash-short">{modelHash.slice(0, 7)}</code>
        </span>
    );
}