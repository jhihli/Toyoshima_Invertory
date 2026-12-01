'use client';
import React from 'react';
import type { Bid } from '@/app/lib/bidApi';

/**
 * Where a bid screenshot is while it is being read: a status circle plus the stage in plain
 * words (no timer). Stages come from the office analyzer's queue info and the bid's log.
 *
 *   sending → delivered / in line → reading → (done: the bid becomes "To review")
 */

type Stage = { key: 'send' | 'line' | 'read'; label: string; tone: 'blue' | 'amber' | 'red'; spin: boolean };

const STEPS: { key: Stage['key']; label: string }[] = [
  { key: 'send', label: '发送' },
  { key: 'line', label: '排队' },
  { key: 'read', label: '识别' },
];

const COLOR = { blue: '#1a5f8b', amber: '#a56b1f', red: '#a8402b' } as const;

export function readingStage(b: Pick<Bid, 'is_stale' | 'queue' | 'log'>): Stage {
  if (b.is_stale) return { key: 'read', label: '超过 35 分钟没有结果 — 请点 Read again 重试', tone: 'red', spin: false };
  const q = b.queue;
  if (q?.status === 'waiting') {
    const why = /training/i.test(q.wait_reason || '') ? 'GPU 正在训练' : '识别服务暂时不可用';
    return { key: 'line', label: `等待中：${why}，会自动继续`, tone: 'amber', spin: true };
  }
  if (q && q.position > 1) {
    return { key: 'line', label: `排队中 · 前面还有 ${q.images_ahead} 张图`, tone: 'blue', spin: true };
  }
  if (q) return { key: 'read', label: '正在识别截图…', tone: 'blue', spin: true };
  const delivered = (b.log || []).some(e => /已接收/.test(e.msg));
  return delivered
    ? { key: 'line', label: '已送达 office 服务器，等待识别', tone: 'blue', spin: true }
    : { key: 'send', label: '正在发送到 office 服务器…', tone: 'blue', spin: true };
}

/** The circle: a spinning arc while working, a solid ring with "!" when stuck. */
export function StatusCircle({ tone, spin, size = 16 }: { tone: Stage['tone']; spin: boolean; size?: number }) {
  const c = COLOR[tone];
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden style={{ flexShrink: 0 }}>
      <circle cx="12" cy="12" r="9.5" fill="none" stroke={c} strokeOpacity={spin ? 0.18 : 1} strokeWidth="3" />
      {spin ? (
        <path d="M12 2.5 a9.5 9.5 0 0 1 9.5 9.5" fill="none" stroke={c} strokeWidth="3" strokeLinecap="round">
          <animateTransform attributeName="transform" type="rotate" from="0 12 12" to="360 12 12" dur="0.9s" repeatCount="indefinite" />
        </path>
      ) : (
        <text x="12" y="16.5" textAnchor="middle" fontSize="13" fontWeight="700" fill={c}>!</text>
      )}
    </svg>
  );
}

/** Compact: circle + stage text (bid list rows). */
export function ReadingStatus({ b }: { b: Pick<Bid, 'is_stale' | 'queue' | 'log'> }) {
  const s = readingStage(b);
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, color: COLOR[s.tone], fontSize: 12 }}>
      <StatusCircle tone={s.tone} spin={s.spin} size={18} />
      {s.label}
    </span>
  );
}

/** Full: circle + stage text + the three steps (bid page while reading). */
export function ReadingSteps({ b }: { b: Pick<Bid, 'is_stale' | 'queue' | 'log'> }) {
  const s = readingStage(b);
  const at = STEPS.findIndex(x => x.key === s.key);
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 18px' }}>
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 9, color: COLOR[s.tone], fontSize: 13 }}>
        <StatusCircle tone={s.tone} spin={s.spin} size={20} />
        {s.label}
      </span>
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 11.5 }}>
        {STEPS.map((x, i) => {
          const done = i < at, now = i === at;
          const col = done ? 'var(--accent-2)' : now ? COLOR[s.tone] : 'var(--ink-4)';
          return (
            <React.Fragment key={x.key}>
              {i > 0 && <span style={{ width: 18, height: 1.5, background: done || now ? col : 'var(--hair-strong)' }} />}
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: col, fontWeight: now ? 600 : 400 }}>
                <span style={{
                  width: 8, height: 8, borderRadius: 4, boxSizing: 'border-box',
                  background: done ? col : now ? col : 'transparent', border: `1.5px solid ${col}`,
                }} />
                {x.label}
              </span>
            </React.Fragment>
          );
        })}
      </span>
    </div>
  );
}
