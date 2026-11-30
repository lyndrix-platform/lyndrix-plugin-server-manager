// Field messages (check results attached to a field by the server) and their
// attribution to repeater rows. Attribution only reads the check `paths` the
// server sent (`input.<list>[<i>].<sub>`); nothing is judged here.
import React from 'react'
import type { Check, CheckMessage } from '../../lib/api'
import { toneColor, toneIcon, toneOf } from '../../lib/format'

export function MessageList({ messages, compact }: { messages: CheckMessage[]; compact?: boolean }) {
  if (!messages.length) return null
  // The same check can reach a field through several paths; show it once.
  const seen = new Set<string>()
  const unique = messages.filter((m) => (seen.has(m.id) ? false : (seen.add(m.id), true)))
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 2, marginTop: compact ? 2 : 4 }}>
      {unique.map((m) => {
        const tone = toneOf(m)
        const color = toneColor(tone)
        return (
          <div key={m.id} title={m.code} style={{ display: 'flex', alignItems: 'flex-start', gap: 4, fontSize: '0.7rem', lineHeight: 1.35, color }}>
            <span className="material-icons" style={{ fontSize: 13, marginTop: 1 }}>{toneIcon(tone)}</span>
            <span>{m.message || m.code}</span>
          </div>
        )
      })}
    </div>
  )
}

export interface Attributed {
  general: CheckMessage[]
  rows: Map<number, { row: CheckMessage[]; cells: Map<string, CheckMessage[]> }>
}

function escape(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** Split a list field's messages into per-row / per-cell buckets by check path. */
export function attributeRows(listPath: string, messages: CheckMessage[], checks: Check[] | undefined): Attributed {
  const out: Attributed = { general: [], rows: new Map() }
  const byId = new Map((checks ?? []).map((c) => [c.id, c]))
  const re = new RegExp(`^input\\.${escape(listPath)}\\[(\\d+)\\](?:\\.([^.[\\]]+))?`)
  for (const m of messages) {
    const paths = byId.get(m.id)?.paths ?? []
    let placed = false
    for (const p of paths) {
      const hit = re.exec(p)
      if (!hit) continue
      const index = Number(hit[1])
      const bucket = out.rows.get(index) ?? { row: [], cells: new Map<string, CheckMessage[]>() }
      if (hit[2]) bucket.cells.set(hit[2], [...(bucket.cells.get(hit[2]) ?? []), m])
      else bucket.row.push(m)
      out.rows.set(index, bucket)
      placed = true
      break
    }
    if (!placed) out.general.push(m)
  }
  return out
}
