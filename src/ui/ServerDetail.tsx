// Detail page of one stored server: configuration (rendered from the form the
// server resolves for it), evaluation against the active catalog, workflow,
// history and exports.
import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { serverManagerApi } from './lib/api'
import type { CatalogOverview, FormField, FormResponse, HistoryEntry, Plain, ServerRecord, StoredEvaluation } from './lib/api'
import { indexFields, fieldForPath, optionLabeller } from './lib/form'
import { formatPlain, paletteColor, shortHash } from './lib/format'
import { sameValue } from './components/fields/choices'
import { EvaluationBadges, ReviewPanel } from './components/ReviewPanel'
import { ErrorView } from './components/ErrorView'
import { MaintenanceBadge, SyncIndicator } from './components/Maintenance'
import { Alert, Badge, Button, Card, IconButton, KeyValues, Spinner, h1Style, mutedText, pageStyle } from './components/ui'
import WorkflowPanel, { ExportButtons, HistoryTimeline } from './WorkflowPanel'

type Tab = 'overview' | 'workflow' | 'history'

/** Display text of a field value; choice ids are shown with the server's labels. */
function describeValue(field: FormField, value: Plain, t: (k: string, o?: Record<string, unknown>) => string): string {
  const choices = field.choices ?? []
  const label = (v: Plain) => choices.find((c) => sameValue(c.id, v))?.label ?? formatPlain(v, t)
  if (Array.isArray(value)) {
    if (field.item?.fields) {
      return value.map((row, i) => {
        const obj = (row && typeof row === 'object' ? row : {}) as Record<string, Plain>
        const parts = (field.item?.fields ?? []).map((f) => `${f.label}: ${describeValue(f, obj[f.id], t)}`)
        return `${i + 1}) ${parts.join(', ')}`
      }).join('\n') || '—'
    }
    return value.length ? value.map(label).join(', ') : '—'
  }
  return choices.length ? label(value) : formatPlain(value, t)
}

function ConfigurationCard({ form }: { form: FormResponse }) {
  const { t } = useTranslation('server_manager')
  const values = form.evaluation.values
  return (
    <Card title={t('detail.configuration', { defaultValue: 'Configuration' })} icon="tune">
      {form.steps.filter((s) => s.visible).map((step) => (
        <div key={step.id} style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ fontSize: '0.72rem', fontWeight: 700, color: 'var(--lx-text-muted)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>{step.label}</div>
          <KeyValues rows={step.groups.filter((g) => g.visible).flatMap((g) => g.fields.filter((f) => f.visible)).map((f) => [
            f.label,
            <span style={{ whiteSpace: 'pre-line' }}>{describeValue(f, values[f.id] ?? f.value, t)}</span>,
          ] as [React.ReactNode, React.ReactNode])} />
        </div>
      ))}
    </Card>
  )
}

export default function ServerDetail({ id, catalog, onBack, onEdit }: {
  id: number; catalog: CatalogOverview; onBack: () => void; onEdit: (server: ServerRecord) => void
}) {
  const { t, i18n } = useTranslation('server_manager')
  const locale = i18n?.language || undefined
  const [tab, setTab] = useState<Tab>('overview')
  const [server, setServer] = useState<ServerRecord | null>(null)
  const [stored, setStored] = useState<StoredEvaluation | null>(null)
  const [form, setForm] = useState<FormResponse | null>(null)
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [error, setError] = useState<unknown>(null)
  const [evalError, setEvalError] = useState<unknown>(null)

  const load = useCallback(async () => {
    setError(null); setEvalError(null)
    try {
      const { server: s } = await serverManagerApi.getServer(id)
      setServer(s)
      const [ev, fm, hist] = await Promise.allSettled([
        serverManagerApi.storedEvaluation(id, 'stored'),
        serverManagerApi.form({ server_id: id }, locale),
        serverManagerApi.history(id),
      ])
      if (ev.status === 'fulfilled') setStored(ev.value); else setEvalError(ev.reason)
      if (fm.status === 'fulfilled') setForm(fm.value)
      if (hist.status === 'fulfilled') setHistory(hist.value.history)
    } catch (err) { setError(err) }
  }, [id, locale])

  useEffect(() => { void load() }, [load])

  const refs = useMemo(() => indexFields(form), [form])
  const labelOf = useCallback((path: string) => fieldForPath(refs, path)?.field.label ?? null, [refs])
  const optionLabel = useMemo(() => optionLabeller(refs), [refs])

  if (error) {
    return <div style={pageStyle(960)}><ErrorView error={error} action={<Button label={t('common.back', { defaultValue: 'Back' })} onClick={onBack} />} /></div>
  }
  if (!server) return <Spinner />

  const product = catalog.products.find((p) => p.id === server.product_id)
  const status = catalog.statuses.find((s) => s.id === server.status)
  const evaluation = stored?.evaluation
  const comparison = stored?.comparison

  const tabs: [Tab, string, string][] = [
    ['overview', t('detail.tabOverview', { defaultValue: 'Overview' }), 'dashboard'],
    ['workflow', t('detail.tabWorkflow', { defaultValue: 'Workflow' }), 'account_tree'],
    ['history', t('detail.tabHistory', { defaultValue: 'History & exports' }), 'history'],
  ]

  return (
    <div style={pageStyle(960)}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', marginBottom: '0.4rem', flexWrap: 'wrap' }}>
        <IconButton icon="arrow_back" title={t('common.back', { defaultValue: 'Back' })} onClick={onBack} />
        <h1 style={h1Style}>{server.name}</h1>
        <Badge color={paletteColor(status?.color)} dot>{status?.label ?? server.status}</Badge>
        <MaintenanceBadge server={server} />
        <SyncIndicator server={server} />
        {server.read_only && (
          <Badge color="var(--lx-text-muted)" icon="lock" title={t('list.readOnly', { defaultValue: 'Managed by {{source}} — read-only', source: server.source })}>
            {t('list.readOnlyShort', { defaultValue: 'read-only' })}
          </Badge>
        )}
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
          <Button label={t('common.refresh', { defaultValue: 'Refresh' })} icon="refresh" onClick={() => void load()} />
          <Button label={t('detail.edit', { defaultValue: 'Edit configuration' })} icon="edit" variant="primary"
            disabled={server.read_only || !server.product_id} onClick={() => onEdit(server)} />
        </span>
      </div>
      <div style={{ ...mutedText, margin: '0 0 1rem 2.9rem' }}>
        {product?.label ?? server.product_id ?? t('detail.noProduct', { defaultValue: 'no product' })}
        {server.hostname && <> · <span className="lx-mono">{server.hostname}</span></>}
        {' · '}{t('detail.revision', { defaultValue: 'Revision {{revision}}', revision: server.revision })}
        {server.catalog_version && <> · {t('detail.savedWith', { defaultValue: 'saved with catalog {{version}} ({{hash}})', version: server.catalog_version, hash: shortHash(server.catalog_hash) })}</>}
      </div>

      <div style={{ display: 'flex', gap: 4, borderBottom: '1px solid var(--lx-border-soft)', marginBottom: '1rem' }}>
        {tabs.map(([key, label, icon]) => (
          <button key={key} type="button" onClick={() => setTab(key)} style={{
            display: 'inline-flex', alignItems: 'center', gap: 6, padding: '0.5rem 0.8rem', background: 'none', border: 0,
            borderBottom: `2px solid ${tab === key ? 'var(--lx-accent)' : 'transparent'}`, marginBottom: -1,
            color: tab === key ? 'var(--lx-accent)' : 'var(--lx-text-muted)', fontWeight: 600, fontSize: '0.8rem', cursor: 'pointer', font: 'inherit',
          }}>
            <span className="material-icons" style={{ fontSize: 16 }}>{icon}</span>{label}
          </button>
        ))}
      </div>

      {tab === 'overview' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          {evalError ? <ErrorView error={evalError} /> : null}
          {evaluation && (
            <Card title={t('detail.evaluation', { defaultValue: 'Evaluation against the active catalog' })} icon="fact_check"
              actions={<EvaluationBadges evaluation={evaluation} />}>
              {comparison && !comparison.available && <Alert tone="neutral">{comparison.reason}</Alert>}
              {comparison?.available && (
                <Alert tone={comparison.differences?.length ? 'warning' : 'success'} icon="compare_arrows">
                  {comparison.differences?.length
                    ? t('detail.catalogChanged', { defaultValue: 'The catalog changed since this configuration was saved ({{from}} → {{to}}):', from: comparison.from?.version, to: comparison.to?.version })
                    : t('detail.catalogUnchangedEffect', { defaultValue: 'The catalog changed, but the result of this configuration did not.' })}
                  {!!comparison.differences?.length && (
                    <ul style={{ margin: '2px 0 0', paddingLeft: '1.1rem' }}>
                      {comparison.differences.slice(0, 30).map((d, i) => (
                        <li key={i}><span className="lx-mono">{d.path}</span>: {formatPlain(d.before, t)} → {formatPlain(d.after, t)}</li>
                      ))}
                    </ul>
                  )}
                </Alert>
              )}
            </Card>
          )}
          {form && form.form !== null && <ConfigurationCard form={form} />}
          {evaluation && (
            <ReviewPanel evaluation={evaluation} sections={form?.result_sections ?? ['checks']}
              confirmations={evaluation.derived.confirmations} labelOf={labelOf} optionLabel={optionLabel} />
          )}
        </div>
      )}

      {tab === 'workflow' && <WorkflowPanel serverId={id} onChanged={() => void load()} />}

      {tab === 'history' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          <ExportButtons catalog={catalog} run={(exportId) => serverManagerApi.exportServer(id, exportId)} />
          <HistoryTimeline entries={history} />
        </div>
      )}
    </div>
  )
}
