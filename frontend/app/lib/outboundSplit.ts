/**
 * 出庫 for network switch pallets: after processing, what is left of every switch pallet is
 * mixed together, so the floor weighs it once. That one gross weight is split over the switch
 * pallets in proportion to each pallet's inbound weight — a light pallet never "leaves" heavier
 * than it came in, and the parts always add up to the weighed total exactly.
 */

/** A pallet's inbound weight for the split: In Wt Gross, else Actual Wt, else 0. */
export function inboundWeight(p: { in_weight_gross?: string | number | null; actual_weight?: string | number | null }): number {
  for (const v of [p.in_weight_gross, p.actual_weight]) {
    const n = parseFloat(String(v ?? ''));
    if (n > 0) return n;
  }
  return 0;
}

/**
 * Split `total` over `weights` proportionally (largest remainder), in whole pounds when the
 * total is whole, else in 0.01 lb. If no weight is known, the split is even.
 */
export function splitByWeight(total: number, weights: number[]): number[] {
  if (!weights.length || !(total > 0)) return weights.map(() => 0);
  const step = Number.isInteger(total) ? 1 : 0.01;
  const units = Math.round(total / step);
  const w = weights.some(x => x > 0) ? weights.map(x => (x > 0 ? x : 0)) : weights.map(() => 1);
  const sum = w.reduce((s, x) => s + x, 0);
  const raw = w.map(x => (units * x) / sum);
  const out = raw.map(Math.floor);
  let left = units - out.reduce((s, x) => s + x, 0);
  const order = raw.map((r, i) => [r - Math.floor(r), i] as const).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
  for (let k = 0; left > 0; k = (k + 1) % order.length, left--) out[order[k][1]] += 1;
  return out.map(u => Math.round(u * step * 100) / 100);
}
