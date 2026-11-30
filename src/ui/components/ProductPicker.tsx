// Product selection before the configurator starts: one card per product the
// catalog overview lists (label, description, ui.icon / ui.color).
import React from 'react'
import { useTranslation } from 'react-i18next'
import type { CatalogOverview } from '../lib/api'
import { paletteColor } from '../lib/format'
import { Empty, IconButton, Ico, Tile, h1Style, pageStyle } from './ui'

export function ProductPicker({ catalog, onPick, onCancel }: {
  catalog: CatalogOverview; onPick: (productId: string) => void; onCancel: () => void
}) {
  const { t } = useTranslation('server_manager')
  return (
    <div style={pageStyle(920)}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', marginBottom: '0.4rem' }}>
        <IconButton icon="arrow_back" title={t('common.back', { defaultValue: 'Back' })} onClick={onCancel} />
        <h1 style={h1Style}>{t('picker.title', { defaultValue: 'New server' })}</h1>
      </div>
      <p style={{ margin: '0 0 1.25rem 2.9rem', fontSize: '0.8rem', color: 'var(--lx-text-muted)' }}>
        {t('picker.subtitle', { defaultValue: 'Choose what you want to configure.' })}
      </p>
      {catalog.products.length === 0
        ? <Empty icon="inventory_2" text={t('picker.empty', { defaultValue: 'The active catalog offers no products.' })} />
        : (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: '0.75rem' }}>
            {catalog.products.map((p) => {
              const color = paletteColor(p.ui?.color)
              return (
                <Tile key={p.id} state="normal" onClick={() => onPick(p.id)}
                  style={{ padding: '1rem', gap: 6, minHeight: 120, borderLeft: `3px solid ${color}` }}>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: '0.95rem', fontWeight: 700 }}>
                    <Ico name={p.ui?.icon ?? 'dns'} size={22} color={color} />
                    {p.label}
                  </span>
                  {p.description && <span style={{ fontSize: '0.74rem', fontWeight: 400, color: 'var(--lx-text-muted)', lineHeight: 1.4 }}>{p.description}</span>}
                  {p.tags.length > 0 && (
                    <span style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginTop: 'auto' }}>
                      {p.tags.map((tag) => <span key={tag} className="lx-badge" style={{ fontSize: '0.6rem' }}>{tag}</span>)}
                    </span>
                  )}
                </Tile>
              )
            })}
          </div>
        )}
    </div>
  )
}
