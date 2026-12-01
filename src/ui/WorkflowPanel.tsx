// Workflow of one stored configuration: state, offered transitions with the
// server's reasons, approvals, evidence, deadlines, locked fields — plus the
// history timeline and export buttons. Who may do what is decided by the
// server (`allowed`, `can_decide`); this panel only offers what it was told.
import React, { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ApiError, serverManagerApi } from './lib/api'
import type { ApprovalRecord, ApprovalView, CatalogOverview, HistoryEntry, Transition, TransitionResult, WorkflowView } from './lib/api'
import { downloadText, formatDateTime, formatPlain, shortHash, type Tone } from './lib/format'
import { ApprovalStatusBadge } from './components/ReviewPanel'
import { ErrorView } from './components/ErrorView'
import { Alert, Badge, Button, Card, ConfirmDialog, Ico, Spinner, ToneBadge, fieldLabel, mutedText } from './components/ui'

const DEADLINE_TONE: Record<string, Tone> = { running: 'accent', paused: 'warning', overdue: 'error', not_started: 'neutral', unknown: 'warning', met: 'success', missed: 'error' }

function StateTrail({ view }: { view: WorkflowView }) {
  const { t } = useTranslation('server_manager')
  const state = view.state
  if (!state) return null
  const states = view.states ?? []
  // The server reports the states an expiry passed through (possibly none).
  const labelOfState = (id: string) => states.find((s) => s.id === id)?.label ?? id
  const hops = Array.isArray(state.expired_from) ? state.expired_from : state.expired_from ? [state.expired_from] : []
  const expiredFrom = hops.map(labelOfState).join(', ')
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <Badge color={state.final ? 'var(--lx-state-unknown)' : 'var(--lx-accent)'} dot>{state.label}</Badge>
        {!state.editable && <Badge color="var(--lx-text-muted)" icon="lock">{t('workflow.notEditable', { defaultValue: 'not editable' })}</Badge>}
        {state.entered_at && <span style={mutedText}>{t('workflow.since', { defaultValue: 'since {{at}}', at: formatDateTime(state.entered_at) })}</span>}
        {state.expires_at && <span style={{ ...mutedText, color: 'var(--lx-state-paused)' }}>{t('workflow.expires', { defaultValue: 'expires {{at}}', at: formatDateTime(state.expires_at) })}</span>}
        {expiredFrom && <span style={mutedText}>{t('workflow.expiredFrom', { defaultValue: 'returned from {{state}} after expiry', state: expiredFrom })}</span>}
      </div>
      {states.length > 1 && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexWrap: 'wrap', fontSize: '0.7rem' }}>
          {states.map((s, i) => (
            <React.Fragment key={s.id}>
              <span style={{
                padding: '1px 8px', borderRadius: 999,
                border: `1px solid ${s.id === state.id ? 'var(--lx-accent)' : 'var(--lx-border-soft)'}`,
                color: s.id === state.id ? 'var(--lx-accent)' : 'var(--lx-text-muted)',
                fontWeight: s.id === state.id ? 700 : 400,
              }}>{s.label}</span>
              {i < states.length - 1 && <Ico name="chevron_right" size={12} color="var(--lx-text-muted)" />}
            </React.Fragment>
          ))}
        </div>
      )}
    </div>
  )
}

function TransitionButton({ transition, busy, onRun }: { transition: Transition; busy: boolean; onRun: (t: Transition) => void }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
      <Button label={transition.label} icon={transition.allowed ? 'play_arrow' : 'block'} variant={transition.allowed ? 'primary' : 'default'}
        disabled={!transition.allowed || busy} onClick={() => onRun(transition)}
        title={transition.reasons.map((r) => r.message).join('\n') || undefined} />
      {!transition.allowed && transition.reasons.length > 0 && (
        <ul style={{ margin: 0, paddingLeft: '1rem', fontSize: '0.66rem', color: 'var(--lx-text-muted)' }}>
          {transition.reasons.map((r, i) => <li key={i}>{r.message}</li>)}
        </ul>
      )}
    </div>
  )
}

function DecideForm({ approval, busy, onDecide }: {
  approval: ApprovalView; busy: boolean
  onDecide: (decision: 'granted' | 'rejected', reason: string, evidence: string) => void
}) {
  const { t } = useTranslation('server_manager')
  const [reason, setReason] = useState('')
  const [evidence, setEvidence] = useState('')
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 6 }}>
      <textarea className="lx-textarea" style={{ minHeight: 48 }} value={reason} onChange={(e) => setReason(e.target.value)}
        placeholder={t('workflow.reason', { defaultValue: 'Reason' })} maxLength={2000} />
      <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
        <label style={fieldLabel}>
          {t('workflow.evidenceReference', { defaultValue: 'Evidence reference' })}
          {approval.evidence_required && <span style={{ color: 'var(--lx-accent)' }}> * {t('workflow.required', { defaultValue: 'required' })}</span>}
        </label>
        <input className="lx-input" value={evidence} onChange={(e) => setEvidence(e.target.value)} maxLength={500}
          placeholder={t('workflow.evidencePlaceholder', { defaultValue: 'Document number, ticket, link …' })} />
      </div>
      <div style={{ display: 'flex', gap: 6 }}>
        <Button label={t('workflow.grant', { defaultValue: 'Grant' })} icon="check" variant="primary" disabled={busy}
          onClick={() => onDecide('granted', reason, evidence)} />
        <Button label={t('workflow.reject', { defaultValue: 'Reject' })} icon="close" variant="danger" disabled={busy}
          onClick={() => onDecide('rejected', reason, evidence)} />
      </div>
    </div>
  )
}

function ApprovalsCard({ view, records, busy, onDecide, onRevoke }: {
  view: WorkflowView; records: ApprovalRecord[]; busy: boolean
  onDecide: (a: ApprovalView, decision: 'granted' | 'rejected', reason: string, evidence: string) => void
  onRevoke: (approvalId: number) => void
}) {
  const { t } = useTranslation('server_manager')
  const [open, setOpen] = useState<string | null>(null)
  if (!view.approvals.length && !records.length) return null
  return (
    <Card title={t('workflow.approvals', { defaultValue: 'Approvals' })} icon="verified_user">
      {view.approvals.map((a) => {
        const key = `${a.type}:${a.subject}`
        return (
          <div key={key} style={{ paddingBottom: 8, borderBottom: '1px solid var(--lx-border-soft)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ fontWeight: 600, fontSize: '0.8rem', color: 'var(--lx-text)' }}>{a.label}</span>
              <ApprovalStatusBadge status={a.status} />
              {a.evidence_required && <Badge color="var(--lx-state-paused)" icon="description">{t('workflow.evidenceRequired', { defaultValue: 'evidence required' })}</Badge>}
              {a.valid_until && <span style={mutedText}>{t('workflow.validUntil', { defaultValue: 'valid until {{at}}', at: formatDateTime(a.valid_until) })}</span>}
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
                {a.can_decide && a.status !== 'granted' && (
                  <Button label={open === key ? t('common.cancel', { defaultValue: 'Cancel' }) : t('workflow.decide', { defaultValue: 'Decide' })}
                    icon="gavel" onClick={() => setOpen(open === key ? null : key)} />
                )}
                {a.can_decide && a.status === 'granted' && a.approval_id !== null && (
                  <Button label={t('workflow.revoke', { defaultValue: 'Revoke' })} icon="undo" variant="danger" disabled={busy}
                    onClick={() => onRevoke(a.approval_id as number)} />
                )}
              </span>
            </div>
            <div style={{ fontSize: '0.74rem', color: 'var(--lx-text)', marginTop: 2 }}>{a.message}</div>
            {a.roles.length > 0 && <div style={mutedText}>{t('review.decidedBy', { defaultValue: 'Decided by: {{roles}}', roles: a.roles.join(', ') })}</div>}
            {open === key && <DecideForm approval={a} busy={busy} onDecide={(d, r, e) => onDecide(a, d, r, e)} />}
          </div>
        )
      })}
      {records.length > 0 && (
        <details>
          <summary style={{ ...mutedText, cursor: 'pointer' }}>{t('workflow.decisions', { defaultValue: 'Recorded decisions ({{count}})', count: records.length })}</summary>
          <table className="lx-table" style={{ width: '100%', fontSize: '0.72rem', marginTop: 6 }}>
            <tbody>
              {records.map((r) => (
                <tr key={r.id}>
                  <td className="lx-mono">{r.type}</td>
                  <td><ApprovalStatusBadge status={r.decision} /></td>
                  <td>{r.decided_by ?? '—'}{r.decided_role ? ` (${r.decided_role})` : ''}</td>
                  <td>{formatDateTime(r.decided_at)}</td>
                  <td>{r.reason ?? ''}{r.evidence ? ` · ${r.evidence}` : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </Card>
  )
}

function EvidenceCard({ view, busy, onAdd }: { view: WorkflowView; busy: boolean; onAdd: (name: string, reference: string) => void }) {
  const { t } = useTranslation('server_manager')
  const [name, setName] = useState('')
  const [reference, setReference] = useState('')
  const entries = Object.entries(view.evidence ?? {})
  // Suggest the approval types that ask for evidence; any name can be typed.
  const asked = view.evidence_names ?? []
  const suggestions = Array.from(new Set([...asked.map((a) => a.name), ...view.approvals.filter((a) => a.evidence_required).map((a) => a.type)]))
  const missing = asked.filter((a) => !(view.evidence ?? {})[a.name])
  return (
    <Card title={t('workflow.evidence', { defaultValue: 'Evidence' })} icon="description">
      {missing.length > 0 && (
        <div style={mutedText}>
          {t('workflow.evidenceAsked', { defaultValue: 'Asked for on the way:' })}{' '}
          {missing.map((a, i) => (
            <React.Fragment key={a.name}>
              {i > 0 && ', '}
              <a href="#" onClick={(e) => { e.preventDefault(); setName(a.name) }} style={{ color: 'var(--lx-accent)' }}>{a.label}</a>
              {' '}<span className="lx-mono">({a.name})</span>
            </React.Fragment>
          ))}
        </div>
      )}
      {entries.length === 0
        ? <div style={mutedText}>{t('workflow.noEvidence', { defaultValue: 'No evidence on file.' })}</div>
        : entries.map(([key, e]) => (
          <div key={key} style={{ fontSize: '0.76rem', color: 'var(--lx-text)' }}>
            <span className="lx-mono" style={{ fontWeight: 600 }}>{key}</span>: {e.reference}
            <span style={{ ...mutedText, marginLeft: 6 }}>{e.recorded_by} · {formatDateTime(e.recorded_at)}</span>
          </div>
        ))}
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 3, flex: '1 1 140px' }}>
          <label style={fieldLabel}>{t('workflow.evidenceName', { defaultValue: 'Name' })}</label>
          <input className="lx-input" list="sm-evidence-names" value={name} onChange={(e) => setName(e.target.value)} maxLength={96} />
          <datalist id="sm-evidence-names">{suggestions.map((s) => <option key={s} value={s} />)}</datalist>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 3, flex: '2 1 200px' }}>
          <label style={fieldLabel}>{t('workflow.evidenceReference', { defaultValue: 'Evidence reference' })}</label>
          <input className="lx-input" value={reference} onChange={(e) => setReference(e.target.value)} maxLength={500} />
        </div>
        <Button label={t('workflow.addEvidence', { defaultValue: 'Add' })} icon="add" disabled={busy || !name.trim() || !reference.trim()}
          onClick={() => { onAdd(name.trim(), reference.trim()); setName(''); setReference('') }} />
      </div>
    </Card>
  )
}

function DeadlinesCard({ view }: { view: WorkflowView }) {
  const { t } = useTranslation('server_manager')
  const events = Object.entries(view.events ?? {})
  if (!view.deadlines.length && !events.length) return null
  return (
    <Card title={t('workflow.deadlines', { defaultValue: 'Deadlines and events' })} icon="event">
      {view.deadlines.map((d) => (
        <div key={d.id} style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', fontSize: '0.76rem', color: 'var(--lx-text)' }}>
          <span style={{ fontWeight: 600 }}>{d.label}</span>
          <ToneBadge tone={DEADLINE_TONE[d.status] ?? 'neutral'}>{t(`deadline.${d.status}`, { defaultValue: d.status })}</ToneBadge>
          {d.due_at && <span>{t('workflow.due', { defaultValue: 'due {{at}}', at: formatDateTime(d.due_at) })}</span>}
          {d.reason && <span style={mutedText}>{d.reason}</span>}
        </div>
      ))}
      {events.map(([key, e]) => (
        <div key={key} style={{ fontSize: '0.72rem', color: 'var(--lx-text-muted)' }}>
          <span className="lx-mono">{key}</span>: {formatDateTime(e.at)} {e.confirmed ? '✓' : ''}
        </div>
      ))}
    </Card>
  )
}

export function HistoryTimeline({ entries }: { entries: HistoryEntry[] }) {
  const { t } = useTranslation('server_manager')
  return (
    <Card title={t('history.title', { defaultValue: 'History' })} icon="history">
      {entries.length === 0
        ? <div style={mutedText}>{t('history.empty', { defaultValue: 'No entries.' })}</div>
        : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 0 }}>
            {entries.map((h) => {
              const details = Object.entries(h.detail ?? {})
              return (
                <div key={h.id} style={{ display: 'flex', gap: 10, padding: '0.35rem 0', borderLeft: '2px solid var(--lx-border-soft)', paddingLeft: 10, marginLeft: 4 }}>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: '0.78rem', color: 'var(--lx-text)', fontWeight: 600 }}>
                      {t(`history.action.${h.action}`, { defaultValue: h.action.replace(/_/g, ' ') })}
                      {h.revision !== null && <span style={{ ...mutedText, fontWeight: 400, marginLeft: 6 }}>{t('history.revision', { defaultValue: 'rev. {{revision}}', revision: h.revision })}</span>}
                    </div>
                    <div style={mutedText}>
                      {formatDateTime(h.at)} · {h.actor ?? '—'}
                      {h.catalog_hash && <> · <span className="lx-mono">{shortHash(h.catalog_hash)}</span></>}
                    </div>
                    {details.length > 0 && (
                      <div style={{ fontSize: '0.68rem', color: 'var(--lx-text-muted)', overflowWrap: 'anywhere' }}>
                        {details.map(([k, v]) => `${k}: ${formatPlain(v, t)}`).join(' · ')}
                      </div>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
    </Card>
  )
}

export function ExportButtons({ catalog, run }: {
  catalog: CatalogOverview
  run: (exportId: string) => Promise<{ content: string; filename: string; content_type: string }>
}) {
  const { t } = useTranslation('server_manager')
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  if (!catalog.exports.length) return null
  return (
    <Card title={t('export.title', { defaultValue: 'Exports' })} icon="download">
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        {catalog.exports.map((e) => (
          <Button key={e.id} icon="download" disabled={busy !== null}
            label={e.format ? `${e.label} (${e.format})` : e.label}
            onClick={async () => {
              setBusy(e.id); setError(null)
              try {
                const res = await run(e.id)
                downloadText(res.content, res.filename, res.content_type)
              } catch (err) { setError(err) } finally { setBusy(null) }
            }} />
        ))}
      </div>
      <ErrorView error={error} />
    </Card>
  )
}

export default function WorkflowPanel({ serverId, onChanged }: { serverId: number; onChanged?: () => void }) {
  const { t, i18n } = useTranslation('server_manager')
  const locale = i18n?.language || undefined
  const [view, setView] = useState<WorkflowView | null>(null)
  const [records, setRecords] = useState<ApprovalRecord[]>([])
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const [pending, setPending] = useState<Transition | null>(null)
  const [outputs, setOutputs] = useState<TransitionResult['outputs']>([])

  const load = useCallback(async () => {
    try {
      const [v, a] = await Promise.all([serverManagerApi.workflow(serverId, locale), serverManagerApi.listApprovals(serverId)])
      setView(v); setRecords(a.approvals)
    } catch (err) { setError(err) }
  }, [serverId, locale])

  useEffect(() => { void load() }, [load])

  const act = useCallback(async (fn: () => Promise<WorkflowView | null>) => {
    setBusy(true); setError(null)
    try {
      const next = await fn()
      if (next) setView(next)
      const a = await serverManagerApi.listApprovals(serverId)
      setRecords(a.approvals)
      onChanged?.()
    } catch (err) {
      setError(err)
      // A stale view is the usual reason for a refusal: show the current one.
      if (err instanceof ApiError && err.code === 'STALE_REVISION') void load()
    } finally { setBusy(false) }
  }, [serverId, onChanged, load])

  const runTransition = (tr: Transition) => {
    if (!view) return
    void act(async () => {
      const res = await serverManagerApi.transition(serverId, tr.id, {
        revision: view.server.revision, catalog_hash: view.evaluation.catalog.hash,
      })
      setOutputs(res.outputs)
      return serverManagerApi.workflow(serverId, locale)
    })
  }

  if (!view) return error ? <ErrorView error={error} /> : <Spinner />

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
      <Card title={t('workflow.title', { defaultValue: 'Workflow' })} icon="account_tree"
        actions={<Button label={t('common.refresh', { defaultValue: 'Refresh' })} icon="refresh" disabled={busy} onClick={() => void load()} />}>
        {!view.workflow
          ? <div style={mutedText}>{t('workflow.none', { defaultValue: 'This product has no workflow.' })}</div>
          : (
            <>
              <StateTrail view={view} />
              {view.transitions.length > 0 && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: 10 }}>
                  {view.transitions.map((tr) => (
                    <TransitionButton key={tr.id} transition={tr} busy={busy} onRun={(x) => (x.confirm ? setPending(x) : runTransition(x))} />
                  ))}
                </div>
              )}
              {view.state?.final && <div style={mutedText}>{t('workflow.final', { defaultValue: 'Final state — no further transitions.' })}</div>}
              {!view.state?.final && view.transitions.length === 0 && (
                <div style={mutedText}>{t('workflow.resting', { defaultValue: 'No step is open. To change or decommission this server, use "Edit configuration" and choose the operation there.' })}</div>
              )}
              {(view.locked ?? []).length > 0 && (
                <div style={{ fontSize: '0.72rem', color: 'var(--lx-text-muted)', display: 'flex', gap: 4, alignItems: 'center', flexWrap: 'wrap' }}>
                  <Ico name="lock" size={14} />
                  {t('workflow.locked', { defaultValue: 'Locked fields:' })}
                  {(view.locked ?? []).map((f) => <span key={f} className="lx-mono">{f}</span>)}
                </div>
              )}
              {view.roles.length > 0 && (
                <div style={mutedText}>{t('workflow.yourRoles', { defaultValue: 'Your roles: {{roles}}', roles: view.roles.join(', ') })}</div>
              )}
            </>
          )}
        <ErrorView error={error} />
        {outputs.length > 0 && (
          <Alert tone="success" icon="task_alt">
            <div>{t('workflow.actionsRun', { defaultValue: 'Actions of the transition:' })}</div>
            <ul style={{ margin: '2px 0 0', paddingLeft: '1.1rem' }}>
              {outputs.map((o, i) => (
                <li key={i}>
                  {o.type}{o.name ? ` ${o.name}` : ''}{o.ok ? '' : ` — ${o.error ?? t('common.failed', { defaultValue: 'The request failed.' })}`}
                  {o.content && o.filename && (
                    <> · <a href="#" style={{ color: 'var(--lx-accent)' }} onClick={(e) => { e.preventDefault(); downloadText(o.content as string, o.filename as string) }}>{o.filename}</a></>
                  )}
                </li>
              ))}
            </ul>
          </Alert>
        )}
      </Card>

      <ApprovalsCard view={view} records={records} busy={busy}
        onDecide={(a, decision, reason, evidence) => void act(async () => (await serverManagerApi.decideApproval(serverId, {
          type: a.type, subject: a.subject, decision,
          reason: reason.trim() || undefined, evidence: evidence.trim() || undefined,
          expected_revision: view.server.revision,
        })).workflow)}
        onRevoke={(id) => void act(() => serverManagerApi.revokeApproval(serverId, id))} />

      <EvidenceCard view={view} busy={busy} onAdd={(name, reference) => void act(() => serverManagerApi.addEvidence(serverId, name, reference))} />

      <DeadlinesCard view={view} />

      {pending && (
        <ConfirmDialog
          title={pending.label}
          message={pending.confirm ?? ''}
          confirmLabel={pending.label}
          onCancel={() => setPending(null)}
          onConfirm={() => { const tr = pending; setPending(null); runTransition(tr) }}
        />
      )}
    </div>
  )
}
