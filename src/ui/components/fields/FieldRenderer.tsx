// The one generic field renderer: it switches on `widget` only and renders
// whatever the server described (label, help, unit, domain hint, choices,
// messages). It sends back what the user typed; it never validates, limits
// or computes anything itself.
import React, { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Check, CheckMessage, FormField, Plain } from '../../lib/api'
import { formatDomain, formatPlain, isGap, isQuantity } from '../../lib/format'
import { Button, IconButton, Ico, fieldLabel, mutedText } from '../ui'
import { MultiChoices, SelectChoice, TileChoices } from './choices'
import { MessageList, attributeRows } from './messages'

export interface FieldProps {
  field: FormField
  /** Current input for this field (undefined = not entered). */
  value: Plain
  /** undefined removes the value from the input. */
  onChange: (value: Plain | undefined) => void
  /** Whole form read-only (busy, record locked). */
  disabled?: boolean
  /** Checks of the current evaluation, used to place repeater messages on rows. */
  checks?: Check[]
  /** Messages placed here by a parent (repeater cells); overrides field.messages. */
  messages?: CheckMessage[]
  /** Hide label/help (used inside compact repeater rows). */
  bare?: boolean
}

// ─── Text-like inputs ───────────────────────────────────────────────────────

/** Text shown in an input for a stored value (quantity in its own unit stays bare). */
function displayText(value: Plain, unit?: string | null): string {
  if (value === undefined || value === null || isGap(value)) return ''
  if (isQuantity(value)) return value.unit === unit ? String(value.value) : `${value.value} ${value.unit}`
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

/**
 * How typed text travels to the server. Text, dates and quantities go as the
 * raw string (the engine parses "16", "16 GiB", "0.5 TiB"); integer and decimal
 * fields need a JSON number, so a plain numeric literal is sent as a number
 * and anything else as the raw text, which the server then reports.
 */
function encodeText(field: FormField, text: string): Plain | undefined {
  if (text === '') return undefined
  if (field.type === 'integer' || field.type === 'decimal') {
    const trimmed = text.trim()
    if (/^-?\d+(\.\d+)?$/.test(trimmed)) return Number(trimmed)
    return text
  }
  return text
}

/** Input that keeps the typed text while the server's echo of it arrives. */
function DraftInput({ field, value, onChange, readOnly, multiline, type = 'text', placeholder, width }: {
  field: FormField; value: Plain; onChange: (v: Plain | undefined) => void; readOnly: boolean
  multiline?: boolean; type?: string; placeholder?: string; width?: number | string
}) {
  const external = displayText(value, field.unit)
  const [draft, setDraft] = useState(external)
  const focused = useRef(false)
  useEffect(() => { if (!focused.current) setDraft(external) }, [external])
  const common = {
    value: draft,
    disabled: readOnly,
    placeholder: placeholder ?? field.placeholder ?? undefined,
    maxLength: field.max_length,
    onFocus: () => { focused.current = true },
    onBlur: () => { focused.current = false; setDraft(external) },
  }
  const change = (text: string) => { setDraft(text); onChange(encodeText(field, text)) }
  if (multiline) {
    return <textarea className="lx-textarea" style={{ minHeight: 64, resize: 'vertical', width: '100%' }} {...common}
      onChange={(e) => change(e.target.value)} />
  }
  return <input className="lx-input" type={type} inputMode={type === 'text' && (field.type === 'integer' || field.type === 'decimal') ? 'decimal' : undefined}
    style={{ width: width ?? '100%' }} {...common} onChange={(e) => change(e.target.value)} />
}

function Unit({ unit }: { unit?: string | null }) {
  if (!unit) return null
  return <span style={{ fontSize: '0.75rem', color: 'var(--lx-text-muted)', whiteSpace: 'nowrap' }}>{unit}</span>
}

function Toggle({ field, value, onChange, readOnly }: { field: FormField; value: Plain; onChange: (v: Plain) => void; readOnly: boolean }) {
  const { t } = useTranslation('server_manager')
  const on = value === true
  // The server judges both states; if switching is not possible it says why.
  const other = (field.choices ?? []).find((c) => c.id === !on)
  const blocked = other ? !other.available : false
  return (
    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: '0.8rem', color: 'var(--lx-text)', cursor: readOnly || blocked ? 'default' : 'pointer' }}
      title={blocked ? other?.reasons.map((r) => r.message).join('\n') : undefined}>
      <input type="checkbox" role="switch" checked={on} disabled={readOnly || blocked} onChange={() => onChange(!on)} />
      {on ? t('value.yes', { defaultValue: 'yes' }) : t('value.no', { defaultValue: 'no' })}
      {other?.approval_required && <Ico name="verified_user" size={14} color="var(--lx-state-paused)" title={t('field.approvalRequired', { defaultValue: 'Needs an approval' })} />}
    </label>
  )
}

// ─── Composite widgets ──────────────────────────────────────────────────────

function ObjectFields({ field, value, onChange, disabled, checks, cellMessages }: {
  field: FormField; value: Plain; onChange: (v: Plain | undefined) => void; disabled?: boolean
  checks?: Check[]; cellMessages?: Map<string, CheckMessage[]>
}) {
  const obj = value && typeof value === 'object' && !Array.isArray(value) && !isGap(value) && !isQuantity(value)
    ? (value as Record<string, Plain>) : {}
  const set = (key: string, v: Plain | undefined) => {
    const next = { ...obj }
    if (v === undefined) delete next[key]
    else next[key] = v
    onChange(Object.keys(next).length ? next : undefined)
  }
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '0.5rem 0.75rem', alignItems: 'start' }}>
      {(field.fields ?? []).filter((f) => f.visible).map((f) => (
        <FieldRenderer key={f.id} field={f} value={obj[f.id]} onChange={(v) => set(f.id, v)} disabled={disabled}
          checks={checks} messages={cellMessages ? cellMessages.get(f.id) ?? [] : undefined} />
      ))}
    </div>
  )
}

function Repeater({ field, value, onChange, disabled, checks }: {
  field: FormField; value: Plain; onChange: (v: Plain | undefined) => void; disabled?: boolean; checks?: Check[]
}) {
  const { t } = useTranslation('server_manager')
  const rows: Plain[] = Array.isArray(value) ? value : []
  const item = field.item
  const readOnly = !!disabled || !field.editable
  const canAdd = !readOnly && (field.max_items === undefined || rows.length < field.max_items)
  const canRemove = !readOnly && (field.min_items === undefined || rows.length > field.min_items)
  const placed = attributeRows(field.path, field.messages, checks)
  const setRow = (i: number, v: Plain | undefined) => {
    const next = rows.slice()
    next[i] = v === undefined ? (item?.fields ? {} : null) : v
    onChange(next)
  }
  const remove = (i: number) => {
    const next = rows.filter((_, j) => j !== i)
    onChange(next.length ? next : undefined)
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {rows.map((row, i) => {
        const bucket = placed.rows.get(i)
        return (
          <div key={i} style={{
            display: 'flex', gap: 8, alignItems: 'flex-start', padding: '0.6rem 0.7rem',
            borderRadius: 'var(--lx-radius-md)', border: '1px solid var(--lx-border-soft)',
            background: 'var(--lx-surface-glass, var(--lx-surface))',
          }}>
            <span className="lx-mono" style={{ fontSize: '0.7rem', color: 'var(--lx-text-muted)', paddingTop: 22, minWidth: 16 }}>{i + 1}</span>
            <div style={{ flex: 1, minWidth: 0 }}>
              {item && item.fields
                ? <ObjectFields field={item} value={row} onChange={(v) => setRow(i, v)} disabled={readOnly} checks={checks} cellMessages={bucket?.cells} />
                : item && <FieldRenderer field={item} value={row} onChange={(v) => setRow(i, v)} disabled={readOnly} bare messages={bucket?.row ?? []} />}
              {item?.fields && bucket && <MessageList messages={bucket.row} />}
            </div>
            {!readOnly && (
              <div style={{ paddingTop: 18 }}>
                <IconButton icon="delete_outline" danger disabled={!canRemove} onClick={() => remove(i)}
                  title={t('field.removeRow', { defaultValue: 'Remove row' })} />
              </div>
            )}
          </div>
        )
      })}
      {rows.length === 0 && <div style={{ ...mutedText, fontStyle: 'italic' }}>{t('field.noRows', { defaultValue: 'No entries yet.' })}</div>}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        {!readOnly && (
          <Button label={t('field.addRow', { defaultValue: 'Add entry' })} icon="add" disabled={!canAdd}
            onClick={() => onChange([...rows, item?.fields ? {} : null])} />
        )}
        {(field.min_items !== undefined || field.max_items !== undefined) && (
          <span style={mutedText}>
            {t('field.itemBounds', {
              defaultValue: '{{min}}–{{max}} entries',
              min: field.min_items ?? 0, max: field.max_items ?? '…',
            })}
          </span>
        )}
      </div>
      <MessageList messages={placed.general} />
    </div>
  )
}

// ─── Renderer ───────────────────────────────────────────────────────────────

export function FieldRenderer({ field, value, onChange, disabled, checks, messages, bare }: FieldProps) {
  const { t } = useTranslation('server_manager')
  if (!field.visible) return null
  const readOnly = !!disabled || !field.editable
  const choices = field.choices ?? []
  const hasPresets = (field.presets ?? []).length > 0
  const shown = messages ?? field.messages
  let body: React.ReactNode
  let ownMessages = true

  switch (field.widget) {
    case 'textarea':
      body = <DraftInput field={field} value={value} onChange={onChange} readOnly={readOnly} multiline />
      break
    case 'number':
    case 'quantity':
      body = (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          {choices.length > 0 && <TileChoices field={field} choices={choices} value={value} onPick={onChange} readOnly={readOnly} />}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <DraftInput field={field} value={value} onChange={onChange} readOnly={readOnly} width={choices.length ? 140 : '100%'} />
            <Unit unit={field.unit} />
          </div>
        </div>
      )
      break
    case 'date':
      body = <DraftInput field={field} value={value} onChange={onChange} readOnly={readOnly} type="date" />
      break
    case 'toggle':
      body = <Toggle field={field} value={value} onChange={onChange} readOnly={readOnly} />
      break
    case 'select':
      body = <SelectChoice field={field} choices={choices} value={value} onPick={onChange} readOnly={readOnly} />
      break
    case 'tiles':
    case 'cards':
      body = (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <TileChoices field={field} choices={choices} value={value} onPick={onChange} readOnly={readOnly} large={field.widget === 'cards'} />
          {/* Presets are suggestions: a free value can still be entered. */}
          {hasPresets && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <DraftInput field={field} value={value} onChange={onChange} readOnly={readOnly} width={140}
                placeholder={t('field.otherValue', { defaultValue: 'other value' })} />
              <Unit unit={field.unit} />
            </div>
          )}
        </div>
      )
      break
    case 'checkboxes':
    case 'chips':
      body = <MultiChoices field={field} choices={choices} value={value} onChange={(v) => onChange(v.length ? v : [])}
        readOnly={readOnly} chips={field.widget === 'chips'} />
      break
    case 'repeater':
      body = <Repeater field={field} value={value} onChange={onChange} disabled={disabled} checks={checks} />
      ownMessages = false
      break
    case 'group':
      body = <ObjectFields field={field} value={value} onChange={onChange} disabled={readOnly} checks={checks} />
      break
    case 'readonly':
      body = (
        <div className="lx-mono" style={{ fontSize: '0.85rem', color: 'var(--lx-text)', padding: '0.4rem 0' }}>
          {formatPlain(value, t)}
        </div>
      )
      break
    case 'text':
    default:
      body = (
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <DraftInput field={field} value={value} onChange={onChange} readOnly={readOnly} />
          <Unit unit={field.unit} />
        </div>
      )
  }

  const domainHint = formatDomain(field.domain, t)
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0 }}>
      {!bare && (
        <label style={{ ...fieldLabel, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
          <Ico name={field.icon} size={14} />
          {field.label}
          {field.required && <span style={{ color: 'var(--lx-accent)' }}>*</span>}
          {!field.editable && field.widget !== 'readonly' && (
            <Ico name="lock" size={12} title={t('field.locked', { defaultValue: 'Not editable' })} />
          )}
          {field.defaulted && <span style={{ fontWeight: 400, fontSize: '0.64rem' }}>({t('field.default', { defaultValue: 'default' })})</span>}
        </label>
      )}
      {body}
      {!bare && field.help && <div style={{ fontSize: '0.68rem', color: 'var(--lx-text-muted)' }}>{field.help}</div>}
      {domainHint && field.widget !== 'readonly' && <div style={{ fontSize: '0.66rem', color: 'var(--lx-text-muted)' }}>{domainHint}</div>}
      {ownMessages && <MessageList messages={shown} />}
    </div>
  )
}
