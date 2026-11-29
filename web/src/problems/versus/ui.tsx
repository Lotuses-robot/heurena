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
import { formatMiB } from "../../lib/format.js";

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

/**
 * 一条提交带没带模型、多大、哈希多少。
 *
 * 公开的是大小和哈希，内容永远不给（清单 §3.3）。没有模型时说「无模型」——
 * 「这个程序没带模型」本身也是有用的信息，不是缺值。
 */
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

// src/components/EloRating.tsx

/** 500 以下取色带最左端，2500 以上取最右端，中间线性插值。 */
const ANCHORS = [
    { at: 500,  l: 56.0, c: 0.230, h: 262 },
    { at: 750,  l: 58.5, c: 0.170, h: 240 },
    { at: 1000, l: 61.5, c: 0.110, h: 214 },
    { at: 1250, l: 61.5, c: 0.140, h: 186 },
    { at: 1500, l: 61.0, c: 0.170, h: 150 },
    { at: 1750, l: 61.5, c: 0.150, h: 118 },
    { at: 2000, l: 63.0, c: 0.130, h: 88  },
    { at: 2250, l: 62.5, c: 0.190, h: 60  },
    { at: 2500, l: 62.5, c: 0.250, h: 27  },
] as const;

const MIN = ANCHORS[0].at;
const MAX = ANCHORS[ANCHORS.length - 1].at;

function eloColor(rating: number): string {
    if (!Number.isFinite(rating)) return 'var(--pico-muted-color)';

    const clamped = Math.min(MAX, Math.max(MIN, rating));
    const t = (clamped - MIN) / (MAX - MIN);
    const pos = t * (ANCHORS.length - 1);
    const i = Math.min(ANCHORS.length - 2, Math.floor(pos));
    const f = pos - i;
    const a = ANCHORS[i];
    const b = ANCHORS[i + 1];

    const l = a.l + (b.l - a.l) * f;
    const c = a.c + (b.c - a.c) * f;
    const h = a.h + (b.h - a.h) * f;

    return `oklch(${l.toFixed(1)}% ${c.toFixed(3)} ${h.toFixed(1)})`;
}

export default function EloRating({ rating, className, children }: { rating: number, className?: string, children: string }) {
    return (
        <b
            className={className}
            style={{ color: eloColor(rating) }}
            title={`ELO ${rating}`}
        >
            {children}
        </b>
    );
}
