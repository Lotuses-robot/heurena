import { Link, useLoaderData } from "react-router";
import { roundTo } from "./Utils";
import type { ReactElement } from "react";
import { TableRow } from "../components/Utils";
import type { SubmissionDetail } from "../api/types";

function Group({ data }: { data: object }) {
    const elements: ReactElement[] = [];
    for (const [key, count] of Object.entries(data)) {
        elements.push(<TableRow key={key} a={ key } b = { count } />);
    }
    return (<>{elements}</>);
}

export default function Submisison() {
    const { submission, problem, id, sid } = useLoaderData() as {
        submission: SubmissionDetail;
        problem?: { title?: string };
        id: string;
        sid: string;
    };

    if (!submission) return <h2>No submission</h2>;

    // `firstGameAt` / `lastGameAt` 在「这局还没打过」时是 null。
    // `new Date(null)` 会显示 1970 年，比空白更误导。
    const when = (iso: string | null) => iso ? new Date(iso).toLocaleString() : '—';
    const counted = submission.outcomes.win + submission.outcomes.loss + submission.outcomes.draw;

    return (
        <div className="container">
            <h2>
                <Link to={`/problem/${id}`}>{problem?.title ?? id}</Link>
                {' · '}{submission.track}
                {' · '}{submission.username}
            </h2>
            <div className="container lr-container">
                <div className="left-container">
                    <h2> Reasons </h2>
                    <table className="big-table">
                        <tbody>
                            <Group data = {submission.outcomes} />
                        </tbody>
                    </table>
                    <h2> Tags </h2>
                    <table className="big-table">
                        <tbody>
                            <Group data = {submission.tags} />
                        </tbody>
                    </table>
                </div>
                <div className="right-container">
                    <h2> Information </h2>
                    <table className="big-table">
                        <tbody>
                            <TableRow a='Sid' b={ sid } />
                            <TableRow a='By' b={ <Link className="player-link" to={`/problem/${id}/${submission.track}/history?user=${encodeURIComponent(submission.username)}`}>{submission.username}</Link> } />
                            <TableRow a='Status' b={ submission.isActive ? 'Active' : 'Frozen' } />
                            <TableRow a='Total' b={ submission.games.toString() } />
                            <TableRow a='Language' b={ submission.language } />
                            <TableRow a='Hash' b={ submission.codeHash.substring(0, 14) } />
                            <TableRow a='Length' b={ submission.sizeBytes.toString() } />
                            {/* 模型规模和哈希是公开的（清单 §3.3）；内容永远不给。
                                这里是无条件的一行：没有模型时显示「无模型」，
                                因为「这个程序没带模型」本身也是有用的信息。 */}
                            <TableRow a='Model' b={ <ModelBadge modelBytes={submission.modelBytes} modelHash={submission.modelHash} /> } />
                        </tbody>
                    </table>
                    <h2> Stats </h2>
                    <table className="big-table">
                        <tbody>
                            <TableRow a='W/L/D' b={ `${submission.outcomes.win}/${submission.outcomes.loss}/${submission.outcomes.draw}` } />
                            {/* 胜率的分母和图表 `recent15` 用同一个定义：违规与
                                no_contest 不计入（平台不结算它们，见 `settle.py`）。
                                原版的分母把两者算进去了，同一个人的胜率在这里和
                                榜单上会不一样。 */}
                            <TableRow a='Win Rate' b={ counted > 0 ? `${roundTo(100 * submission.outcomes.win / counted)}%` : '—' } />
                            <TableRow a='First Game' b={ when(submission.firstGameAt) } />
                            <TableRow a='Last Game' b={ when(submission.lastGameAt) } />
                        </tbody>
                    </table>
                </div>
            </div>
            { submission?.code && (
                <div className="container">
                    <pre>
                        <code lang={ submission.language }>{ submission.code }</code>
                    </pre>
                </div>
            ) }
        </div>
    );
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