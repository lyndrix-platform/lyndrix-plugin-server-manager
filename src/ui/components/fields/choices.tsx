// Choice widgets: tiles, cards, select, checkboxes, chips. Availability,
// reasons and approval markers come with every choice from the server.
import React from 'react'
import { useTranslation } from 'react-i18next'
import type { Choice, FormField, Plain } from '../../lib/api'
import { isQuantity, paletteColor } from '../../lib/format'
import { Ico, Tile, tileRow, type TileState } from '../ui'

/**
 * Whether a choice id denotes the current value. Choice ids are plain values;
 * a quantity value is compared by its magnitude because the presets of a
 * quantity field are sent as bare magnitudes in the field's unit.
 */
export function sameValue(choiceId: Choice['id'], value: Plain): boolean {
  if (value === undefined || value === null) return false
  if (isQuantity(value)) return String(value.value) === String(choiceId)
  if (typeof value === 'object') return false
  return value === choiceId || String(value) === String(choiceId)
}

export function choiceTitle(c: Choice): string | undefined {
  if (!c.available && c.reasons.length) return c.reasons.map((r) => r.message).join('\n')
  return c.description || undefined
}

function choiceState(c: Choice, selected: boolean): TileState {
  if (selected) return 'selected'
  if (!c.available) return 'disabled'
  if (c.approval_required) return 'approval'
  return 'normal'
}

function ApprovalMark() {
  const { t } = useTranslation('server_manager')
  return (
    <span title={t('field.approvalRequired', { defaultValue: 'Needs an approval' })}
      style={{ display: 'inline-flex', alignItems: 'center', gap: 2, fontSize: '0.58rem', fontWeight: 600, color: 'var(--lx-state-paused)' }}>
      <span className="material-icons" style={{ fontSize: 12 }}>verified_user</span>
      {t('field.approval', { defaultValue: 'approval' })}
    </span>
  )
}

function Caption({ c }: { c: Choice }) {
  if (!c.available && c.reasons[0]) {
    return <span style={{ fontSize: '0.6rem', fontWeight: 400, opacity: 0.85, maxWidth: 220 }}>{c.reasons[0].message}</span>
  }
  return null
}

interface ChoiceProps {
  field: FormField
  choices: Choice[]
  value: Plain
  onPick: (id: Choice['id'] | undefined) => void
  readOnly: boolean
}

/** Compact tiles (numbers, classes) or larger cards (products, platforms). */
export function TileChoices({ field, choices, value, onPick, readOnly, large }: ChoiceProps & { large?: boolean }) {
  return (
    <div style={tileRow}>
      {choices.map((c) => {
        const selected = sameValue(c.id, value)
        const color = c.color ? paletteColor(c.color) : undefined
        return (
          <Tile
            key={String(c.id)}
            state={choiceState(c, selected)}
            readOnly={readOnly}
            title={choiceTitle(c)}
            onClick={() => onPick(selected && !field.required ? undefined : c.id)}
            style={large
              ? { minWidth: 160, maxWidth: 260, padding: '0.7rem 0.85rem', gap: 4, ...(color && !selected ? { borderLeft: `3px solid ${color}` } : null) }
              : { minWidth: 56, ...(c.icon ? { flexDirection: 'row', alignItems: 'center', gap: 6 } : { alignItems: 'center' }) }}
          >
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 700, fontSize: large ? '0.8rem' : undefined }}>
              <Ico name={c.icon} size={large ? 20 : 16} color={!selected && color ? color : undefined} />
              {c.label}
            </span>
            {large && c.description && c.available && (
              <span style={{ fontSize: '0.64rem', opacity: 0.75, fontWeight: 400 }}>{c.description}</span>
            )}
            {!large && c.description && c.available && !c.icon && (
              <span style={{ fontSize: '0.6rem', opacity: 0.7, fontWeight: 400 }}>{c.description}</span>
            )}
            <Caption c={c} />
            {c.approval_required && <ApprovalMark />}
          </Tile>
        )
      })}
    </div>
  )
}

export function SelectChoice({ field, choices, value, onPick, readOnly }: ChoiceProps) {
  const { t } = useTranslation('server_manager')
  const index = choices.findIndex((c) => sameValue(c.id, value))
  const current = index >= 0 ? choices[index] : null
  // Keep a value the server no longer offers visible instead of silently dropping it.
  const orphan = index < 0 && value !== undefined && value !== null && value !== ''
  return (
    <div>
      <select
        className="lx-select"
        style={{ width: '100%' }}
        disabled={readOnly}
        value={index >= 0 ? String(index) : orphan ? 'orphan' : ''}
        onChange={(e) => {
          const v = e.target.value
          if (v === '' ) onPick(undefined)
          else if (v !== 'orphan') onPick(choices[Number(v)].id)
        }}
      >
        <option value="">{field.placeholder || t('field.selectPlaceholder', { defaultValue: '— select —' })}</option>
        {orphan && <option value="orphan">{String(typeof value === 'object' ? JSON.stringify(value) : value)}</option>}
        {choices.map((c, i) => (
          <option key={String(c.id)} value={String(i)} disabled={!c.available && i !== index} title={choiceTitle(c)}>
            {c.label}
            {!c.available && c.reasons[0] ? ` — ${c.reasons[0].message}` : ''}
            {c.approval_required ? ` (${t('field.approval', { defaultValue: 'approval' })})` : ''}
          </option>
        ))}
      </select>
      {current?.description && <div style={{ fontSize: '0.66rem', color: 'var(--lx-text-muted)', marginTop: 3 }}>{current.description}</div>}
      {current?.approval_required && <ApprovalMark />}
    </div>
  )
}

interface MultiProps {
  field: FormField
  choices: Choice[]
  value: Plain
  onChange: (v: Plain[]) => void
  readOnly: boolean
  chips?: boolean
}

/**
 * Multi-select as checkboxes or chips. For the options field the server also
 * sends `effective` (included + derived options): those show as checked and
 * locked when the user did not pick them.
 */
export function MultiChoices({ field, choices, value, onChange, readOnly, chips }: MultiProps) {
  const { t } = useTranslation('server_manager')
  const selected: Plain[] = Array.isArray(value) ? value : []
  const effective = field.effective ?? []
  const isSelected = (c: Choice) => selected.some((v) => sameValue(c.id, v))
  const toggle = (c: Choice) => {
    if (isSelected(c)) onChange(selected.filter((v) => !sameValue(c.id, v)))
    else onChange([...selected, c.id])
  }

  const render = (c: Choice) => {
    const picked = isSelected(c)
    const automatic = !picked && effective.some((e) => e === c.id)
    const blocked = !c.available && !picked
    const inert = readOnly || blocked || automatic
    const note = automatic
      ? (c.included ? t('field.included', { defaultValue: 'included' }) : t('field.addedAutomatically', { defaultValue: 'added automatically' }))
      : null
    if (chips) {
      const state: TileState = picked || automatic ? 'selected' : blocked ? 'disabled' : c.approval_required ? 'approval' : 'normal'
      return (
        <Tile key={String(c.id)} state={state} readOnly={inert} title={choiceTitle(c) ?? note ?? undefined} onClick={() => toggle(c)}
          style={{ flexDirection: 'row', alignItems: 'center', gap: 6, borderRadius: 999, padding: '0.3rem 0.75rem', opacity: automatic ? 0.75 : undefined }}>
          <Ico name={picked || automatic ? 'check' : c.icon} size={14} />
          {c.label}
          {c.approval_required && <ApprovalMark />}
        </Tile>
      )
    }
    return (
      <label key={String(c.id)} title={choiceTitle(c)} style={{
        display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: '0.8rem', cursor: inert ? 'default' : 'pointer',
        opacity: blocked ? 0.45 : 1, color: 'var(--lx-text)', padding: '0.2rem 0',
      }}>
        <input type="checkbox" checked={picked || automatic} disabled={inert} onChange={() => toggle(c)} style={{ marginTop: 2 }} />
        <span style={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 600 }}>
            <Ico name={c.icon} size={15} />
            {c.label}
            {note && <span style={{ fontSize: '0.64rem', fontWeight: 400, color: 'var(--lx-text-muted)' }}>({note})</span>}
            {c.approval_required && <ApprovalMark />}
          </span>
          {c.description && <span style={{ fontSize: '0.68rem', color: 'var(--lx-text-muted)' }}>{c.description}</span>}
          {blocked && c.reasons[0] && <span style={{ fontSize: '0.66rem', color: 'var(--lx-state-down)' }}>{c.reasons[0].message}</span>}
        </span>
      </label>
    )
  }

  const wrap = (items: Choice[]) => (
    <div style={chips ? tileRow : { display: 'flex', flexDirection: 'column', gap: 2 }}>{items.map(render)}</div>
  )

  // Option groups (sent with the options field) are shown as labelled sections.
  const groups = field.groups ?? []
  if (!groups.length) return wrap(choices)
  const grouped = new Set(groups.flatMap((g) => g.options))
  const rest = choices.filter((c) => !grouped.has(String(c.id)))
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      {rest.length > 0 && wrap(rest)}
      {groups.map((g) => {
        const members = choices.filter((c) => g.options.includes(String(c.id)))
        if (!members.length) return null
        return (
          <div key={g.id}>
            <div style={{ fontSize: '0.7rem', fontWeight: 600, color: 'var(--lx-text-muted)', marginBottom: 2 }}>
              {g.label}
              <span style={{ fontWeight: 400, marginLeft: 6 }}>
                {t(`field.groupSelect.${g.select}`, { defaultValue: g.select.replace(/_/g, ' ') })}
              </span>
            </div>
            {wrap(members)}
          </div>
        )
      })}
    </div>
  )
}
