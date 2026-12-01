// Renders an evaluation result: checks grouped by outcome, missing inputs,
// derived changes and confirmations, order items, price, approvals and
// assigned objects. Which sections appear is decided by the form
// (`result_sections`). Every number is printed exactly as the server sent it.
import React, { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Check, Confirmation, Evaluation, Outcome, Plain, Price } from '../lib/api'
import { formatAmount, formatPlain, toneOf, toneColor, type Tone } from '../lib/format'
import { Badge, Card, Ico, ToneBadge, mutedText } from './ui'

const OUTCOME_ORDER: Outcome[] = ['failed', 'unresolved', 'requires_approval', 'needs_input', 'not_applicable', 'passed']

const tableStyle: React.CSSProperties = { width: '100%', fontSize: '0.78rem' }

export function completenessTone(c: string | null | undefined): Tone {
  if (c === 'complete') return 'success'
  if (c === 'error') return 'error'
  if (c === 'unresolved' || c === 'partial') return 'warning'
  return 'neutral'
}

/** Small header line: completeness + orderable. */
export function EvaluationBadges({ evaluation }: { evaluation: Pick<Evaluation, 'completeness' | 'orderable' | 'blockers'> }) {
  const { t } = useTranslation('server_manager')
  return (
    <span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
      <ToneBadge tone={completenessTone(evaluation.completeness)}>
        {t(`completeness.${evaluation.completeness}`, { defaultValue: evaluation.completeness })}
      </ToneBadge>
      <ToneBadge tone={evaluation.orderable ? 'success' : 'neutral'}>
        {evaluation.orderable ? t('review.orderable', { defaultValue: 'Orderable' }) : t('review.notOrderable', { defaultValue: 'Not orderable' })}
      </ToneBadge>
      {evaluation.blockers.length > 0 && (
        <span style={mutedText}>{t('review.blockers', { defaultValue: '{{count}} open points', count: evaluation.blockers.length })}</span>
      )}
    </span>
  )
}

function CheckRow({ check }: { check: Check }) {
  const tone = toneOf(check)
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', padding: '0.3rem 0', borderBottom: '1px solid var(--lx-border-soft)' }}>
      <span className="material-icons" style={{ fontSize: 15, color: toneColor(tone), marginTop: 1 }}>
        {tone === 'success' ? 'check' : tone === 'error' ? 'close' : tone === 'accent' ? 'verified_user' : tone === 'warning' ? 'priority_high' : 'radio_button_unchecked'}
      </span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: '0.78rem', color: 'var(--lx-text)' }}>{check.message || check.code}</div>
        <div className="lx-mono" style={{ fontSize: '0.64rem', color: 'var(--lx-text-muted)' }}>
          {check.code}{check.paths.length ? ` · ${check.paths.join(', ')}` : ''}
        </div>
        {(check.suggestions ?? []).map((s, i) => (
          <div key={i} style={{ fontSize: '0.7rem', color: 'var(--lx-accent)' }}>→ {s.message || s.path}</div>
        ))}
      </div>
    </div>
  )
}

function ChecksSection({ checks }: { checks: Check[] }) {
  const { t } = useTranslation('server_manager')
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const groups = OUTCOME_ORDER.map((o) => [o, checks.filter((c) => c.outcome === o)] as const).filter(([, list]) => list.length)
  return (
    <Card title={t('review.checks', { defaultValue: 'Checks' })} icon="rule">
      {groups.length === 0 && <div style={mutedText}>{t('review.noChecks', { defaultValue: 'No checks were run.' })}</div>}
      {groups.map(([outcome, list]) => {
        // Problems are expanded by default; passed / not applicable stay folded.
        const expanded = open[outcome] ?? !(outcome === 'passed' || outcome === 'not_applicable')
        const tone = toneOf({ outcome, effect: list.some((c) => c.effect === 'block') ? 'block' : 'warn', severity: 'info' })
        return (
          <div key={outcome}>
            <button type="button" onClick={() => setOpen((s) => ({ ...s, [outcome]: !expanded }))}
              style={{ display: 'flex', alignItems: 'center', gap: 6, background: 'none', border: 0, padding: '0.2rem 0', cursor: 'pointer', color: 'var(--lx-text)', font: 'inherit' }}>
              <Ico name={expanded ? 'expand_more' : 'chevron_right'} size={16} />
              <ToneBadge tone={tone}>{t(`outcome.${outcome}`, { defaultValue: outcome })}</ToneBadge>
              <span style={mutedText}>{list.length}</span>
            </button>
            {expanded && <div style={{ paddingLeft: 22 }}>{list.map((c) => <CheckRow key={c.id} check={c} />)}</div>}
          </div>
        )
      })}
    </Card>
  )
}

export function NeedsInputSection({ evaluation, labelOf, onJump }: {
  evaluation: Evaluation; labelOf: (path: string) => string | null; onJump?: (path: string) => void
}) {
  const { t } = useTranslation('server_manager')
  if (!evaluation.needs_input.length) return null
  return (
    <Card title={t('review.needsInput', { defaultValue: 'Missing input' })} icon="edit_note">
      <ul style={{ margin: 0, paddingLeft: '1.1rem', display: 'flex', flexDirection: 'column', gap: 3 }}>
        {evaluation.needs_input.map((n) => {
          const label = labelOf(n.path)
          // No field behind the path (a confirmation, for example): say what is
          // asked for in the words of the check instead of showing the raw path.
          const asked = label ? null : evaluation.checks.find((c) => n.checks.includes(c.id) && c.message)?.message
          return (
            <li key={n.path} style={{ fontSize: '0.78rem', color: 'var(--lx-text)' }}>
              {onJump && label
                ? <a href="#" onClick={(e) => { e.preventDefault(); onJump(n.path) }} style={{ color: 'var(--lx-accent)' }}>{label}</a>
                : <span>{label ?? asked ?? n.path}</span>}
              {(label || !asked) && <span className="lx-mono" style={{ ...mutedText, marginLeft: 6, fontSize: '0.64rem' }}>{n.path}</span>}
            </li>
          )
        })}
      </ul>
    </Card>
  )
}

function DerivedSection({ evaluation, confirmations, confirmed, onToggleConfirm, optionLabel }: {
  evaluation: Evaluation
  confirmations: Confirmation[]
  confirmed?: string[]
  onToggleConfirm?: (id: string) => void
  optionLabel: (id: string) => string
}) {
  const { t } = useTranslation('server_manager')
  const changes = evaluation.derived.changes
  if (!changes.length && !confirmations.length) return null
  const line = (c: Evaluation['derived']['changes'][number]) => {
    switch (c.kind) {
      case 'value':
        return <><span className="lx-mono">{c.name}</span> = {formatPlain(c.value, t)}</>
      case 'option_added':
        return t('review.optionAdded', { defaultValue: 'Added: {{option}}', option: optionLabel(c.option ?? '') })
      case 'option_removed':
        return t('review.optionRemoved', { defaultValue: 'Removed: {{option}}', option: optionLabel(c.option ?? '') })
      case 'option_replaced':
        return t('review.optionReplaced', { defaultValue: '{{option}} is replaced by {{by}}', option: optionLabel(c.option ?? ''), by: optionLabel(c.by ?? '') })
      default:
        return c.message ?? `${c.kind} ${c.path ?? ''}`
    }
  }
  return (
    <Card title={t('review.derived', { defaultValue: 'Derived by the catalog' })} icon="auto_fix_high">
      {changes.length > 0 && (
        <ul style={{ margin: 0, paddingLeft: '1.1rem', display: 'flex', flexDirection: 'column', gap: 3, fontSize: '0.78rem', color: 'var(--lx-text)' }}>
          {changes.map((c, i) => (
            <li key={i}>
              {line(c)}
              {(c.relevance ?? []).map((r) => (
                <span key={r} style={{ marginLeft: 6 }}><Badge color="var(--lx-accent-2)">{t(`relevance.${r}`, { defaultValue: r })}</Badge></span>
              ))}
            </li>
          ))}
        </ul>
      )}
      {confirmations.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--lx-text-muted)' }}>{t('review.confirmations', { defaultValue: 'Confirmations' })}</div>
          {confirmations.map((c) => {
            const checked = confirmed ? confirmed.includes(c.id) : !!c.confirmed
            return (
              <label key={c.id} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: '0.8rem', color: 'var(--lx-text)', cursor: onToggleConfirm ? 'pointer' : 'default' }}>
                <input type="checkbox" checked={checked} disabled={!onToggleConfirm} onChange={() => onToggleConfirm?.(c.id)} style={{ marginTop: 2 }} />
                <span>{c.message}{c.required && <span style={{ color: 'var(--lx-accent)' }}> *</span>}</span>
              </label>
            )
          })}
        </div>
      )}
    </Card>
  )
}

function ItemsSection({ evaluation }: { evaluation: Evaluation }) {
  const { t } = useTranslation('server_manager')
  return (
    <Card title={t('review.items', { defaultValue: 'Order items' })} icon="list_alt">
      {evaluation.items.length === 0
        ? <div style={mutedText}>{t('review.noItems', { defaultValue: 'No order items.' })}</div>
        : (
          <table className="lx-table" style={tableStyle}>
            <thead><tr>
              <th>{t('review.colItem', { defaultValue: 'Item' })}</th>
              <th>{t('review.colSku', { defaultValue: 'Article' })}</th>
              <th style={{ textAlign: 'right' }}>{t('review.colQuantity', { defaultValue: 'Quantity' })}</th>
              <th>{t('review.colScope', { defaultValue: 'Scope' })}</th>
              <th>{t('review.colStatus', { defaultValue: 'Status' })}</th>
            </tr></thead>
            <tbody>
              {evaluation.items.map((i) => (
                <tr key={i.key}>
                  <td>{i.label}</td>
                  <td className="lx-mono">{i.sku ?? '—'}</td>
                  <td style={{ textAlign: 'right' }}>{formatPlain(i.quantity, t)} {i.unit ?? ''}</td>
                  <td>{t(`scope.${i.scope}`, { defaultValue: i.scope })}</td>
                  <td>{t(`itemStatus.${i.status}`, { defaultValue: i.status })}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
    </Card>
  )
}

function chargeLabel(t: (k: string, o?: Record<string, unknown>) => string, charge: string, period: string | null) {
  const c = t(`price.charge.${charge}`, { defaultValue: charge.replace(/_/g, ' ') })
  return period ? `${c} / ${t(`price.period.${period}`, { defaultValue: period })}` : c
}

export function PriceSection({ price }: { price: Price | null }) {
  const { t } = useTranslation('server_manager')
  if (!price) {
    return <Card title={t('review.price', { defaultValue: 'Price' })} icon="payments"><div style={mutedText}>{t('review.noPrice', { defaultValue: 'No price available.' })}</div></Card>
  }
  const cur = price.currency
  return (
    <Card
      title={t('review.price', { defaultValue: 'Price' })}
      icon="payments"
      actions={<ToneBadge tone={completenessTone(price.completeness)}>{t(`priceCompleteness.${price.completeness}`, { defaultValue: price.completeness })}</ToneBadge>}
    >
      {price.lines.length > 0 && (
        <table className="lx-table" style={tableStyle}>
          <thead><tr>
            <th>{t('review.colPosition', { defaultValue: 'Position' })}</th>
            <th>{t('review.colCharge', { defaultValue: 'Charge' })}</th>
            <th style={{ textAlign: 'right' }}>{t('review.colQuantity', { defaultValue: 'Quantity' })}</th>
            <th style={{ textAlign: 'right' }}>{t('review.colUnitPrice', { defaultValue: 'Unit price' })}</th>
            <th style={{ textAlign: 'right' }}>{t('review.colAmount', { defaultValue: 'Amount' })}</th>
          </tr></thead>
          <tbody>
            {price.lines.map((l) => (
              <tr key={l.id} title={[...(l.assumptions ?? []), l.reason].filter(Boolean).join('\n') || undefined}>
                <td>
                  {l.label}
                  {l.status !== 'calculated' && <span style={{ ...mutedText, marginLeft: 6 }}>({t(`lineStatus.${l.status}`, { defaultValue: l.status })})</span>}
                </td>
                <td>{chargeLabel(t, l.charge, l.period)}</td>
                <td style={{ textAlign: 'right' }}>
                  {l.billable_quantity !== undefined ? formatPlain(l.billable_quantity, t) : l.quantity !== undefined ? formatPlain(l.quantity, t) : '—'} {l.unit ?? ''}
                </td>
                <td style={{ textAlign: 'right' }}>{l.unit_price !== undefined ? formatAmount(l.unit_price, cur) : '—'}</td>
                <td style={{ textAlign: 'right' }}>{formatAmount(l.amount, cur)}</td>
              </tr>
            ))}
            {price.adjustments.map((a) => (
              <tr key={a.id} title={a.reason}>
                <td>
                  <Ico name={a.kind === 'discount' ? 'remove' : 'add'} size={13} /> {a.label}
                  {a.status !== 'calculated' && <span style={{ ...mutedText, marginLeft: 6 }}>({t(`lineStatus.${a.status}`, { defaultValue: a.status })})</span>}
                </td>
                <td>{chargeLabel(t, a.charge, a.period)}</td>
                <td />
                <td style={{ textAlign: 'right' }}>{a.base_amount !== undefined ? formatAmount(a.base_amount, cur) : ''}</td>
                <td style={{ textAlign: 'right' }}>{formatAmount(a.amount, cur)}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            {price.totals.map((tot) => (
              <tr key={`${tot.charge}:${tot.period}`} style={{ fontWeight: 700 }}>
                <td colSpan={4}>
                  {t('review.total', { defaultValue: 'Total' })} · {chargeLabel(t, tot.charge, tot.period)}
                  {tot.status !== 'calculated' && <span style={{ ...mutedText, fontWeight: 400, marginLeft: 6 }}>({t(`lineStatus.${tot.status}`, { defaultValue: tot.status })})</span>}
                </td>
                <td style={{ textAlign: 'right' }}>{formatAmount(tot.amount, cur)}</td>
              </tr>
            ))}
          </tfoot>
        </table>
      )}
      {price.unknown.length > 0 && (
        <div>
          <div style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--lx-state-paused)' }}>{t('review.unknownPositions', { defaultValue: 'Not calculable' })}</div>
          <ul style={{ margin: 0, paddingLeft: '1.1rem', fontSize: '0.74rem', color: 'var(--lx-text)' }}>
            {price.unknown.map((u, i) => <li key={i}>{u.id ? <span className="lx-mono">{u.id}: </span> : null}{u.message}</li>)}
          </ul>
        </div>
      )}
      {price.assumptions.length > 0 && (
        <div>
          <div style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--lx-text-muted)' }}>{t('review.assumptions', { defaultValue: 'Assumptions' })}</div>
          <ul style={{ margin: 0, paddingLeft: '1.1rem', fontSize: '0.74rem', color: 'var(--lx-text)' }}>
            {price.assumptions.map((a, i) => <li key={i}>{a}</li>)}
          </ul>
        </div>
      )}
    </Card>
  )
}

function ApprovalsSection({ evaluation }: { evaluation: Evaluation }) {
  const { t } = useTranslation('server_manager')
  return (
    <Card title={t('review.approvals', { defaultValue: 'Approvals' })} icon="verified_user">
      {evaluation.approvals.length === 0
        ? <div style={mutedText}>{t('review.noApprovals', { defaultValue: 'No approvals needed.' })}</div>
        : evaluation.approvals.map((a) => (
          <div key={`${a.type}:${a.subject}`} style={{ display: 'flex', flexDirection: 'column', gap: 2, paddingBottom: 6, borderBottom: '1px solid var(--lx-border-soft)' }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <span style={{ fontWeight: 600, fontSize: '0.8rem', color: 'var(--lx-text)' }}>{a.label}</span>
              <ApprovalStatusBadge status={a.status} />
            </div>
            <div style={{ fontSize: '0.74rem', color: 'var(--lx-text)' }}>{a.message}</div>
            {a.roles.length > 0 && <div style={mutedText}>{t('review.decidedBy', { defaultValue: 'Decided by: {{roles}}', roles: a.roles.join(', ') })}</div>}
          </div>
        ))}
    </Card>
  )
}

export function ApprovalStatusBadge({ status }: { status: string }) {
  const { t } = useTranslation('server_manager')
  const tone: Tone = status === 'granted' ? 'success' : status === 'rejected' || status === 'expired' ? 'error' : status === 'recheck' ? 'warning' : 'accent'
  return <ToneBadge tone={tone}>{t(`approvalStatus.${status}`, { defaultValue: status })}</ToneBadge>
}

function ObjectsSection({ evaluation }: { evaluation: Evaluation }) {
  const { t } = useTranslation('server_manager')
  const roles = Object.entries(evaluation.objects ?? {})
  if (!roles.length) return null
  return (
    <Card title={t('review.objects', { defaultValue: 'Assigned objects' })} icon="category">
      {roles.map(([role, objects]) => (
        <div key={role}>
          <div style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--lx-text-muted)', marginBottom: 4 }}>{role}</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: 8 }}>
            {objects.map((o, i) => (
              <div key={String(o.id ?? i)} style={{ padding: '0.5rem 0.7rem', borderRadius: 'var(--lx-radius-md)', border: '1px solid var(--lx-border-soft)' }}>
                <div style={{ fontWeight: 600, fontSize: '0.8rem', color: 'var(--lx-text)' }}>{formatPlain((o.label ?? o.id) as Plain, t)}</div>
                {Object.entries(o).filter(([k]) => !['id', 'label', 'type'].includes(k)).map(([k, v]) => (
                  <div key={k} style={{ fontSize: '0.68rem', color: 'var(--lx-text-muted)' }}>
                    <span className="lx-mono">{k}</span>: {formatPlain(v, t)}
                  </div>
                ))}
              </div>
            ))}
          </div>
        </div>
      ))}
    </Card>
  )
}

function OperationEffect({ evaluation, exportLabel, stateLabel }: {
  evaluation: Evaluation; exportLabel: (id: string) => string; stateLabel: (id: string) => string
}) {
  const { t } = useTranslation('server_manager')
  const outputs = evaluation.outputs ?? []
  if (!evaluation.target_state && !outputs.length) return null
  return (
    <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', fontSize: '0.76rem', color: 'var(--lx-text-muted)' }}>
      {evaluation.target_state && (
        <span>{t('review.targetState', { defaultValue: 'Leads to: {{state}}', state: stateLabel(evaluation.target_state) })}</span>
      )}
      {outputs.length > 0 && (
        <span>{t('review.outputs', { defaultValue: 'Produces: {{outputs}}', outputs: outputs.map(exportLabel).join(', ') })}</span>
      )}
    </div>
  )
}

export function ReviewPanel({ evaluation, sections, confirmations = [], confirmed, onToggleConfirm, labelOf, optionLabel, onJump,
  exportLabel = (id) => id, stateLabel = (id) => id }: {
  evaluation: Evaluation
  sections: string[]
  confirmations?: Confirmation[]
  confirmed?: string[]
  onToggleConfirm?: (id: string) => void
  labelOf: (path: string) => string | null
  optionLabel: (id: string) => string
  onJump?: (path: string) => void
  exportLabel?: (id: string) => string
  stateLabel?: (id: string) => string
}) {
  const { t } = useTranslation('server_manager')
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
      <OperationEffect evaluation={evaluation} exportLabel={exportLabel} stateLabel={stateLabel} />
      {evaluation.errors.length > 0 && (
        <Card title={t('review.errors', { defaultValue: 'Technical errors' })} icon="bug_report">
          {evaluation.errors.map((e, i) => (
            <div key={i} style={{ fontSize: '0.78rem', color: 'var(--lx-state-down)' }}>
              <span className="lx-mono">{e.code}</span> {e.message}
            </div>
          ))}
        </Card>
      )}
      <NeedsInputSection evaluation={evaluation} labelOf={labelOf} onJump={onJump} />
      {sections.map((s) => {
        switch (s) {
          case 'checks': return <ChecksSection key={s} checks={evaluation.checks} />
          case 'derived': return <DerivedSection key={s} evaluation={evaluation} confirmations={confirmations} confirmed={confirmed} onToggleConfirm={onToggleConfirm} optionLabel={optionLabel} />
          case 'items': return <ItemsSection key={s} evaluation={evaluation} />
          case 'price': return <PriceSection key={s} price={evaluation.price} />
          case 'approvals': return <ApprovalsSection key={s} evaluation={evaluation} />
          case 'objects': return <ObjectsSection key={s} evaluation={evaluation} />
          default: return null
        }
      })}
      {/* Confirmations must stay reachable even if a form omits the derived section. */}
      {!sections.includes('derived') && confirmations.length > 0 && (
        <DerivedSection evaluation={{ ...evaluation, derived: { ...evaluation.derived, changes: [] } }} confirmations={confirmations}
          confirmed={confirmed} onToggleConfirm={onToggleConfirm} optionLabel={optionLabel} />
      )}
    </div>
  )
}
