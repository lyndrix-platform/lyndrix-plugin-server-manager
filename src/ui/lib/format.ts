// Presentation helpers. They only turn values the server sent into text and
// colours — no catalog semantics, no limits, no rules.
import type { CatalogText, CheckMessage, Domain, DomainInterval, GapValue, Plain, QuantityValue } from './api'

type T = (key: string, options?: Record<string, unknown>) => string

export function isGap(v: unknown): v is GapValue {
  return !!v && typeof v === 'object' && !Array.isArray(v) && '$state' in (v as Record<string, unknown>)
}

export function isQuantity(v: unknown): v is QuantityValue {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false
  const keys = Object.keys(v as Record<string, unknown>)
  return keys.length === 2 && keys.includes('value') && keys.includes('unit')
}

/** Human text for any plain engine value (quantities, gaps, lists, objects). */
export function formatPlain(v: Plain, t?: T): string {
  if (v === null || v === undefined || v === '') return '—'
  if (isGap(v)) return t ? t('value.undetermined', { defaultValue: 'undetermined ({{state}})', state: v.$state }) : `? (${v.$state})`
  if (isQuantity(v)) return `${v.value} ${v.unit}`
  if (typeof v === 'boolean') return t ? (v ? t('value.yes', { defaultValue: 'yes' }) : t('value.no', { defaultValue: 'no' })) : String(v)
  if (Array.isArray(v)) return v.length ? v.map((x) => formatPlain(x, t)).join(', ') : '—'
  if (typeof v === 'object') {
    return Object.entries(v as Record<string, unknown>).map(([k, x]) => `${k}: ${formatPlain(x, t)}`).join(' · ')
  }
  return String(v)
}

/** An amount exactly as the server computed it (number or decimal string). */
export function formatAmount(amount: Plain, currency?: string | null): string {
  if (amount === null || amount === undefined || amount === '') return '—'
  return currency ? `${String(amount)} ${currency}` : String(amount)
}

function bound(v: number | string | null | undefined): string {
  return v === null || v === undefined ? '…' : String(v)
}

function interval(i: DomainInterval, t: T): string {
  const range = `${i.min_inclusive === false ? '>' : ''}${bound(i.min)}–${i.max_inclusive === false ? '<' : ''}${bound(i.max)}`
  return i.step !== null && i.step !== undefined
    ? t('domain.intervalStep', { defaultValue: '{{range}}, step {{step}}', range, step: String(i.step) })
    : range
}

/** The domain as a hint: discrete values listed, intervals kept as intervals. */
export function formatDomain(domain: Domain | undefined, t: T): string | null {
  if (!domain) return null
  const parts: string[] = []
  if (domain.values?.length) parts.push(domain.values.map((v) => formatPlain(v)).join(', '))
  if (domain.intervals?.length) parts.push(domain.intervals.map((i) => interval(i, t)).join('; '))
  if (!parts.length) return null
  let text = parts.join('; ')
  if (domain.unit) text += ` ${domain.unit}`
  if (domain.exceptions?.length) text += ` ${t('domain.exceptions', { defaultValue: '(exceptions possible)' })}`
  return t('domain.allowed', { defaultValue: 'Allowed: {{text}}', text })
}

/** Pick the active locale from catalog text that was sent unlocalised. */
export function pickText(text: CatalogText, lang?: string): string {
  if (!text) return ''
  if (typeof text === 'string') return text
  const short = (lang || '').split('-')[0]
  return text[lang || ''] ?? text[short] ?? text.en ?? Object.values(text)[0] ?? ''
}

// ─── Tones ──────────────────────────────────────────────────────────────────

export type Tone = 'neutral' | 'error' | 'warning' | 'accent' | 'success'

/** Tone of a check message, from its outcome / effect only. */
export function toneOf(m: Pick<CheckMessage, 'outcome' | 'effect' | 'severity'>): Tone {
  switch (m.outcome) {
    case 'passed': return 'success'
    case 'needs_input': return 'neutral'
    case 'requires_approval': return 'accent'
    case 'unresolved': return 'warning'
    case 'failed': return m.effect === 'block' ? 'error' : 'warning'
    default: return 'neutral'
  }
}

export function toneColor(tone: Tone): string {
  switch (tone) {
    case 'error': return 'var(--lx-state-down)'
    case 'warning': return 'var(--lx-state-paused)'
    case 'accent': return 'var(--lx-accent)'
    case 'success': return 'var(--lx-state-up)'
    default: return 'var(--lx-text-muted)'
  }
}

export function toneIcon(tone: Tone): string {
  switch (tone) {
    case 'error': return 'error_outline'
    case 'warning': return 'warning_amber'
    case 'accent': return 'verified_user'
    case 'success': return 'check_circle'
    default: return 'info'
  }
}

/** Map a catalog colour name to a theme token; CSS colours pass through. */
export function paletteColor(name?: string | null): string {
  const c = (name || '').trim().toLowerCase()
  if (!c) return 'var(--lx-state-unknown)'
  if (c.startsWith('#') || c.startsWith('var(') || c.startsWith('rgb') || c.startsWith('hsl')) return name as string
  if (['green', 'emerald', 'lime', 'teal', 'positive', 'success'].includes(c)) return 'var(--lx-state-up)'
  if (['red', 'rose', 'pink', 'negative', 'error', 'danger'].includes(c)) return 'var(--lx-state-down)'
  if (['amber', 'orange', 'yellow', 'warning'].includes(c)) return 'var(--lx-state-paused)'
  if (['cyan', 'accent', 'primary'].includes(c)) return 'var(--lx-accent)'
  if (['sky', 'blue', 'indigo', 'info'].includes(c)) return 'var(--lx-accent-2)'
  if (['violet', 'purple', 'fuchsia'].includes(c)) return 'var(--lx-accent-3)'
  return 'var(--lx-state-unknown)'
}

export function formatDateTime(iso: string | null | undefined, lang?: string): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(lang, { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

export function shortHash(hash?: string | null): string {
  return hash ? hash.slice(0, 12) : '—'
}

/** Offer a server-rendered text as a file download. */
export function downloadText(content: string, filename: string, contentType = 'text/plain') {
  const blob = new Blob([content], { type: `${contentType};charset=utf-8` })
  const href = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = href
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(href), 1000)
}
