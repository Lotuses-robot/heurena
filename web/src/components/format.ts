/**
 * 字节数的显示。
 *
 * 单独一个文件而不是塞进 `pages/Utils.ts`：那个文件被 `pages/*` 用，
 * 而 `components/` 也要这两个函数。组件反过来 import 页面目录会形成
 * 「页面 → 组件 → 页面」的环，读代码时很难跟。放中间一层就没有这个问题。
 *
 * 两个函数的区别是有意的：
 *
 * - `formatBytes` 换单位，适合「这个东西多大」（代码文件、模型文件）。
 * - `formatMiB` 固定 MiB，适合「配额用了多少」——配额永远是大数，
 *   单位跳来跳去反而不好比较：「0.5 MiB / 512.0 MiB」比
 *   「512.0 KiB / 512.0 MiB」清楚。
 */

/** 1024 进制的人话字节数：`1536` → `1.5 KiB`。 */
export function formatBytes(bytes: number): string {
    if (!Number.isFinite(bytes) || bytes < 0) return '—';
    if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
    if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
    return `${Math.round(bytes)} B`;
}

/** 固定 MiB：`1572864` → `1.5 MiB`。 */
export function formatMiB(bytes: number): string {
    return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}