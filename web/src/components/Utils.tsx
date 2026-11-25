function deltaString(delta: number) {
    return delta > 0 ? `↑${delta}` : `↓${-delta}`;
}
export function DiffElement({ before, after, proceed }: { before: number | null, after: number, proceed?: (arg: number) => number }) {
    if (typeof before !== 'number') before = after; 
    if (!proceed) proceed = (arg: number): number => arg;
    const delta = proceed(after - before), deltaStr = deltaString(delta);
    after = proceed(after);
    return (
        delta === 0 ? (<>{after}</>) :
        (
            delta > 0 ? 
            (<b className="color-green">{after} ({deltaStr})</b>) : 
            (<b className="color-red">{after} ({deltaStr})</b>)
        )
    )
}

import { useClipboard } from "@reactuses/core";
import { useState, type ReactElement } from "react";
import { Link } from "react-router";

export function CopyButton({ text, children }: { text: string, children: ReactElement }) {
    const [, copy] = useClipboard();
    const [copied, setCopied] = useState(false);

    const handleCopy = async () => {
        try {
        await copy(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
        } catch {
        console.error("Failed to copy");
        }
    };

    return (
        <button onClick={handleCopy}>
        {copied ? "Copied!" : children}
        </button>
    );
}

export function SubmissionLink({ id, sid, children }: { id: string, sid: string, children: string }) {
    return (
        <Link to={`/problem/${id}/submission/${sid}`}>{ children }</Link>
    );
}

export function TableRow({ a, b }: { a: string | ReactElement, b: string | ReactElement }) {
    return (
        <tr>
            <th>{a}</th>
            <th>{b}</th>
        </tr>
    );
}
