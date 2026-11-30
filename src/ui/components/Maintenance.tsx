// Maintenance badge (core API >= 1.13) and write-back indicator for records
// owned by a source system. Unchanged behaviour from the previous list page.
import React from 'react'
import { useTranslation } from 'react-i18next'
import type { MaintenanceInfo, ServerRecord } from '../lib/api'

const DAY_MS = 24 * 60 * 60 * 1000
// Upcoming windows are announced this far ahead ("Maintenance from …").
const UPCOMING_HORIZON_MS = DAY_MS

/** hh:mm when `iso` falls on the same calendar day as `now`, else dd.MM. hh:mm. */
function formatWhen(iso: string, lang: string | undefined, now: Date): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const sameDay = d.toDateString() === now.toDateString()
  return sameDay
    ? d.toLocaleTimeString(lang, { hour: '2-digit', minute: '2-digit' })
    : d.toLocaleString(lang, { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
}

export function maintenanceState(m: MaintenanceInfo, now: Date): 'active' | 'upcoming' | null {
  if (m.active === true) return 'active'
  if (m.next_start) {
    const start = new Date(m.next_start).getTime()
    if (!Number.isNaN(start) && start - now.getTime() <= UPCOMING_HORIZON_MS) return 'upcoming'
  }
  return null
}

/**
 * "Maintenance until hh:mm" (window or override running) or "Maintenance from …"
 * (next window within 24 h). The tooltip names the source, reason and end.
 *
 * Both badge modifiers are set on purpose: `lx-badge--maintenance` (shell with
 * the --lx-state-maintenance token) is declared after `lx-badge--paused` in the
 * host stylesheet and wins there; older shells fall back to the paused colour.
 */
export function MaintenanceBadge({ server }: { server: ServerRecord }) {
  const { t, i18n } = useTranslation('server_manager')
  const m = server.maintenance
  if (!m) return null
  const now = new Date()
  const state = maintenanceState(m, now)
  if (!state) return null
  const lang = i18n?.language || undefined

  const lines: string[] = []
  let label: string
  if (state === 'active') {
    label = m.until
      ? t('maintenance.until', { defaultValue: 'Maintenance until {{time}}', time: formatWhen(m.until, lang, now) })
      : t('maintenance.active', { defaultValue: 'Maintenance' })
    if (m.source === 'override') {
      const active = m.overrides.filter((o) => o.active)
      const sources = Array.from(new Set(active.map((o) => o.source).filter(Boolean)))
      lines.push(t('maintenance.sourceOverride', { defaultValue: 'Source: override ({{source}})', source: sources.join(', ') || '—' }))
      const reason = active.map((o) => o.reason).find(Boolean) ?? m.note
      if (reason) lines.push(t('maintenance.reason', { defaultValue: 'Reason: {{reason}}', reason }))
    } else {
      const sources = Array.from(new Set(m.windows.map((w) => w.source)))
      const inherited = m.windows.map((w) => w.inherited_from).find(Boolean)
      lines.push(
        t('maintenance.sourceWindow', { defaultValue: 'Source: maintenance window ({{source}})', source: sources.join(', ') || '—' })
        + (inherited ? ` · ${t('maintenance.inheritedFrom', { defaultValue: 'inherited from {{from}}', from: inherited })}` : ''),
      )
      if (m.note) lines.push(t('maintenance.reason', { defaultValue: 'Reason: {{reason}}', reason: m.note }))
    }
    if (m.until) lines.push(t('maintenance.end', { defaultValue: 'Ends: {{time}}', time: formatWhen(m.until, lang, now) }))
  } else {
    const start = formatWhen(m.next_start!, lang, now)
    label = t('maintenance.from', { defaultValue: 'Maintenance from {{time}}', time: start })
    const sources = Array.from(new Set(m.windows.map((w) => w.source)))
    lines.push(t('maintenance.nextStart', { defaultValue: 'Next window: {{time}}', time: start }))
    if (sources.length) lines.push(t('maintenance.sourceWindow', { defaultValue: 'Source: maintenance window ({{source}})', source: sources.join(', ') }))
  }

  return (
    <span
      className="lx-badge lx-badge--paused lx-badge--maintenance"
      title={lines.join('\n')}
      style={state === 'upcoming' ? { opacity: 0.7 } : undefined}
    >
      <span className="material-icons" style={{ fontSize: 13 }}>{state === 'active' ? 'construction' : 'schedule'}</span>
      {label}
    </span>
  )
}

/** Write-back progress for servers owned by a source system. */
export function SyncIndicator({ server }: { server: ServerRecord }) {
  const { t } = useTranslation('server_manager')
  if (server.sync_state === 'pending') {
    return (
      <span className="material-icons" style={{ fontSize: 16, color: 'var(--lx-text-muted)' }}
        title={t('list.syncPending', { defaultValue: 'Waiting for {{source}} to persist the change', source: server.source })}>
        sync
      </span>
    )
  }
  if (server.sync_state === 'failed') {
    return (
      <span className="material-icons" style={{ fontSize: 16, color: 'var(--lx-state-down)' }}
        title={server.sync_error || t('list.syncFailed', { defaultValue: 'Write-back failed' })}>
        sync_problem
      </span>
    )
  }
  return null
}
