export function roundTo(num: number, places?: number) {
  const factor = 10 ** (places ? places : 2);
  return Math.round(num * factor) / factor;
};

/** 1024 进制的人话字节数：`1536` → `1.5 KiB`。 */
export function formatBytes(bytes: number): string {
    if (!Number.isFinite(bytes) || bytes < 0) return '—';
    if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
    if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
    return `${Math.round(bytes)} B`;
}
