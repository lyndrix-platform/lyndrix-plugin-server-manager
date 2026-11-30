// Catalog administration: status, diagnostics, directory, dry-run check with
// tests and impact preview, test runs, releases. Controls that need the
// server_manager:admin permission are shown only when `can_manage` is true;
// the backend enforces it either way.
import React, { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ApiError, serverManagerApi } from './lib/api'
import type { CatalogOverview, CatalogRelease, CheckReport, Diagnostic, HistoryEntry, TestReport } from './lib/api'
import { downloadText, formatDateTime, shortHash } from './lib/format'
import { ErrorView } from './components/ErrorView'
import { Alert, Badge, Button, Card, IconButton, KeyValues, Spinner, ToneBadge, fieldLabel, h1Style, mutedText, pageStyle } from './components/ui'
import { HistoryTimeline } from './WorkflowPanel'
import { completenessTone } from './components/ReviewPanel'

function DiagnosticsTable({ items }: { items: Diagnostic[] }) {
  const { t } = useTranslation('server_manager')
  if (!items.length) return <div style={mutedText}>{t('settings.noDiagnostics', { defaultValue: 'No findings.' })}</div>
  return (
    <table className="lx-table" style={{ width: '100%', fontSize: '0.74rem' }}>
      <thead><tr>
        <th>{t('settings.colSeverity', { defaultValue: 'Severity' })}</th>
        <th>{t('settings.colCode', { defaultValue: 'Code' })}</th>
        <th>{t('settings.colMessage', { defaultValue: 'Message' })}</th>
        <th>{t('settings.colLocation', { defaultValue: 'Location' })}</th>
      </tr></thead>
      <tbody>
        {items.map((d, i) => (
          <tr key={i}>
            <td><ToneBadge tone={d.severity === 'error' ? 'error' : d.severity === 'warning' ? 'warning' : 'neutral'}>{d.severity}</ToneBadge></td>
            <td className="lx-mono">{d.code}</td>
            <td>{d.message ?? ''}</td>
            <td className="lx-mono" style={{ fontSize: '0.68rem' }}>{[d.file, d.line, d.path].filter((x) => x !== null && x !== undefined && x !== '').join(' · ')}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function TestResults({ report }: { report: TestReport }) {
  const { t } = useTranslation('server_manager')
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <ToneBadge tone={report.ok ? 'success' : 'error'}>{report.ok ? t('settings.testsPassed', { defaultValue: 'all passed' }) : t('settings.testsFailed', { defaultValue: 'failures' })}</ToneBadge>
        <span style={mutedText}>{t('settings.testCounts', { defaultValue: '{{passed}} of {{total}} passed', passed: report.passed, total: report.total })}</span>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 2, maxHeight: 320, overflow: 'auto' }}>
        {report.results.map((r) => (
          <div key={r.id} style={{ fontSize: '0.74rem', color: 'var(--lx-text)' }}>
            <span className="material-icons" style={{ fontSize: 14, verticalAlign: 'middle', color: r.ok ? 'var(--lx-state-up)' : 'var(--lx-state-down)' }}>{r.ok ? 'check' : 'close'}</span>
            {' '}<span className="lx-mono">{r.id}</span> <span style={mutedText}>({r.kind})</span> {r.description}
            {!r.ok && (
              <ul style={{ margin: '2px 0 4px', paddingLeft: '1.6rem', color: 'var(--lx-state-down)' }}>
                {r.failures.map((f, i) => <li key={i}>{f}</li>)}
              </ul>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}

function CheckResult({ report }: { report: CheckReport }) {
  const { t } = useTranslation('server_manager')
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <ToneBadge tone={report.valid ? 'success' : 'error'}>{report.valid ? t('settings.valid', { defaultValue: 'valid' }) : t('settings.invalid', { defaultValue: 'invalid' })}</ToneBadge>
        {report.catalog && <span style={mutedText}>{report.catalog.id} {report.catalog.version} · <span className="lx-mono">{shortHash(report.catalog.hash)}</span></span>}
        {report.stored !== undefined && <ToneBadge tone={report.stored ? 'success' : 'error'}>{report.stored ? t('settings.stored', { defaultValue: 'stored' }) : t('settings.notStored', { defaultValue: 'not stored' })}</ToneBadge>}
      </div>
      <DiagnosticsTable items={report.diagnostics ?? []} />
      {report.tests && <TestResults report={report.tests} />}
      {report.impact && (
        <div>
          <div style={fieldLabel}>{t('settings.impact', { defaultValue: 'Effect on {{checked}} stored configurations', checked: report.impact.checked })}</div>
          {report.impact.changed.length === 0
            ? <div style={mutedText}>{t('settings.noImpact', { defaultValue: 'No stored configuration would change.' })}</div>
            : (
              <table className="lx-table" style={{ width: '100%', fontSize: '0.74rem' }}>
                <tbody>
                  {report.impact.changed.map((c) => (
                    <tr key={c.server_id}>
                      <td style={{ fontWeight: 600 }}>{c.name}</td>
                      <td>
                        <ToneBadge tone={completenessTone(c.before.completeness)}>{c.before.completeness}</ToneBadge>
                        {' → '}
                        <ToneBadge tone={completenessTone(c.after.completeness)}>{c.after.completeness}</ToneBadge>
                      </td>
                      <td className="lx-mono" style={{ fontSize: '0.66rem' }}>{c.differences.slice(0, 6).map((d) => d.path).join(', ')}{c.differences.length > 6 ? ' …' : ''}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
        </div>
      )}
    </div>
  )
}

/** A 422 from a release store carries the check report in `detail`. */
function reportOf(err: unknown): CheckReport | null {
  if (err instanceof ApiError && err.detail && typeof err.detail === 'object' && 'valid' in (err.detail as object)) {
    return err.detail as CheckReport
  }
  return null
}

export default function SettingsView({ onBack }: { onBack: () => void }) {
  const { t, i18n } = useTranslation('server_manager')
  const locale = i18n?.language || undefined
  const [catalog, setCatalog] = useState<CatalogOverview | null>(null)
  const [releases, setReleases] = useState<CatalogRelease[]>([])
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [dir, setDir] = useState('')
  const [note, setNote] = useState('')
  const [activate, setActivate] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [check, setCheck] = useState<CheckReport | null>(null)
  const [tests, setTests] = useState<TestReport | null>(null)

  const loadAdmin = useCallback(async () => {
    const [rel, hist] = await Promise.allSettled([serverManagerApi.listReleases(), serverManagerApi.catalogHistory()])
    if (rel.status === 'fulfilled') setReleases(rel.value.releases)
    if (hist.status === 'fulfilled') setHistory(hist.value.history)
  }, [])

  const load = useCallback(async () => {
    try {
      const cat = await serverManagerApi.getCatalog(locale)
      setCatalog(cat)
      setDir(cat.source?.kind === 'directory' ? cat.source.dir ?? '' : '')
      if (cat.can_manage) await loadAdmin()
    } catch (err) { setError(err) }
  }, [locale, loadAdmin])

  useEffect(() => { void load() }, [load])

  async function run<T>(fn: () => Promise<T>, done?: (r: T) => string | null) {
    setBusy(true); setError(null); setNotice(null)
    try {
      const r = await fn()
      const msg = done?.(r)
      if (msg) setNotice(msg)
      return r
    } catch (err) {
      setError(err)
      return null
    } finally { setBusy(false) }
  }

  if (!catalog) {
    return <div style={pageStyle(900)}>{error ? <ErrorView error={error} /> : <Spinner />}</div>
  }

  const manage = catalog.can_manage
  const src = catalog.source ?? {}
  const refreshAll = async (cat?: CatalogOverview | null) => { if (cat && 'products' in cat) setCatalog(cat); else await load(); await loadAdmin() }

  return (
    <div style={pageStyle(900)}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', marginBottom: '1.25rem' }}>
        <IconButton icon="arrow_back" title={t('common.back', { defaultValue: 'Back' })} onClick={onBack} />
        <h1 style={h1Style}>{t('settings.title', { defaultValue: 'Server Manager — Settings' })}</h1>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem', marginBottom: '1rem' }}>
        <ErrorView error={error} />
        {reportOf(error) && <Card><CheckResult report={reportOf(error) as CheckReport} /></Card>}
        {notice && <Alert tone="success">{notice}</Alert>}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
        {/* Status */}
        <Card title={t('settings.status', { defaultValue: 'Active catalog' })} icon="inventory_2"
          actions={manage ? <Button label={t('settings.reloadCatalog', { defaultValue: 'Reload catalog' })} icon="refresh" disabled={busy}
            onClick={() => void run(() => serverManagerApi.reloadCatalog(), () => t('settings.reloaded', { defaultValue: 'Catalog reloaded.' })).then((c) => c && refreshAll(c))} /> : undefined}>
          {!catalog.loaded && <Alert tone="error">{t('settings.notLoaded', { defaultValue: 'No catalog is active.' })}</Alert>}
          <KeyValues rows={[
            [t('settings.catalogId', { defaultValue: 'Catalog' }), catalog.catalog ? `${catalog.catalog.id} · ${catalog.catalog.mode}` : '—'],
            [t('settings.version', { defaultValue: 'Version' }), catalog.catalog?.version ?? '—'],
            [t('settings.hash', { defaultValue: 'Content hash' }), <span className="lx-mono">{catalog.catalog?.hash ?? '—'}</span>],
            [t('settings.schema', { defaultValue: 'Schema version' }), String(catalog.catalog?.schema_version ?? '—')],
            [t('settings.source', { defaultValue: 'Source' }), (
              <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                <Badge color="var(--lx-accent-2)">{t(`settings.sourceKind.${src.kind ?? 'unknown'}`, { defaultValue: src.kind ?? '—' })}</Badge>
                {src.dir && <span className="lx-mono" style={{ fontSize: '0.72rem' }}>{src.dir}</span>}
              </span>
            )],
            ...(catalog.previous_hash ? [[t('settings.previous', { defaultValue: 'Previous' }), <span className="lx-mono">{shortHash(catalog.previous_hash)}</span>] as [React.ReactNode, React.ReactNode]] : []),
            [t('settings.products', { defaultValue: 'Products' }), catalog.products.map((p) => p.label).join(', ') || '—'],
          ]} />
          {src.kind === 'bundled' && (
            <Alert tone="warning">{t('settings.bundledFallback', { defaultValue: 'The configured directory contains no catalog — the bundled demo catalog is in use.' })}</Alert>
          )}
          {!manage && <div style={mutedText}>{t('settings.adminOnly', { defaultValue: 'Changing, checking or releasing the catalog requires the Server Manager administration permission.' })}</div>}
        </Card>

        {manage && (
          <>
            <Card title={t('settings.diagnostics', { defaultValue: 'Diagnostics' })} icon="report"
              actions={<Button label={t('settings.supportBundle', { defaultValue: 'Support bundle' })} icon="download" disabled={busy}
                onClick={() => void run(() => serverManagerApi.catalogDiagnostics()).then((p) => {
                  if (p) downloadText(JSON.stringify(p, null, 2), 'server-manager-diagnostics.json', 'application/json')
                })} />}>
              {(catalog.last_error ?? []).length > 0 && (
                <>
                  <div style={{ ...fieldLabel, color: 'var(--lx-state-down)' }}>{t('settings.lastError', { defaultValue: 'Last activation was rejected' })}</div>
                  <DiagnosticsTable items={catalog.last_error ?? []} />
                </>
              )}
              <div style={fieldLabel}>{t('settings.warnings', { defaultValue: 'Warnings of the active catalog' })}</div>
              <DiagnosticsTable items={catalog.warnings ?? []} />
            </Card>

            <Card title={t('settings.directory', { defaultValue: 'Catalog directory' })} icon="folder_open"
              help={t('settings.directoryHint', { defaultValue: 'Directory with catalog.yml and the catalog files, relative to the plugin or absolute inside it. Leave empty for the default directory. An active release takes precedence over the directory.' })}>
              <input className="lx-input" value={dir} onChange={(e) => setDir(e.target.value)} placeholder={t('settings.directoryPlaceholder', { defaultValue: 'default directory' })} />
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                <Button label={t('settings.applyPath', { defaultValue: 'Use directory' })} icon="save" variant="primary" disabled={busy}
                  onClick={() => void run(() => serverManagerApi.setCatalogPath(dir.trim() || null), () => t('settings.pathSet', { defaultValue: 'Catalog directory applied.' })).then((c) => c && refreshAll(c))} />
                <Button label={t('settings.check', { defaultValue: 'Check (dry run)' })} icon="rule" disabled={busy}
                  onClick={() => void run(() => serverManagerApi.checkCatalog({ directory: dir.trim() || undefined, run_tests: true })).then((r) => r && setCheck(r))} />
                <Button label={t('settings.runTests', { defaultValue: 'Run tests of the active catalog' })} icon="science" disabled={busy}
                  onClick={() => void run(() => serverManagerApi.runCatalogTests()).then((r) => r && setTests(r))} />
              </div>
              {check && <CheckResult report={check} />}
              {tests && <TestResults report={tests} />}
            </Card>

            <Card title={t('settings.releases', { defaultValue: 'Releases' })} icon="new_releases"
              help={t('settings.releasesHint', { defaultValue: 'A release is an immutable, validated catalog stored in the shared database; the active release is served by every instance.' })}
              actions={releases.some((r) => r.active) ? (
                <Button label={t('settings.deactivate', { defaultValue: 'Back to directory' })} icon="undo" disabled={busy}
                  onClick={() => void run(() => serverManagerApi.deactivateReleases(), () => t('settings.deactivated', { defaultValue: 'Releases deactivated — the directory catalog is served again.' })).then(() => refreshAll())} />
              ) : undefined}>
              {releases.length === 0
                ? <div style={mutedText}>{t('settings.noReleases', { defaultValue: 'No releases stored.' })}</div>
                : (
                  <table className="lx-table" style={{ width: '100%', fontSize: '0.74rem' }}>
                    <thead><tr>
                      <th>{t('settings.version', { defaultValue: 'Version' })}</th>
                      <th>{t('settings.hash', { defaultValue: 'Content hash' })}</th>
                      <th>{t('settings.created', { defaultValue: 'Created' })}</th>
                      <th>{t('settings.note', { defaultValue: 'Note' })}</th>
                      <th />
                    </tr></thead>
                    <tbody>
                      {releases.map((r) => (
                        <tr key={r.hash}>
                          <td>{r.catalog_id} {r.version} <span style={mutedText}>({r.mode})</span></td>
                          <td className="lx-mono" title={r.hash}>{shortHash(r.hash)}</td>
                          <td>{formatDateTime(r.created_at)} · {r.created_by ?? '—'}</td>
                          <td>{r.note ?? ''}</td>
                          <td style={{ textAlign: 'right' }}>
                            {r.active
                              ? <ToneBadge tone="success">{t('settings.activeRelease', { defaultValue: 'active' })}</ToneBadge>
                              : <Button label={t('settings.activate', { defaultValue: 'Activate' })} icon="play_arrow" disabled={busy}
                                  onClick={() => void run(() => serverManagerApi.activateRelease(r.hash), () => t('settings.activated', { defaultValue: 'Release activated.' })).then(() => refreshAll())} />}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, paddingTop: 6, borderTop: '1px solid var(--lx-border-soft)' }}>
                <div style={fieldLabel}>{t('settings.importRelease', { defaultValue: 'Import the directory above as a release' })}</div>
                <input className="lx-input" value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000}
                  placeholder={t('settings.notePlaceholder', { defaultValue: 'Release note (optional)' })} />
                <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', fontSize: '0.78rem', color: 'var(--lx-text)' }}>
                  <input type="checkbox" checked={activate} onChange={(e) => setActivate(e.target.checked)} />
                  {t('settings.activateNow', { defaultValue: 'Activate immediately' })}
                </label>
                <div>
                  <Button label={t('settings.storeRelease', { defaultValue: 'Validate, test and store' })} icon="upload" variant="primary" disabled={busy}
                    onClick={() => void run(() => serverManagerApi.storeRelease({
                      directory: dir.trim() || undefined, note: note.trim() || undefined, activate, run_tests: true,
                    }), () => t('settings.releaseStored', { defaultValue: 'Release stored.' })).then((r) => {
                      if (r) { setCheck(r); setNote(''); void refreshAll() }
                    })} />
                </div>
              </div>
            </Card>

            <HistoryTimeline entries={history} />
          </>
        )}
      </div>
    </div>
  )
}
