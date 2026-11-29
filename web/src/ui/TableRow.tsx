import type { ReactElement } from "react";

export function TableRow({ a, b }: { a: string | ReactElement, b: string | ReactElement }) {
    return (
        <tr>
            <th>{a}</th>
            <th>{b}</th>
        </tr>
    );
}
