import type { ReactElement } from "react";

export function TableRow({ a, b }: { a: string | ReactElement, b: ReactElement | string | number }) {
    return (
        <tr>
            <th>{a}</th>
            <th>{b}</th>
        </tr>
    );
}

/** 题目声明的资源文件：名字和大小，点名字下载原文件。 */
export type ResourceFile = { name: string, sizeBytes: number };

/**
 * 资源表。两种题型共用——资源是题包声明的，和题型无关。
 *
 * 没登录时服务端不给列表（`/resources` 要会话），所以空态分两种：
 * 未登录说「登录后可见」，登录了但列表为空说「没有资源」。混成一句会让
 * 人以为这道题真的没东西可下。
 */
export function ResourcesTable({ id, files, loggedIn }: {
    id: string;
    files: ResourceFile[] | null;
    loggedIn: boolean;
}) {
    if (!loggedIn) {
        return <p>登录后可见。</p>;
    }
    if (!files || files.length === 0) {
        return <p>这道题没有资源文件。</p>;
    }
    const rows: ReactElement[] = files.map(e => (
        <tr key={e.name}>
            <th>
                <a href={`/api/problem/${id}/resources/${encodeURIComponent(e.name)}`} download>{e.name}</a>
            </th>
            <th>{e.sizeBytes}</th>
        </tr>
    ));
    return (
        <div className="div-table">
            <table>
                <thead>
                    <tr>
                        <th>Files</th>
                        <th>Size</th>
                    </tr>
                </thead>
                <tbody>{rows}</tbody>
            </table>
        </div>
    );
}
