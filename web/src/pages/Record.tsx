import { useState } from "react";
import { useLoaderData, useParams } from "react-router";
import { CopyButton, DiffElement, TableRow } from "../components/Utils.js";
import EloRating from "../components/EloRating.js";

function Vanilla({ node }: { node: HTMLElement }) {
    return (
        <div ref={(host) => {
            if (!host) return;
            host.replaceChildren(node);          // 原子替换，不是 append
            return () => { host.replaceChildren(); };   // React 19 会调用它
        }} />
    );
}

export default function Record() {
    const data = useLoaderData();
    const {render, record} = data;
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
                        <TableRow a='Pid' b={params.id ?? ''} />
                        <TableRow a='Rid' b={params.rid ?? ''} />
                        <TableRow a='Track' b={record.track} />
                        <TableRow a={ <>A - <EloRating rating={record.ratingAAfter}>{record.playerA}</EloRating> · {record.languageA}</>} b={<DiffElement before={record.ratingABefore} after={record.ratingAAfter}></DiffElement>} />
                        <TableRow a={ <>B - <EloRating rating={record.ratingBAfter}>{record.playerB}</EloRating> · {record.languageB}</> } b={<DiffElement before={record.ratingBBefore} after={record.ratingBAfter}></DiffElement>} />
                        <TableRow a='Result' b={record.result} />
                        <TableRow a='End At' b={ new Date(record.finishedAt).toLocaleString() } />
                    </tbody>
                </table>
                <CopyButton text={JSON.stringify(record.data)}><>Copy Details</></CopyButton>
            </div>
        </div>
    )
}

