// Renders a failed request: message, reasons[] and diagnostics[] from `detail`.
import React from 'react'
import { useTranslation } from 'react-i18next'
import { ApiError } from '../lib/api'
import { Alert } from './ui'

export function errorText(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message) return err.message
  if (typeof err === 'string' && err) return err
  return fallback
}

export function ErrorView({ error, action }: { error: unknown; action?: React.ReactNode }) {
  const { t } = useTranslation('server_manager')
  if (!error) return null
  const api = error instanceof ApiError ? error : null
  const fields = api && api.detail && typeof api.detail === 'object' && Array.isArray((api.detail as { fields?: unknown }).fields)
    ? ((api.detail as { fields: unknown[] }).fields.map(String)) : []
  return (
    <Alert tone="error" action={action}>
      <div style={{ fontWeight: 600 }}>{errorText(error, t('common.failed', { defaultValue: 'The request failed.' }))}</div>
      {fields.length > 0 && (
        <div>{t('error.fields', { defaultValue: 'Fields: {{fields}}', fields: fields.join(', ') })}</div>
      )}
      {api && api.reasons.length > 0 && (
        <ul style={{ margin: '4px 0 0', paddingLeft: '1.1rem' }}>
          {api.reasons.map((r, i) => <li key={i}>{r.message} <span className="lx-mono" style={{ opacity: 0.7 }}>{r.code}</span></li>)}
        </ul>
      )}
      {api && api.diagnostics.length > 0 && (
        <ul style={{ margin: '4px 0 0', paddingLeft: '1.1rem' }}>
          {api.diagnostics.slice(0, 20).map((d, i) => (
            <li key={i}>
              <span className="lx-mono">{d.code}</span> {d.message}
              {d.file && <span className="lx-mono" style={{ opacity: 0.7 }}> — {d.file}{d.line ? `:${d.line}` : ''}{d.path ? ` (${d.path})` : ''}</span>}
            </li>
          ))}
          {api.diagnostics.length > 20 && <li>{t('error.more', { defaultValue: '… and {{count}} more', count: api.diagnostics.length - 20 })}</li>}
        </ul>
      )}
    </Alert>
  )
}
