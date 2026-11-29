import type { ReactElement } from "react";
import { Link, useLoaderData } from "react-router";
import type { ProblemListResponse } from "../problems/shared/types";

export default function ProblemList() {
    const data = useLoaderData<ProblemListResponse>();
    const tbody: ReactElement[] = [];
    data.items.forEach((e) => {
        tbody.push((
            <tr key={e.id}>
                <td><b>{e.id}</b></td>
                {/* 题型的原始值做成一个 `.tag`：不加列，是因为这张表是唯一用
                    `<td>` 的轻表（风格约定 §1.6），多一列会把它变成另一种表；
                    而「这道题是工程题还是对战题」是点进去之前就该知道的，
                    塞在标题旁边最省事。`kind` 原样显示，不翻译（§2.1 规则 3）。 */}
                <td><Link to={`/problem/${e.id}`}>{e.title}</Link> <span className="tag">{e.kind}</span></td>
                {/* 状态原样显示四值之一（`upcoming` / `ongoing` / `ending` /
                    `ended`）。`ending` 是 2026-11-29 加的：截止已过、系统测试
                    还在跑（`docs/api.md` §2）。列表只列题，不展开结果，所以
                    这里不需要为它分支——它会以原词显示出来。 */}
                <td>{e.status}</td>
                <td>{e.endsAt}</td>
            </tr>
        ))
    });

    return (
        <table className="container">
            <thead>
                <tr>
                    <th>Id</th>
                    <th>Title</th>
                    <th>Status</th>
                    <th>Ends At</th>
                </tr>
            </thead>
            <tbody>
                {tbody}
            </tbody>
        </table>
    );
}