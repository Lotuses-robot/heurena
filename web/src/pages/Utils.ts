export function roundTo(num: number, places?: number) {
  const factor = 10 ** (places ? places : 2);
  return Math.round(num * factor) / factor;
};