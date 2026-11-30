// Generic configurator: the steps, groups, fields, choices and the review are
// all taken from `POST /configurator/form`. After every change the full raw
// input is sent again (debounced) and the newest answer replaces the form —
// nothing about a product is known or computed here.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ApiError, isAbort, serverManagerApi } from './lib/api'
import type { CatalogOverview, ConfiguratorInput, FormGroup, FormResponse, Plain, SaveInput, ServerRecord } from './lib/api'
import { fieldForPath, indexFields, optionLabeller, seedValues } from './lib/form'
import { toneOf } from './lib/format'
import { FieldRenderer } from './components/fields/FieldRenderer'
import { EvaluationBadges, ReviewPanel } from './components/ReviewPanel'
import { ErrorView } from './components/ErrorView'
import { Alert, Button, IconButton, Spinner, Tile, cardStyle, h1Style, pageStyle, tileRow } from './components/ui'

const DEBOUNCE_MS = 300

function useNarrow(limit = 640): boolean {
  const [narrow, setNarrow] = useState(() => typeof window !== 'undefined' && window.innerWidth < limit)
  useEffect(() => {
    const onResize = () => setNarrow(window.innerWidth < limit)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [limit])
  return narrow
}

function GroupCard({ group, values, evaluated, setValue, disabled, checks, narrow }: {
  group: FormGroup
  values: Record<string, Plain>
  evaluated: Record<string, Plain>
  setValue: (id: string, v: Plain | undefined) => void
  disabled: boolean
  checks: FormResponse['evaluation']['checks']
  narrow: boolean
}) {
  const columns = narrow ? 1 : Math.max(1, group.columns || 1)
  const fields = group.fields.filter((f) => f.visible)
  if (!fields.length) return null
  return (
    <div className="lx-card" style={cardStyle}>
      {group.label && (
        <div className="lx-section-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          {group.icon && <span className="material-icons" style={{ fontSize: 16 }}>{group.icon}</span>}
          {group.label}
        </div>
      )}
      {group.help && <div style={{ fontSize: '0.72rem', color: 'var(--lx-text-muted)' }}>{group.help}</div>}
      <div style={{ display: 'grid', gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`, gap: '0.9rem 1rem', alignItems: 'start' }}>
        {fields.map((f) => (
          <div key={f.id} style={{ gridColumn: `span ${Math.min(columns, Math.max(1, f.span ?? 1))}`, minWidth: 0 }}>
            <FieldRenderer
              field={f}
              // Read-only fields show the evaluated value; inputs show what was typed,
              // falling back to the server's value (defaults) when nothing was entered.
              value={f.widget === 'readonly' ? (evaluated[f.id] ?? f.value) : (f.id in values ? values[f.id] : f.value)}
              onChange={(v) => setValue(f.id, v)}
              disabled={disabled}
              checks={checks}
            />
          </div>
        ))}
      </div>
    </div>
  )
}

export default function Configurator({ catalog, productId, serverId, onSaved, onCancel }: {
  catalog: CatalogOverview
  productId?: string
  serverId?: number
  onSaved: (server: ServerRecord) => void
  onCancel: () => void
}) {
  const { t, i18n } = useTranslation('server_manager')
  const locale = i18n?.language || undefined
  const narrow = useNarrow()
  const isEdit = serverId !== undefined

  const [form, setForm] = useState<FormResponse | null>(null)
  const [values, setValues] = useState<Record<string, Plain>>({})
  const [confirmations, setConfirmations] = useState<string[]>([])
  const [operation, setOperation] = useState<string | undefined>(undefined)
  const [ready, setReady] = useState(false)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [refreshError, setRefreshError] = useState<unknown>(null)
  const [updating, setUpdating] = useState(false)
  const [step, setStep] = useState(0)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<unknown>(null)
  // The stored revision this edit is based on. Pinned at load time: later form
  // answers report the *current* revision and must not hide a concurrent edit.
  const baseRevision = useRef<number | undefined>(undefined)

  const seq = useRef(0)
  const inflight = useRef<AbortController | null>(null)
  const lastSent = useRef<string>('')

  const buildInput = useCallback((): ConfiguratorInput => {
    const input: ConfiguratorInput = { values, confirmations }
    if (isEdit) input.server_id = serverId
    else if (productId) input.product = productId
    if (operation) input.operation = operation
    return input
  }, [values, confirmations, operation, isEdit, serverId, productId])

  const request = useCallback(async (input: ConfiguratorInput) => {
    inflight.current?.abort()
    const controller = new AbortController()
    inflight.current = controller
    const mine = ++seq.current
    lastSent.current = JSON.stringify(input)
    setUpdating(true)
    try {
      const next = await serverManagerApi.form(input, locale, controller.signal)
      if (mine !== seq.current) return null
      setForm(next)
      setRefreshError(null)
      return next
    } catch (err) {
      if (!isAbort(err) && mine === seq.current) setRefreshError(err)
      return null
    } finally {
      if (mine === seq.current) setUpdating(false)
    }
  }, [locale])

  // Initial load (and "reload" after a conflict): the stored state wins.
  const load = useCallback(async () => {
    setReady(false); setLoadError(null); setSaveError(null)
    const input: ConfiguratorInput = isEdit ? { server_id: serverId } : { product: productId, values: {} }
    try {
      const first = await serverManagerApi.form(input, locale)
      const seeded = isEdit ? seedValues(first) : {}
      const confirmed = (first.confirmations ?? []).filter((c) => c.confirmed).map((c) => c.id)
      baseRevision.current = first.server?.revision
      setForm(first)
      setValues(seeded)
      setConfirmations(confirmed)
      setOperation(first.operation ?? undefined)
      const equivalent: ConfiguratorInput = { values: seeded, confirmations: confirmed }
      if (isEdit) equivalent.server_id = serverId
      else if (productId) equivalent.product = productId
      if (first.operation) equivalent.operation = first.operation
      lastSent.current = JSON.stringify(equivalent)
      setReady(true)
    } catch (err) {
      setLoadError(err)
    }
  }, [isEdit, serverId, productId, locale])

  useEffect(() => { void load() }, [load])
  useEffect(() => () => inflight.current?.abort(), [])

  // Debounced re-evaluation with the complete current input.
  useEffect(() => {
    if (!ready) return
    const input = buildInput()
    if (JSON.stringify(input) === lastSent.current) return
    const timer = setTimeout(() => { void request(input) }, DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [ready, buildInput, request])

  const setValue = useCallback((id: string, v: Plain | undefined) => {
    setValues((prev) => {
      const next = { ...prev }
      if (v === undefined) delete next[id]
      else next[id] = v
      return next
    })
  }, [])

  const toggleConfirm = useCallback((id: string) => {
    setConfirmations((prev) => (prev.includes(id) ? prev.filter((c) => c !== id) : [...prev, id]))
  }, [])

  const refs = useMemo(() => indexFields(form), [form])
  const visibleSteps = useMemo(() => (form?.steps ?? []).filter((s) => s.visible), [form])
  const reviewIndex = visibleSteps.length
  const current = Math.min(step, reviewIndex)
  const evaluation = form?.evaluation ?? null
  const readOnlyRecord = !!form?.server?.read_only
  const disabled = readOnlyRecord || saving

  const labelOf = useCallback((path: string) => fieldForPath(refs, path)?.field.label ?? null, [refs])
  const jump = useCallback((path: string) => {
    const ref = fieldForPath(refs, path)
    if (ref) setStep(ref.stepIndex)
  }, [refs])
  const optionLabel = useMemo(() => optionLabeller(refs), [refs])

  // A step carries a marker when one of its fields reports a blocking error.
  const stepHasError = useCallback((i: number) => refs.some((r) => r.stepIndex === i && r.field.visible
    && r.field.messages.some((m) => toneOf(m) === 'error')), [refs])

  async function save() {
    setSaving(true); setSaveError(null)
    const input: SaveInput = { ...buildInput() }
    delete input.server_id
    try {
      let res
      if (isEdit) {
        input.expected_revision = baseRevision.current
        res = await serverManagerApi.updateConfiguration(serverId as number, input)
      } else {
        res = await serverManagerApi.createConfiguration(input)
      }
      baseRevision.current = res.server.revision
      onSaved(res.server)
    } catch (err) {
      setSaveError(err)
    } finally {
      setSaving(false)
    }
  }

  const productLabel = catalog.products.find((p) => p.id === (form?.product ?? productId))?.label ?? form?.product ?? productId ?? ''
  const title = isEdit
    ? t('configurator.editTitle', { defaultValue: 'Edit: {{name}}', name: form?.server?.name ?? '' })
    : t('configurator.createTitle', { defaultValue: 'New: {{product}}', product: productLabel })

  if (loadError) {
    return (
      <div style={pageStyle(920)}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', marginBottom: '1rem' }}>
          <IconButton icon="arrow_back" title={t('common.back', { defaultValue: 'Back' })} onClick={onCancel} />
          <h1 style={h1Style}>{title}</h1>
        </div>
        <ErrorView error={loadError} action={<Button label={t('common.retry', { defaultValue: 'Retry' })} icon="refresh" onClick={() => void load()} />} />
      </div>
    )
  }
  if (!form || !evaluation) return <Spinner />

  const stale = saveError instanceof ApiError && saveError.code === 'STALE_REVISION'
  const operations = form.operations ?? []
  const stepLabels = [...visibleSteps.map((s) => s.label), t('configurator.review', { defaultValue: 'Review' })]

  return (
    <div style={pageStyle(960)}>
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', marginBottom: '0.5rem', flexWrap: 'wrap' }}>
        <IconButton icon="arrow_back" title={t('common.back', { defaultValue: 'Back' })} onClick={onCancel} />
        <h1 style={h1Style}>{title}</h1>
        <span style={{ marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          {updating && <span className="lx-spinner" style={{ width: 14, height: 14 }} title={t('configurator.updating', { defaultValue: 'Evaluating…' })} />}
          <EvaluationBadges evaluation={evaluation} />
        </span>
      </div>
      <div style={{ fontSize: '0.72rem', color: 'var(--lx-text-muted)', margin: '0 0 1rem 2.9rem' }}>
        {productLabel}
        {evaluation.variant && <> · {t('configurator.variant', { defaultValue: 'Variant: {{variant}}', variant: evaluation.variant })}</>}
        {' · '}{t('configurator.catalog', { defaultValue: 'Catalog {{version}}', version: evaluation.catalog.version })}
      </div>

      {/* Operation */}
      {operations.length > 1 && (
        <div style={{ ...tileRow, marginBottom: '1rem', alignItems: 'center' }}>
          <span style={{ fontSize: '0.75rem', color: 'var(--lx-text-muted)', marginRight: 4 }}>{t('configurator.operation', { defaultValue: 'Operation' })}</span>
          {operations.map((op) => (
            <Tile key={op.id} readOnly={disabled}
              state={op.id === form.operation ? 'selected' : op.available ? 'normal' : 'disabled'}
              title={op.available ? undefined : t('configurator.operationUnavailable', { defaultValue: 'Not possible in the current state' })}
              onClick={() => setOperation(op.id)} style={{ flexDirection: 'row', alignItems: 'center', padding: '0.35rem 0.7rem' }}>
              {op.label}
            </Tile>
          ))}
        </div>
      )}

      {/* Stepper (shared .lx-stepper classes) */}
      <div className="lx-stepper" style={{ marginBottom: '1.25rem' }}>
        {stepLabels.map((label, i) => {
          const active = i === current
          const done = i < current
          const error = i < reviewIndex && stepHasError(i)
          const color = active ? 'var(--lx-accent)' : error ? 'var(--lx-state-down)' : done ? 'var(--lx-state-success)' : 'var(--lx-text-muted)'
          const cls = `lx-stepper__step${active ? ' lx-stepper__step--active' : done ? ' lx-stepper__step--done' : ''}`
          const icon = i < reviewIndex ? visibleSteps[i].icon : 'fact_check'
          return (
            <React.Fragment key={`${label}-${i}`}>
              <div onClick={() => setStep(i)} role="button" tabIndex={0}
                onKeyDown={(e) => { if (e.key === 'Enter') setStep(i) }}
                style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: '0.8rem', fontWeight: 600, color }}>
                <span className={cls}>
                  {error ? <span className="material-icons" style={{ fontSize: 15 }}>priority_high</span>
                    : done ? <span className="material-icons" style={{ fontSize: 16 }}>check</span>
                      : icon ? <span className="material-icons" style={{ fontSize: 15 }}>{icon}</span> : i + 1}
                </span>
                {!narrow && <span>{label}</span>}
              </div>
              {i < stepLabels.length - 1 && <div className="lx-stepper__bar" />}
            </React.Fragment>
          )
        })}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem', marginBottom: '1rem' }}>
        {readOnlyRecord && <Alert tone="neutral" icon="lock">{t('configurator.readOnly', { defaultValue: 'This record is managed by a source system and cannot be edited here.' })}</Alert>}
        {refreshError ? <ErrorView error={refreshError} /> : null}
        {form.form === null && <Alert tone="error">{t('configurator.noForm', { defaultValue: 'The catalog offers no form for this product.' })}</Alert>}
      </div>

      {/* Step body */}
      {current < reviewIndex ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          {visibleSteps[current].help && <div style={{ fontSize: '0.78rem', color: 'var(--lx-text-muted)' }}>{visibleSteps[current].help}</div>}
          {visibleSteps[current].groups.filter((g) => g.visible).map((g) => (
            <GroupCard key={g.id} group={g} values={values} evaluated={evaluation.values} setValue={setValue} disabled={disabled} checks={evaluation.checks} narrow={narrow} />
          ))}
        </div>
      ) : (
        <ReviewPanel
          evaluation={evaluation}
          sections={form.result_sections ?? []}
          confirmations={form.confirmations ?? []}
          confirmed={confirmations}
          onToggleConfirm={disabled ? undefined : toggleConfirm}
          labelOf={labelOf}
          optionLabel={optionLabel}
          onJump={jump}
          exportLabel={(id) => catalog.exports.find((e) => e.id === id)?.label ?? id}
          stateLabel={(id) => catalog.statuses.find((x) => x.id === id)?.label ?? id}
        />
      )}

      {/* Save feedback */}
      {saveError ? (
        <div style={{ marginTop: '1rem' }}>
          {stale ? (
            <Alert tone="warning" icon="sync_problem"
              action={<Button label={t('configurator.reload', { defaultValue: 'Reload' })} icon="refresh" onClick={() => void load()} />}>
              {t('configurator.conflict', { defaultValue: 'Someone else changed this configuration after you opened it. Reload to continue with the current state — your unsaved changes will be discarded.' })}
            </Alert>
          ) : <ErrorView error={saveError} />}
        </div>
      ) : null}

      {/* Navigation */}
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', marginTop: '1.5rem', paddingTop: '1.25rem', borderTop: '1px solid var(--lx-border-soft)' }}>
        <Button small={false}
          label={current === 0 ? t('common.cancel', { defaultValue: 'Cancel' }) : t('common.back', { defaultValue: 'Back' })}
          icon={current === 0 ? undefined : 'arrow_back'}
          onClick={() => (current === 0 ? onCancel() : setStep(current - 1))} />
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          {!evaluation.orderable && current === reviewIndex && (
            <span style={{ fontSize: '0.72rem', color: 'var(--lx-text-muted)' }}>{t('configurator.draftHint', { defaultValue: 'Incomplete configurations are saved as drafts.' })}</span>
          )}
          <Button small={false} label={isEdit ? t('common.save', { defaultValue: 'Save' }) : t('configurator.saveDraft', { defaultValue: 'Save draft' })}
            icon="save" onClick={() => void save()} disabled={disabled || form.form === null}
            variant={current === reviewIndex ? 'primary' : 'default'} />
          {current < reviewIndex && (
            <Button small={false} label={t('configurator.next', { defaultValue: 'Next' })} iconRight="arrow_forward" variant="primary" onClick={() => setStep(current + 1)} />
          )}
        </div>
      </div>
    </div>
  )
}
