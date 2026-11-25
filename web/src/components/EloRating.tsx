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
