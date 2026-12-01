// Typed client for the Server Manager REST API (router mounted by core at
// /api/plugins/lyndrix.plugin.server_manager/). Every shape below mirrors what
// the backend really sends (app/api.py, app/controller/configuration.py,
// app/engine/evaluate.py). The client holds no product knowledge: forms,
// choices, rules, prices and workflows are evaluated on the server.

const PLUGIN_ID = 'lyndrix.plugin.server_manager'
const TOKEN_KEY = 'lyndrix_token'
const REQUEST_TIMEOUT_MS = 30_000

// ─── Generic values ─────────────────────────────────────────────────────────

/** A plain JSON value as the engine serialises it (to_plain). */
export type Plain = unknown

/** A value the engine could not determine, e.g. `{"$state": "unknown"}`. */
export interface GapValue { $state: string; [key: string]: unknown }

/** A quantity; the magnitude is a number or a decimal string. */
export interface QuantityValue { value: number | string; unit: string }

export type Outcome = 'passed' | 'failed' | 'needs_input' | 'requires_approval' | 'unresolved' | 'not_applicable'
export type Severity = 'info' | 'warning' | 'error'
export type Completeness = 'complete' | 'incomplete' | 'unresolved' | 'error'

export interface CatalogIdentity {
  id: string
  version: string
  hash: string
  schema_version: number
  mode: string
}

export interface Diagnostic {
  code: string
  severity: string
  message?: string
  file?: string | null
  path?: string | null
  line?: number | null
}

export interface Suggestion {
  path: string
  message?: string
  value?: Plain
  add?: string
  remove?: string
}

export interface Reason {
  code: string
  message: string
  check?: string
  suggestions?: Suggestion[]
  blockers?: string[]
}

// ─── Servers ────────────────────────────────────────────────────────────────

export interface MaintenanceWindowSet {
  source: string
  inherited_from: string | null
  windows: Record<string, unknown>[]
  updated_at: string | null
}

export interface MaintenanceOverride {
  override_id: string
  source: string
  reason: string | null
  until: string | null
  started_at: string | null
  ended_at: string | null
  linger_minutes: number
  effective_until: string | null
  active: boolean
}

export interface MaintenanceInfo {
  active: boolean | null
  until: string | null
  source: 'window' | 'override' | null
  next_start: string | null
  note: string | null
  windows: MaintenanceWindowSet[]
  overrides: MaintenanceOverride[]
}

export interface EvaluationDigest {
  at?: string
  orderable?: boolean
  completeness?: Completeness
  fingerprint?: string
  variant?: string | null
  blockers?: number
  summary?: Record<string, number>
  approvals?: { type: string; status: string }[]
  price?: { completeness?: string | null; currency?: string | null; totals?: PriceTotal[] }
}

export interface ServerRecord {
  id: number
  name: string
  hostname: string | null
  environment_id: string
  server_type: string
  product_id: string | null
  status: string
  tags: string[]
  notes: string | null
  source: string | null
  external_id: string | null
  ci_id: string | null
  writeback: boolean
  read_only: boolean
  sync_state: 'pending' | 'failed' | null
  sync_error: string | null
  config: Record<string, Plain> | null
  revision: number
  catalog_version: string | null
  catalog_hash: string | null
  workflow_state: string | null
  workflow_entered_at: string | null
  lifecycle: Record<string, Plain>
  evaluation: EvaluationDigest | null
  created_by: string | null
  ordered_by: string | null
  ordered_at: string | null
  created_at: string | null
  updated_at: string | null
  maintenance?: MaintenanceInfo | null
  [key: string]: unknown
}

export interface ViewRow {
  id: number
  cells: Record<string, Plain>
  filters: Record<string, Plain>
  search: string
}

export interface ServerListResponse {
  servers: ServerRecord[]
  view: { view: string | null; rows: ViewRow[] }
}

export interface ServerStats {
  total: number
  by_env: Record<string, number>
  by_status: Record<string, number>
  by_type: Record<string, number>
}

// ─── Catalog overview ───────────────────────────────────────────────────────

/** Catalog text: a plain string or a map of locale → string (views are sent raw). */
export type CatalogText = string | Record<string, string> | null | undefined

export interface ProductSummary {
  id: string
  label: string
  description: string
  tags: string[]
  ui: { icon?: string; color?: string; order?: number; [key: string]: unknown }
  operations: string[]
  variants: { id: string; label: string }[]
  workflow: string | null
}

export interface ViewColumn {
  id: string
  label?: CatalogText
  widget?: 'text' | 'badge' | 'chips' | 'status' | 'mono'
  width?: string
  [key: string]: unknown
}

export interface ViewFilter { id: string; label?: CatalogText; [key: string]: unknown }

export interface CatalogView {
  id: string
  kind: 'list' | 'detail'
  label?: CatalogText
  columns?: ViewColumn[]
  filters?: ViewFilter[]
  [key: string]: unknown
}

export interface CatalogSource {
  kind?: string | null
  dir?: string
  hash?: string
  version?: string
}

export interface CatalogOverview {
  loaded: boolean
  source: CatalogSource
  catalog: CatalogIdentity | null
  warnings?: Diagnostic[]
  last_error?: Diagnostic[]
  previous_hash?: string | null
  products: ProductSummary[]
  environments: { id: string; label: string; group?: string | null; group_label?: string; icon?: string | null; color?: string | null }[]
  statuses: { id: string; label: string; color?: string; terminal?: boolean }[]
  operations: { id: string; label: string; from_states?: string[] }[]
  views: CatalogView[]
  exports: { id: string; label: string; format?: string }[]
  roles: string[]
  can_manage: boolean
}

// ─── Configurator ───────────────────────────────────────────────────────────

export interface CheckMessage {
  id: string
  outcome: Outcome
  severity: Severity
  effect: string
  code: string
  message: string
}

export interface Check extends CheckMessage {
  source: string
  paths: string[]
  scope?: string
  missing?: { path: string; reason: string }[]
  suggestions?: Suggestion[]
  details?: Record<string, Plain>
  approval?: { type: string; subject: string; [key: string]: unknown }
  exception?: string
  rule_id?: string
  index?: number
}

export interface Choice {
  id: string | number | boolean
  label: string
  description?: string
  icon?: string | null
  color?: string | null
  available: boolean
  reasons: Reason[]
  approval_required?: boolean
  // A list of input paths at the top level; nested item choices send a boolean.
  undetermined?: string[] | boolean
  included?: boolean
  [key: string]: unknown
}

export interface DomainInterval {
  min?: number | string | null
  max?: number | string | null
  min_inclusive?: boolean
  max_inclusive?: boolean
  step?: number | string | null
}

export interface Domain {
  values: Plain[]
  intervals: DomainInterval[]
  exceptions: string[]
  unit: string | null
}

export interface OptionGroup { id: string; label: string; select: string; options: string[] }

export interface FormField {
  id: string
  path: string
  type: string
  label: string
  help?: string
  widget: string
  span?: number | null
  unit?: string | null
  icon?: string | null
  placeholder?: string
  presets?: Plain[]
  classification?: string | null
  visible: boolean
  editable: boolean
  required: boolean
  messages: CheckMessage[]
  value?: Plain
  defaulted?: boolean
  domain?: Domain
  min_items?: number
  max_items?: number
  min_length?: number
  max_length?: number
  fields?: FormField[]
  item?: FormField
  choices?: Choice[]
  effective?: string[]
  groups?: OptionGroup[]
}

export interface FormGroup {
  id: string
  label?: string
  help?: string
  icon?: string | null
  columns: number
  visible: boolean
  fields: FormField[]
}

export interface FormStep {
  id: string
  label: string
  help?: string
  icon?: string | null
  visible: boolean
  groups: FormGroup[]
}

export interface Confirmation { id: string; message: string; required: boolean; confirmed?: boolean }

export interface NeedsInput { path: string; reason: string; checks: string[] }

export interface ApprovalNeed {
  type: string
  subject: string
  check: string
  fingerprint: string
  status: string
  label: string
  decision?: string | null
  roles: string[]
  evidence: string
  approval_id: number | null
  valid_until: string | null
  message: string
}

export interface DerivedChange {
  kind: 'value' | 'option_added' | 'option_removed' | 'option_replaced' | 'cleared' | string
  name?: string
  value?: Plain
  option?: string
  by?: string
  path?: string
  message?: string
  derivation?: string
  relevance?: string[]
}

export interface OrderItem {
  key: string
  sku?: string | null
  label: string
  quantity: Plain
  unit?: string | null
  scope: string
  status: string
  derivation?: string
  share_key?: Plain
  attrs?: Record<string, Plain>
  relevance?: string[]
}

export type Amount = number | string | null

export interface PriceLine {
  id: string
  label: string
  charge: string
  period: string | null
  scope?: string
  model?: string
  status: string
  amount: Amount
  quantity?: Plain
  billable_quantity?: Plain
  unit?: string
  unit_price?: Amount
  assumptions?: string[]
  reason?: string
}

export interface PriceAdjustment {
  id: string
  label: string
  kind: string
  charge: string
  period: string | null
  status: string
  amount: Amount
  base_amount?: Amount
  reason?: string
}

export interface PriceTotal { charge: string; period: string | null; amount: Amount; status: string }

export interface Price {
  price_list?: string | null
  currency?: string | null
  lines: PriceLine[]
  adjustments: PriceAdjustment[]
  totals: PriceTotal[]
  completeness: string
  unknown: { code: string; id?: string; message: string }[]
  assumptions: string[]
}

export interface Evaluation {
  catalog: CatalogIdentity
  revision: string
  product: string | null
  variant: string | null
  operation: string | null
  context: { evaluation_date?: string | null; lifecycle_state?: string | null; actor?: string | null }
  completeness: Completeness
  orderable: boolean
  blockers: string[]
  summary: Record<string, number>
  values: Record<string, Plain>
  defaults_applied: string[]
  field_states: Record<string, { visible?: boolean; editable?: boolean; required?: boolean; cleared?: boolean }>
  checks: Check[]
  errors: { source?: string; code: string; message: string; path?: string }[]
  needs_input: NeedsInput[]
  approvals: ApprovalNeed[]
  derived: {
    values: Record<string, Plain>
    options: { selected: string[]; effective: string[]; added: string[]; removed: string[] }
    changes: DerivedChange[]
    confirmations: Confirmation[]
  }
  items: OrderItem[]
  price: Price | null
  objects: Record<string, Record<string, Plain>[]>
  /** Export profile ids the selected operation declares as its outputs. */
  outputs?: string[]
  /** Lifecycle state the selected operation leads to. */
  target_state?: string | null
}

export interface ServerSummary {
  id: number
  name: string
  revision: number
  workflow_state: string | null
  catalog_hash: string | null
  catalog_version: string | null
  read_only: boolean
  status: string | null
}

export interface OperationOffer { id: string; label: string; available: boolean }

export interface FormResponse {
  form: string | null
  product?: string
  operation?: string | null
  steps: FormStep[]
  confirmations?: Confirmation[]
  result_sections?: string[]
  evaluation: Evaluation
  server?: ServerSummary | null
  operations?: OperationOffer[]
}

export interface ChoicesResponse {
  field: string
  catalog: CatalogIdentity
  choices: Choice[]
  domain?: Domain
  truncated?: boolean
  message?: string
}

/** What the configurator endpoints accept (extra keys are rejected). */
export interface ConfiguratorInput {
  product?: string
  operation?: string
  values?: Record<string, Plain>
  confirmations?: string[]
  server_id?: number
}

export interface SaveInput extends ConfiguratorInput { expected_revision?: number }

export interface SaveResponse { server: ServerRecord; evaluation: Evaluation }

export interface StoredEvaluation {
  evaluation: Evaluation
  comparison?: {
    available: boolean
    reason?: string
    from?: CatalogIdentity
    to?: CatalogIdentity
    differences?: { path: string; change: string; before?: Plain; after?: Plain }[]
    before?: { orderable: boolean; completeness: string }
    after?: { orderable: boolean; completeness: string }
  }
}

export interface NormalizeResponse {
  catalog: CatalogIdentity
  revision: string
  product: string | null
  values: Record<string, Plain>
  defaults_applied: string[]
  findings: Check[]
}

export interface DiffEntry { path: string; change: string; before?: Plain; after?: Plain }

export interface DiffResponse { server: ServerSummary; values: DiffEntry[]; evaluation: DiffEntry[] }

// ─── Workflow ───────────────────────────────────────────────────────────────

export interface Transition {
  id: string
  label: string
  to: string
  allowed: boolean
  reasons: Reason[]
  confirm: string | null
  recheck: boolean
}

export interface Deadline {
  id: string
  label: string
  starts_on: string
  status: 'not_started' | 'running' | 'paused' | 'overdue' | 'met' | 'missed' | 'unknown' | string
  reason?: string
  started_at?: string
  due_at?: string
  restarted_by?: string
}

export interface ApprovalView extends ApprovalNeed { can_decide: boolean; evidence_required: boolean }

export interface WorkflowView {
  server: ServerSummary
  workflow: string | null
  state: {
    id: string
    label: string
    entered_at: string | null
    expires_at: string | null
    editable: boolean
    final: boolean
    expired_from: string[] | string | null
  } | null
  states?: { id: string; label: string }[]
  evidence_names?: { name: string; label: string }[]
  transitions: Transition[]
  deadlines: Deadline[]
  approvals: ApprovalView[]
  evidence: Record<string, { reference: string; recorded_by: string; recorded_at: string }>
  events: Record<string, { at: string; confirmed: boolean }>
  evaluation: Pick<Evaluation, 'orderable' | 'completeness' | 'blockers' | 'revision' | 'catalog'>
  roles: string[]
  locked?: string[]
}

export interface TransitionResult {
  server: ServerRecord
  transition: string
  state: string
  outputs: { type: string; ok: boolean; name?: string; error?: string; export?: string; format?: string; filename?: string; content?: string }[]
}

export interface ApprovalRecord {
  id: number
  server_id: number
  type: string
  decision_kind: string
  subject: string
  fingerprint: string
  decision: string
  decided_by: string | null
  decided_role: string | null
  decided_at: string | null
  valid_until: string | null
  reason: string | null
  evidence: string | null
  config_revision: number | null
  catalog_hash: string | null
}

export interface ApprovalDecision {
  type: string
  subject?: string
  decision: 'granted' | 'rejected'
  reason?: string
  evidence?: string
  expected_revision?: number
}

export interface HistoryEntry {
  id: number
  server_id: number | null
  at: string | null
  actor: string | null
  action: string
  revision: number | null
  catalog_hash: string | null
  detail: Record<string, Plain>
}

export interface ExportResult {
  export: string
  format: string
  content_type: string
  filename: string
  content: string
  errors: { code?: string; message?: string }[]
}

// ─── Catalog administration ─────────────────────────────────────────────────

export interface TestReport {
  ok: boolean
  total: number
  passed: number
  failed: number
  results: { id: string; kind: string; ok: boolean; failures: string[]; description: string }[]
  catalog?: CatalogIdentity
}

export interface ImpactReport {
  checked: number
  changed: {
    server_id: number
    name: string
    before: { orderable: boolean; completeness: string }
    after: { orderable: boolean; completeness: string }
    differences: DiffEntry[]
  }[]
}

export interface CheckReport {
  valid: boolean
  catalog?: CatalogIdentity
  diagnostics: Diagnostic[]
  tests: TestReport | null
  impact: ImpactReport | null
  stored?: boolean
  activation?: Record<string, Plain>
}

export interface CatalogRelease {
  hash: string
  catalog_id: string
  version: string
  mode: string
  active: boolean
  note: string | null
  created_by: string | null
  created_at: string | null
  activated_at: string | null
  files: string[]
}

export interface ReleaseInput {
  files?: Record<string, string>
  directory?: string
  activate?: boolean
  note?: string
  run_tests?: boolean
}

export interface DiagnosticPackage {
  contents: string[]
  excluded: string[]
  [key: string]: unknown
}

// ─── Errors ─────────────────────────────────────────────────────────────────

/** A failed request with the structured parts of FastAPI's `detail`. */
export class ApiError extends Error {
  readonly status: number
  readonly code: string | null
  readonly reasons: Reason[]
  readonly diagnostics: Diagnostic[]
  /** The raw `detail` (object or string) for callers that need more fields. */
  readonly detail: unknown

  constructor(status: number, detail: unknown) {
    super(ApiError.describe(status, detail))
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    const obj = detail && typeof detail === 'object' && !Array.isArray(detail) ? (detail as Record<string, unknown>) : {}
    this.code = typeof obj.code === 'string' ? obj.code : null
    this.reasons = Array.isArray(obj.reasons) ? (obj.reasons as Reason[]) : []
    this.diagnostics = Array.isArray(obj.diagnostics) ? (obj.diagnostics as Diagnostic[]) : []
  }

  private static describe(status: number, detail: unknown): string {
    if (typeof detail === 'string' && detail) return detail
    if (Array.isArray(detail)) {
      // FastAPI validation errors: [{loc, msg, type}]
      const parts = detail.map((d) => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : JSON.stringify(d)))
      return parts.join('; ') || `HTTP ${status}`
    }
    if (detail && typeof detail === 'object') {
      const obj = detail as Record<string, unknown>
      if (typeof obj.message === 'string' && obj.message) return obj.message
      return JSON.stringify(detail)
    }
    return `HTTP ${status}`
  }
}

export function isApiError(err: unknown): err is ApiError {
  return err instanceof ApiError
}

export function isAbort(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError'
}

// ─── Fetch wrapper ──────────────────────────────────────────────────────────

// In-SPA navigation the shell's router picks up — avoids a full page reload that
// would cold-load the SPA before dynamic plugin routes register.
export function spaNavigate(path: string) {
  window.history.pushState({}, '', path)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

interface FetchOptions extends RequestInit { signal?: AbortSignal }

async function apiFetch<T>(path: string, init: FetchOptions = {}): Promise<T> {
  const token = localStorage.getItem(TOKEN_KEY)
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(init.headers as Record<string, string> | undefined),
  }

  // Bound every request so a hung backend cannot leave promises pending
  // forever; a caller's signal (stale configurator request) aborts as well.
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS)
  const outer = init.signal
  const forward = () => controller.abort()
  if (outer) {
    if (outer.aborted) controller.abort()
    else outer.addEventListener('abort', forward, { once: true })
  }
  let res: Response
  try {
    res = await fetch(path, { ...init, headers, signal: controller.signal })
  } finally {
    clearTimeout(timeout)
    outer?.removeEventListener('abort', forward)
  }

  if (res.status === 401) {
    localStorage.removeItem(TOKEN_KEY)
    spaNavigate('/login')
    throw new ApiError(401, 'Not authorised')
  }

  if (!res.ok) {
    let detail: unknown = null
    try {
      const body = (await res.json()) as { detail?: unknown }
      detail = body.detail ?? body
    } catch { /* not JSON */ }
    throw new ApiError(res.status, detail)
  }

  return res.json() as Promise<T>
}

function url(subpath: string, query?: Record<string, string | number | boolean | null | undefined>): string {
  const base = `/api/plugins/${PLUGIN_ID}/${subpath}`
  if (!query) return base
  const params = new URLSearchParams()
  Object.entries(query).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') params.set(k, String(v)) })
  const qs = params.toString()
  return qs ? `${base}?${qs}` : base
}

const get = <T>(subpath: string, query?: Record<string, string | number | boolean | null | undefined>, signal?: AbortSignal) =>
  apiFetch<T>(url(subpath, query), { signal })

const send = <T>(method: string, subpath: string, body?: unknown, query?: Record<string, string | undefined>, signal?: AbortSignal) =>
  apiFetch<T>(url(subpath, query), {
    method,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  })

const enc = encodeURIComponent

// ─── Server Manager surface ─────────────────────────────────────────────────

export const serverManagerApi = {
  // Servers
  listServers: (opts: { inMaintenance?: boolean } = {}) =>
    get<ServerListResponse>('servers', { in_maintenance: opts.inMaintenance }),
  getServer: (id: number) => get<{ server: ServerRecord }>(`servers/${id}`),
  deleteServer: (id: number) => send<{ ok: boolean }>('DELETE', `servers/${id}`),
  stats: () => get<ServerStats>('stats'),

  // Catalog
  getCatalog: (locale?: string) => get<CatalogOverview>('catalog', { locale }),
  reloadCatalog: () => send<CatalogOverview>('POST', 'catalog/reload'),
  setCatalogPath: (path: string | null) => send<CatalogOverview>('POST', 'catalog/path', { path }),
  checkCatalog: (input: ReleaseInput) => send<CheckReport>('POST', 'catalog/check', input),
  runCatalogTests: () => get<TestReport>('catalog/tests'),
  catalogDiagnostics: () => get<DiagnosticPackage>('catalog/diagnostics'),
  catalogHistory: () => get<{ history: HistoryEntry[] }>('catalog/history'),
  listReleases: () => get<{ releases: CatalogRelease[] }>('catalog/releases'),
  storeRelease: (input: ReleaseInput) => send<CheckReport>('POST', 'catalog/releases', input),
  activateRelease: (hash: string) => send<CatalogOverview>('POST', `catalog/releases/${enc(hash)}/activate`),
  deactivateReleases: () => send<CatalogOverview>('POST', 'catalog/releases/deactivate'),

  // Configurator (read only — nothing is stored)
  form: (input: ConfiguratorInput, locale?: string, signal?: AbortSignal) =>
    send<FormResponse>('POST', 'configurator/form', input, { locale }, signal),
  evaluate: (input: ConfiguratorInput, locale?: string, signal?: AbortSignal) =>
    send<Evaluation>('POST', 'configurator/evaluate', input, { locale }, signal),
  choices: (fieldId: string, input: ConfiguratorInput, locale?: string, signal?: AbortSignal) =>
    send<ChoicesResponse>('POST', `configurator/choices/${enc(fieldId)}`, input, { locale }, signal),
  normalize: (input: ConfiguratorInput) => send<NormalizeResponse>('POST', 'configurator/normalize', input),
  diff: (input: ConfiguratorInput) => send<DiffResponse>('POST', 'configurator/diff', input),

  // Configurations
  createConfiguration: (input: SaveInput) => send<SaveResponse>('POST', 'configurations', input),
  updateConfiguration: (id: number, input: SaveInput) => send<SaveResponse>('PUT', `configurations/${id}`, input),
  storedEvaluation: (id: number, against?: string) =>
    get<StoredEvaluation>(`configurations/${id}/evaluation`, { against }),

  // Workflow, approvals, evidence, history
  workflow: (id: number, locale?: string) => get<WorkflowView>(`configurations/${id}/workflow`, { locale }),
  transition: (id: number, transitionId: string, claimed: { revision?: number; catalog_hash?: string }) =>
    send<TransitionResult>('POST', `configurations/${id}/transitions/${enc(transitionId)}`, claimed),
  listApprovals: (id: number) => get<{ approvals: ApprovalRecord[] }>(`configurations/${id}/approvals`),
  decideApproval: (id: number, input: ApprovalDecision) =>
    send<{ approval: ApprovalRecord; workflow: WorkflowView }>('POST', `configurations/${id}/approvals`, input),
  revokeApproval: (id: number, approvalId: number) =>
    send<WorkflowView>('DELETE', `configurations/${id}/approvals/${approvalId}`),
  addEvidence: (id: number, name: string, reference: string) =>
    send<WorkflowView>('POST', `configurations/${id}/evidence`, { name, reference }),
  history: (id: number) => get<{ history: HistoryEntry[] }>(`configurations/${id}/history`),

  // Exports
  exportServer: (id: number, exportId: string) => get<ExportResult>(`configurations/${id}/exports/${enc(exportId)}`),
  exportList: (exportId: string) => get<ExportResult>(`exports/${enc(exportId)}`),
}
