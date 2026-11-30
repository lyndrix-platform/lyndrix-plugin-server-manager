// Small presentational building blocks in the host's visual language
// (lx-card, lx-btn, lx-badge, --lx-* tokens). No catalog knowledge here.
import React from 'react'
import { useTranslation } from 'react-i18next'
import { toneColor, toneIcon, type Tone } from '../lib/format'

// Card-like panels carry the host `lx-card` class so they pick up the host's
// liquid-glass surface; only structural layout stays inline.
export const cardStyle: React.CSSProperties = {
  borderRadius: 'var(--lx-radius-md)',
  padding: '1rem',
  display: 'flex',
  flexDirection: 'column',
  gap: '0.75rem',
}

export const fieldLabel: React.CSSProperties = {
  fontSize: '0.75rem',
  fontWeight: 500,
  color: 'var(--lx-text-muted)',
}

export const mutedText: React.CSSProperties = { fontSize: '0.74rem', color: 'var(--lx-text-muted)' }

export const pageStyle = (maxWidth: number): React.CSSProperties => ({
  maxWidth, margin: '0 auto', padding: '1.25rem 1.5rem 3rem',
})

export const h1Style: React.CSSProperties = {
  margin: 0, fontSize: '1.25rem', fontWeight: 700, letterSpacing: '-0.01em', color: 'var(--lx-text)',
}

export function Ico({ name, size = 18, color, title }: { name?: string | null; size?: number; color?: string; title?: string }) {
  if (!name) return null
  return (
    <span className="material-icons" title={title} style={{ fontSize: size, lineHeight: 1, flexShrink: 0, color }} aria-hidden={!title}>
      {name}
    </span>
  )
}

export function Button({
  label, onClick, disabled, variant = 'default', type = 'button', icon, iconRight, title, small = true,
}: {
  label: string
  onClick?: () => void
  disabled?: boolean
  variant?: 'default' | 'danger' | 'primary'
  type?: 'button' | 'submit'
  icon?: string
  iconRight?: string
  title?: string
  small?: boolean
}) {
  const base = variant === 'primary' ? 'lx-btn lx-btn--primary' : variant === 'danger' ? 'lx-btn lx-btn--danger' : 'lx-btn lx-btn--secondary'
  return (
    <button type={type} onClick={onClick} disabled={disabled} className={small ? `${base} lx-btn--sm` : base} title={title}>
      {icon && <Ico name={icon} size={16} />}
      {label}
      {iconRight && <Ico name={iconRight} size={16} />}
    </button>
  )
}

export function IconButton({ icon, title, onClick, danger, disabled }: {
  icon: string; title: string; onClick?: () => void; danger?: boolean; disabled?: boolean
}) {
  return (
    <button type="button" onClick={onClick} title={title} aria-label={title} disabled={disabled}
      className={danger ? 'lx-icon-btn lx-icon-btn--danger' : 'lx-icon-btn'}>
      <Ico name={icon} size={18} />
    </button>
  )
}

/** Coloured notice box; tone decides colour and icon. */
export function Alert({ tone, children, icon, action }: {
  tone: Tone; children: React.ReactNode; icon?: string; action?: React.ReactNode
}) {
  const color = toneColor(tone)
  return (
    <div role={tone === 'error' ? 'alert' : undefined} style={{
      display: 'flex', alignItems: 'flex-start', gap: 8,
      padding: '0.6rem 0.9rem',
      borderRadius: 'var(--lx-radius-md)',
      background: `color-mix(in srgb, ${color} 10%, transparent)`,
      border: `1px solid color-mix(in srgb, ${color} 25%, transparent)`,
      color: tone === 'neutral' ? 'var(--lx-text)' : color,
      fontSize: '0.78rem',
      lineHeight: 1.45,
    }}>
      <Ico name={icon ?? toneIcon(tone)} size={18} color={color} />
      <div style={{ flex: 1, minWidth: 0 }}>{children}</div>
      {action}
    </div>
  )
}

export function Badge({ color, children, title, icon, dot }: {
  color: string; children: React.ReactNode; title?: string; icon?: string | null; dot?: boolean
}) {
  return (
    <span className="lx-badge" title={title} style={{
      color,
      background: `color-mix(in srgb, ${color} 13%, transparent)`,
      borderColor: `color-mix(in srgb, ${color} 28%, transparent)`,
    }}>
      {dot && <span className="lx-dot" />}
      {icon && <Ico name={icon} size={13} />}
      {children}
    </span>
  )
}

export function ToneBadge({ tone, children, title }: { tone: Tone; children: React.ReactNode; title?: string }) {
  return <Badge color={toneColor(tone)} title={title}>{children}</Badge>
}

export function Spinner() {
  return (
    <div style={{ display: 'flex', justifyContent: 'center', padding: '2.5rem 0' }}>
      <span className="lx-spinner" />
    </div>
  )
}

export function Card({ title, icon, help, children, actions, style }: {
  title?: React.ReactNode; icon?: string | null; help?: string; children: React.ReactNode
  actions?: React.ReactNode; style?: React.CSSProperties
}) {
  return (
    <div className="lx-card" style={{ ...cardStyle, ...style }}>
      {(title || actions) && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, justifyContent: 'space-between' }}>
          <div className="lx-section-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <Ico name={icon} size={16} />
            {title}
          </div>
          {actions && <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>{actions}</div>}
        </div>
      )}
      {help && <div style={mutedText}>{help}</div>}
      {children}
    </div>
  )
}

/** Simple key/value list for read-only summaries. */
export function KeyValues({ rows }: { rows: [React.ReactNode, React.ReactNode][] }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'minmax(120px, max-content) 1fr', gap: '0.35rem 1rem', fontSize: '0.8rem' }}>
      {rows.map(([k, v], i) => (
        <React.Fragment key={i}>
          <div style={{ color: 'var(--lx-text-muted)' }}>{k}</div>
          <div style={{ color: 'var(--lx-text)', minWidth: 0, overflowWrap: 'anywhere' }}>{v}</div>
        </React.Fragment>
      ))}
    </div>
  )
}

/** Modal confirmation; the text comes from the server (e.g. a transition's `confirm`). */
export function ConfirmDialog({ title, message, confirmLabel, danger, onConfirm, onCancel }: {
  title: string; message: string; confirmLabel: string; danger?: boolean
  onConfirm: () => void; onCancel: () => void
}) {
  const { t } = useTranslation('server_manager')
  return (
    <div role="dialog" aria-modal="true" onClick={onCancel} style={{
      position: 'fixed', inset: 0, zIndex: 1000, display: 'flex', alignItems: 'center', justifyContent: 'center',
      background: 'color-mix(in srgb, var(--lx-bg) 60%, transparent)', padding: '1rem',
    }}>
      <div className="lx-card" onClick={(e) => e.stopPropagation()} style={{ ...cardStyle, maxWidth: 440, width: '100%', background: 'var(--lx-elevated-glass, var(--lx-elevated))' }}>
        <div style={{ fontWeight: 700, color: 'var(--lx-text)' }}>{title}</div>
        <div style={{ fontSize: '0.85rem', color: 'var(--lx-text)', lineHeight: 1.5 }}>{message}</div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <Button label={t('common.cancel', { defaultValue: 'Cancel' })} onClick={onCancel} />
          <Button label={confirmLabel} variant={danger ? 'danger' : 'primary'} onClick={onConfirm} />
        </div>
      </div>
    </div>
  )
}

export function Empty({ icon, text, children }: { icon: string; text: string; children?: React.ReactNode }) {
  return (
    <div className="lx-card lx-empty">
      <span className="material-icons">{icon}</span>
      <p style={{ fontSize: '0.875rem', margin: 0 }}>{text}</p>
      {children}
    </div>
  )
}

// ─── Tiles (selectable choice cells) ────────────────────────────────────────

export type TileState = 'normal' | 'selected' | 'disabled' | 'approval'

export function tileStyle(state: TileState): React.CSSProperties {
  const base: React.CSSProperties = {
    position: 'relative',
    display: 'flex',
    flexDirection: 'column',
    alignItems: 'flex-start',
    gap: 2,
    padding: '0.5rem 0.7rem',
    minWidth: 56,
    borderRadius: 'var(--lx-radius-md)',
    fontSize: '0.72rem',
    fontWeight: 600,
    lineHeight: 1.2,
    cursor: 'pointer',
    userSelect: 'none',
    textAlign: 'left',
    transition: 'all var(--lx-transition-fast) var(--lx-ease)',
    border: '1px solid var(--lx-border-soft)',
    background: 'var(--lx-surface-glass, var(--lx-surface))',
    backdropFilter: 'blur(var(--lx-glass-blur)) saturate(var(--lx-glass-saturate))',
    WebkitBackdropFilter: 'blur(var(--lx-glass-blur)) saturate(var(--lx-glass-saturate))',
    color: 'var(--lx-text)',
    font: 'inherit',
  }
  if (state === 'selected') {
    return { ...base, border: '1px solid var(--lx-accent)', background: 'color-mix(in srgb, var(--lx-accent) 16%, transparent)', color: 'var(--lx-accent)' }
  }
  if (state === 'disabled') {
    return { ...base, opacity: 0.38, cursor: 'not-allowed', color: 'var(--lx-text-muted)' }
  }
  if (state === 'approval') {
    return { ...base, border: '1px solid var(--lx-state-paused)', background: 'color-mix(in srgb, var(--lx-state-paused) 14%, transparent)', color: 'var(--lx-state-paused)' }
  }
  return base
}

export const tileRow: React.CSSProperties = { display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'stretch' }

export function Tile({ state, onClick, children, style, title, readOnly }: {
  state: TileState
  onClick?: () => void
  children: React.ReactNode
  style?: React.CSSProperties
  title?: string
  readOnly?: boolean
}) {
  // Unavailable tiles stay clickable-looking-disabled but are not focusable buttons
  // that could submit anything; a read-only field shows the tiles without action.
  const inert = state === 'disabled' || readOnly
  return (
    <button
      type="button"
      title={title}
      aria-pressed={state === 'selected'}
      aria-disabled={inert || undefined}
      onClick={inert ? undefined : onClick}
      style={{ ...tileStyle(state), ...(readOnly && state !== 'disabled' ? { cursor: 'default' } : null), ...style }}
    >
      {children}
    </button>
  )
}
