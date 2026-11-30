// Server Manager root: list page (columns, filters and search from the
// catalog's list view, evaluated by the server), product picker,
// configurator, detail page and the settings route.
import React, { useCallback, useEffect, useMemo, useState } from 'react'
// react-i18next is provided by the host shell (window.__lyndrix_react_i18next);
// strings come from locales/server_manager.<locale>.json (namespace "server_manager").
import { useTranslation } from 'react-i18next'
import { serverManagerApi, spaNavigate } from './lib/api'
import type { CatalogOverview, CatalogView, Plain, ServerListResponse, ServerRecord, ServerStats, ViewColumn, ViewRow } from './lib/api'
import { downloadText, formatPlain, paletteColor, pickText } from './lib/format'
import { ErrorView } from './components/ErrorView'
import { MaintenanceBadge, SyncIndicator } from './components/Maintenance'
import { ProductPicker } from './components/ProductPicker'
import { Badge, Button, Empty, Spinner, h1Style, pageStyle } from './components/ui'
import Configurator from './Configurator'
import ServerDetail from './ServerDetail'
import SettingsView from './SettingsView'

// ─── Navigation ─────────────────────────────────────────────────────────────

function goSettings() {
  const p = window.location.pathname.replace(/\/+$/, '')
  spaNavigate(p.endsWith('/server-manager') ? `${p}/settings` : `${p}/server-manager/settings`)
}

function goBack() {
  const p = window.location.pathname.replace(/\/+$/, '')
  spaNavigate(p.endsWith('/settings') ? p.slice(0, -'/settings'.length) : p)
}

function deepLink(path: string) {
  return (e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); spaNavigate(path) }
}

function useCatalog(locale?: string) {
  const [catalog, setCatalog] = useState<CatalogOverview | null>(null)
  const [error, setError] = useState<unknown>(null)
  const load = useCallback(() => {
    setError(null)
    serverManagerApi.getCatalog(locale).then(setCatalog).catch(setError)
  }, [locale])
  useEffect(() => { load() }, [load])
  return { catalog, error, reload: load }
}

// ─── Cells ──────────────────────────────────────────────────────────────────

function keyOf(v: Plain): string {
  return v === null || v === undefined ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v)
}

function Cell({ column, value, catalog }: { column: ViewColumn; value: Plain; catalog: CatalogOverview }) {
  const { t } = useTranslation('server_manager')
  if (value === null || value === undefined || value === '') return <span style={{ color: 'var(--lx-text-muted)' }}>—</span>
  switch (column.widget) {
    case 'mono':
      return <span className="lx-mono" style={{ fontSize: '0.72rem', color: 'var(--lx-text-muted)' }}>{formatPlain(value, t)}</span>
    case 'badge':
      return <Badge color="var(--lx-accent-2)">{formatPlain(value, t)}</Badge>
    case 'chips': {
      const list = Array.isArray(value) ? value : [value]
      return <span style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>{list.map((v, i) => <Badge key={i} color="var(--lx-text-muted)">{formatPlain(v, t)}</Badge>)}</span>
    }
    case 'status': {
      // A status column refers to the catalog's statuses (label + colour).
      const status = catalog.statuses.find((s) => s.id === value)
      return <Badge color={paletteColor(status?.color)} dot>{status?.label ?? formatPlain(value, t)}</Badge>
    }
    default:
      return <span style={{ color: 'var(--lx-text)' }}>{formatPlain(value, t)}</span>
  }
}

// ─── Stats ──────────────────────────────────────────────────────────────────

function StatsHeader({ stats, catalog, servers }: { stats: ServerStats | null; catalog: CatalogOverview; servers: ServerRecord[] }) {
  const { t } = useTranslation('server_manager')
  const inMaintenance = servers.filter((s) => s.maintenance?.active === true).length
  const tiles: { label: string; value: number; color?: string }[] = [
    { label: t('list.statTotal', { defaultValue: 'Servers' }), value: stats?.total ?? servers.length },
    ...Object.entries(stats?.by_status ?? {}).map(([id, n]) => {
      const s = catalog.statuses.find((x) => x.id === id)
      return { label: s?.label ?? id, value: n, color: paletteColor(s?.color) }
    }),
    { label: t('list.inMaintenance', { defaultValue: 'In maintenance' }), value: inMaintenance, color: 'var(--lx-state-paused)' },
  ]
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(130px, 1fr))', gap: '0.6rem', marginBottom: '1rem' }}>
      {tiles.map((x) => (
        <div key={x.label} className="lx-card" style={{ padding: '0.7rem 0.9rem', borderRadius: 'var(--lx-radius-md)' }}>
          <div style={{ fontSize: '0.68rem', color: 'var(--lx-text-muted)', display: 'flex', alignItems: 'center', gap: 6 }}>
            {x.color && <span style={{ width: 7, height: 7, borderRadius: 999, background: x.color }} />}
            {x.label}
          </div>
          <div style={{ fontSize: '1.35rem', fontWeight: 700, color: 'var(--lx-text)', marginTop: 2 }}>{x.value}</div>
        </div>
      ))}
    </div>
  )
}

// ─── List ───────────────────────────────────────────────────────────────────

function ServerList({ catalog, onCreate, onOpen }: {
  catalog: CatalogOverview; onCreate: () => void; onOpen: (s: ServerRecord) => void
}) {
  const { t, i18n } = useTranslation('server_manager')
  const lang = i18n?.language
  const [data, setData] = useState<ServerListResponse | null>(null)
  const [stats, setStats] = useState<ServerStats | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [search, setSearch] = useState('')
  const [filters, setFilters] = useState<Record<string, string>>({})
  // '' = all, 'active' = in maintenance right now, 'none' = not in maintenance
  const [maintFilter, setMaintFilter] = useState<'' | 'active' | 'none'>('')
  const [confirmId, setConfirmId] = useState<number | null>(null)
  const [exporting, setExporting] = useState('')

  const load = useCallback(async () => {
    setLoading(true); setError(null)
    try {
      const [list, st] = await Promise.all([serverManagerApi.listServers(), serverManagerApi.stats().catch(() => null)])
      setData(list); setStats(st)
    } catch (err) { setError(err) } finally { setLoading(false) }
  }, [])

  useEffect(() => { void load() }, [load])

  const servers = data?.servers ?? []
  const view: CatalogView | null = useMemo(() => {
    if (!data?.view?.view) return null
    return catalog.views.find((v) => v.id === data.view.view && v.kind === 'list') ?? null
  }, [catalog, data])
  const rows = useMemo(() => new Map<number, ViewRow>((data?.view?.rows ?? []).map((r) => [r.id, r])), [data])
  const columns = view?.columns ?? []
  const viewFilters = view?.filters ?? []

  const filterOptions = useMemo(() => {
    const out: Record<string, { key: string; label: string }[]> = {}
    viewFilters.forEach((f) => {
      const seen = new Map<string, string>()
      rows.forEach((r) => {
        const v = r.filters[f.id]
        const k = keyOf(v)
        if (k && !seen.has(k)) seen.set(k, formatPlain(v, t))
      })
      out[f.id] = Array.from(seen, ([key, label]) => ({ key, label })).sort((a, b) => a.label.localeCompare(b.label))
    })
    return out
  }, [viewFilters, rows, t])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return servers.filter((s) => {
      const row = rows.get(s.id)
      if (maintFilter) {
        const inMaintenance = s.maintenance?.active === true
        if (maintFilter === 'active' ? !inMaintenance : inMaintenance) return false
      }
      for (const [id, wanted] of Object.entries(filters)) {
        if (wanted && keyOf(row?.filters[id]) !== wanted) return false
      }
      if (q) {
        // The searchable text is assembled by the server from the view's `search`.
        const hay = row ? row.search : `${s.name} ${s.hostname ?? ''}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [servers, rows, search, filters, maintFilter])

  async function doDelete(id: number) {
    try {
      await serverManagerApi.deleteServer(id)
      setConfirmId(null)
      await load()
    } catch (err) { setError(err) }
  }

  async function runListExport(id: string) {
    setExporting(id)
    try {
      const res = await serverManagerApi.exportList(id)
      downloadText(res.content, res.filename, res.content_type)
    } catch (err) { setError(err) } finally { setExporting('') }
  }

  return (
    <div style={pageStyle(1100)}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '1rem', marginBottom: '1rem', flexWrap: 'wrap' }}>
        <div>
          <h1 style={h1Style}>{pickText(view?.label, lang) || t('list.title', { defaultValue: 'Server Manager' })}</h1>
          <p style={{ margin: '0.25rem 0 0', fontSize: '0.8rem', color: 'var(--lx-text-muted)' }}>
            {t('list.subtitle', { defaultValue: '{{count}} servers · Manage and configure your servers.', count: filtered.length })}
          </p>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', flexShrink: 0, flexWrap: 'wrap', alignItems: 'center' }}>
          <Button label={t('common.refresh', { defaultValue: 'Refresh' })} icon="refresh" onClick={() => void load()} disabled={loading} />
          {catalog.exports.length > 0 && (
            <select className="lx-select" value={exporting} disabled={!!exporting} style={{ width: 'auto' }}
              onChange={(e) => { if (e.target.value) void runListExport(e.target.value) }}
              title={t('list.export', { defaultValue: 'Export the list' })}>
              <option value="">{t('list.export', { defaultValue: 'Export the list' })}</option>
              {catalog.exports.map((x) => <option key={x.id} value={x.id}>{x.label}{x.format ? ` (${x.format})` : ''}</option>)}
            </select>
          )}
          <Button label={t('list.addServer', { defaultValue: 'Server' })} icon="add" onClick={onCreate} variant="primary" disabled={!catalog.products.length} />
          <Button label={t('common.settings', { defaultValue: 'Settings' })} icon="settings" onClick={goSettings} />
        </div>
      </div>

      {error ? <div style={{ marginBottom: '1rem' }}><ErrorView error={error} /></div> : null}

      <StatsHeader stats={stats} catalog={catalog} servers={servers} />

      <div style={{ display: 'flex', gap: '0.6rem', flexWrap: 'wrap', marginBottom: '1rem' }}>
        <input className="lx-input" style={{ flex: '1 1 200px' }} value={search} onChange={(e) => setSearch(e.target.value)}
          placeholder={t('list.searchPlaceholder', { defaultValue: 'Search…' })} />
        {viewFilters.map((f) => (
          <select key={f.id} className="lx-select" style={{ flex: '0 0 170px' }} value={filters[f.id] ?? ''}
            onChange={(e) => setFilters((s) => ({ ...s, [f.id]: e.target.value }))}>
            <option value="">{t('list.filterAll', { defaultValue: '{{label}}: all', label: pickText(f.label, lang) || f.id })}</option>
            {(filterOptions[f.id] ?? []).map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
          </select>
        ))}
        <select className="lx-select" style={{ flex: '0 0 170px' }} value={maintFilter}
          onChange={(e) => setMaintFilter(e.target.value as '' | 'active' | 'none')}
          title={t('list.maintenanceFilter', { defaultValue: 'Maintenance filter' })}>
          <option value="">{t('list.maintenanceAll', { defaultValue: 'Maintenance: all' })}</option>
          <option value="active">{t('list.inMaintenance', { defaultValue: 'In maintenance' })}</option>
          <option value="none">{t('list.notInMaintenance', { defaultValue: 'Not in maintenance' })}</option>
        </select>
      </div>

      {loading && !data && <Spinner />}

      {data && filtered.length === 0 && (
        <Empty icon="dns" text={t('list.empty', { defaultValue: 'No servers found.' })}>
          {catalog.products.length > 0 && (
            <button className="lx-btn lx-btn--secondary lx-btn--sm" style={{ marginTop: 4 }} onClick={onCreate}>
              <span className="material-icons" style={{ fontSize: 16 }}>add</span>
              {t('list.createFirst', { defaultValue: 'Create first server' })}
            </button>
          )}
        </Empty>
      )}

      {filtered.length > 0 && (
        <div className="lx-card" style={{ borderRadius: 'var(--lx-radius-md)', overflowX: 'auto' }}>
          <table className="lx-table">
            <thead>
              <tr>
                {view
                  ? columns.map((c) => <th key={c.id} style={c.width ? { width: c.width } : undefined}>{pickText(c.label, lang) || c.id}</th>)
                  : <>
                    <th>{t('list.colName', { defaultValue: 'Name' })}</th>
                    <th>{t('list.colStatus', { defaultValue: 'Status' })}</th>
                  </>}
                <th style={{ width: 150 }} aria-label={t('list.actions', { defaultValue: 'Actions' })} />
              </tr>
            </thead>
            <tbody>
              {filtered.map((s) => {
                const row = rows.get(s.id)
                return (
                  <tr key={s.id} onClick={() => onOpen(s)} style={{ cursor: 'pointer' }}>
                    {view
                      ? columns.map((c) => <td key={c.id}><Cell column={c} value={row?.cells[c.id]} catalog={catalog} /></td>)
                      : <>
                        <td><span style={{ fontWeight: 600, color: 'var(--lx-text)' }}>{s.name}</span></td>
                        <td><Cell column={{ id: 'status', widget: 'status' }} value={s.status} catalog={catalog} /></td>
                      </>}
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }} onClick={(e) => e.stopPropagation()}>
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.35rem', justifyContent: 'flex-end', flexWrap: 'wrap' }}>
                        <MaintenanceBadge server={s} />
                        <SyncIndicator server={s} />
                        {s.ci_id && (
                          <>
                            <a href={`/apps/lyndrix-plugin-entity_registry/registry?uuid=${encodeURIComponent(s.ci_id)}`}
                              onClick={deepLink(`/apps/lyndrix-plugin-entity_registry/registry?uuid=${encodeURIComponent(s.ci_id)}`)}
                              title={t('list.ciLink', { defaultValue: 'Open configuration item in the Entity Registry' })} style={{ color: 'var(--lx-accent)' }}>
                              <span className="material-icons" style={{ fontSize: 16 }}>fingerprint</span>
                            </a>
                            <a href={`/apps/lyndrix-plugin-itsm/itsm?new=incident&ci=${encodeURIComponent(s.ci_id)}`}
                              onClick={deepLink(`/apps/lyndrix-plugin-itsm/itsm?new=incident&ci=${encodeURIComponent(s.ci_id)}`)}
                              title={t('list.reportIncident', { defaultValue: 'Report an incident for this configuration item' })} style={{ color: 'var(--lx-accent)' }}>
                              <span className="material-icons" style={{ fontSize: 16 }}>support_agent</span>
                            </a>
                          </>
                        )}
                        {s.read_only ? (
                          <span className="material-icons" style={{ fontSize: 18, color: 'var(--lx-text-muted)' }}
                            title={t('list.readOnly', { defaultValue: 'Managed by {{source}} — read-only', source: s.source })}>lock</span>
                        ) : confirmId === s.id ? (
                          <span style={{ display: 'inline-flex', gap: '0.4rem' }}>
                            <Button label={t('common.delete', { defaultValue: 'Delete' })} variant="danger" onClick={() => void doDelete(s.id)} />
                            <Button label={t('common.cancel', { defaultValue: 'Cancel' })} onClick={() => setConfirmId(null)} />
                          </span>
                        ) : (
                          <button onClick={() => setConfirmId(s.id)} title={t('common.delete', { defaultValue: 'Delete' })}
                            aria-label={t('common.delete', { defaultValue: 'Delete' })} className="lx-icon-btn lx-icon-btn--danger">
                            <span className="material-icons" style={{ fontSize: 18 }}>delete_outline</span>
                          </button>
                        )}
                      </span>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

// ─── Root ───────────────────────────────────────────────────────────────────

type Screen =
  | { kind: 'list' }
  | { kind: 'pick' }
  | { kind: 'configure'; productId?: string; serverId?: number }
  | { kind: 'detail'; id: number }

function ServerManagerView() {
  const { t, i18n } = useTranslation('server_manager')
  const { catalog, error, reload } = useCatalog(i18n?.language || undefined)
  const [screen, setScreen] = useState<Screen>({ kind: 'list' })

  if (error) {
    return (
      <div style={pageStyle(900)}>
        <ErrorView error={error} action={<Button label={t('common.retry', { defaultValue: 'Retry' })} icon="refresh" onClick={reload} />} />
      </div>
    )
  }
  if (!catalog) return <Spinner />

  switch (screen.kind) {
    case 'pick':
      return (
        <ProductPicker catalog={catalog} onCancel={() => setScreen({ kind: 'list' })}
          onPick={(productId) => setScreen({ kind: 'configure', productId })} />
      )
    case 'configure':
      return (
        <Configurator
          key={`${screen.productId ?? ''}:${screen.serverId ?? ''}`}
          catalog={catalog}
          productId={screen.productId}
          serverId={screen.serverId}
          onSaved={(server) => setScreen({ kind: 'detail', id: server.id })}
          onCancel={() => setScreen(screen.serverId !== undefined ? { kind: 'detail', id: screen.serverId } : { kind: 'list' })}
        />
      )
    case 'detail':
      return (
        <ServerDetail key={screen.id} id={screen.id} catalog={catalog} onBack={() => setScreen({ kind: 'list' })}
          onEdit={(s) => setScreen({ kind: 'configure', serverId: s.id })} />
      )
    default:
      return (
        <ServerList catalog={catalog}
          onCreate={() => (catalog.products.length === 1
            ? setScreen({ kind: 'configure', productId: catalog.products[0].id })
            : setScreen({ kind: 'pick' }))}
          onOpen={(s) => setScreen({ kind: 'detail', id: s.id })} />
      )
  }
}

export default function PluginApp() {
  const [path, setPath] = useState(window.location.pathname)
  useEffect(() => {
    const onPop = () => setPath(window.location.pathname)
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])
  return path.replace(/\/+$/, '').endsWith('/settings') ? <SettingsView onBack={goBack} /> : <ServerManagerView />
}
