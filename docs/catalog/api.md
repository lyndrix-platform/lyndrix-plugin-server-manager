# API

Everything a client does goes through one REST router, and every route calls the same engine as the UI,
the ingest paths and the YAML tests. This page lists every route, its permission, its request and
response, and its errors, and describes the central documents: the evaluation result, the resolved
form, choices and catalog releases.

Responses shown here were produced by calling the router against the demo catalog (with the test
client of the web framework, an in-memory database and a frozen clock of `2026-06-01T10:00:00`);
long documents are excerpts.

## Contents

- [Base path and permissions](#base-path-and-permissions)
- [Errors](#errors)
- [User input and trusted context](#user-input-and-trusted-context)
- [Routes](#routes)
- [Saving a configuration](#saving-a-configuration)
- [Optimistic locking](#optimistic-locking)
- [The evaluation result](#the-evaluation-result)
- [The resolved form](#the-resolved-form)
- [Choices](#choices)
- [Workflow, approvals, evidence](#workflow-approvals-evidence)
- [Classification](#classification)
- [Catalog releases](#catalog-releases)
- [Events on the platform bus](#events-on-the-platform-bus)

## Base path and permissions

Core mounts the router at

```
/api/plugins/lyndrix.plugin.server_manager
```

All paths below are relative to it. Every route needs an authenticated identity; the platform enforces
that before the plugin sees the request. On top of that each route requires one plugin permission:

| Short name | Permission | Held by |
|---|---|---|
| read | `plugin:lyndrix.plugin.server_manager:api:read` | read access (the platform's viewer role, or a global `api:read` grant) |
| write | `plugin:lyndrix.plugin.server_manager:api:write` | every ordinary user (the platform hands `api:write` to its user role with no opt-out) |
| ingest | `plugin:lyndrix.plugin.server_manager:server_manager:ingest` | accounts that push inventory as a source system |
| admin | `plugin:lyndrix.plugin.server_manager:server_manager:admin` | administrators; it also lifts [classification](#classification) filtering |

`write` therefore means "any ordinary user". What a user may do *with a workflow or an approval* is
decided by **catalog roles** inside the service, not by these four permissions: a catalog's `roles`
section maps each of its roles to platform permissions (`reviewer` → `…:server_manager:review`), and a
transition or decision is allowed only if the caller holds one of the catalog roles the catalog names
there. A catalog cannot create permissions; it can only name existing ones
([Catalog format: roles](catalog-format.md#roles)). Ingest has one more rule: the `source` of a pushed
record must be named like the calling account unless the caller holds `admin` (or is the system key).

A request without the permission is answered `403` by the platform.

## Errors

The service errors are mapped in one place:

| Status | Body (`detail`) | When |
|---|---|---|
| `400` | text | A value the service refuses: unknown product, a configuration without a valid name ("A server needs a name before it can be saved."), an evaluation that ended with technical errors on save, `configurator/diff` without a stored server, an unknown event id, an unacceptable catalog path or release file set, ingest payload problems. |
| `403` | text, or `{message, reasons}` | The platform's permission check (text), or a catalog-role refusal where the *only* reason is `ROLE_REQUIRED` / `SELF_APPROVAL` (object). |
| `404` | text | Unknown server, approval, export, release or ingest key. |
| `409` | `{message, code, …}`, `{message, reasons}`, or text | A conflict, see below. |
| `422` | `{message, diagnostics}`, `{message, code}`, or the framework's list | A catalog that is not valid (the diagnostics of [Catalog format](catalog-format.md#diagnostics)); an engine error outside an evaluation (for example an export whose expressions fail at run time: `{message: "unknown namespace or variable 'row' in '$row'", code: INVALID_REFERENCE}`, verified); a request body that does not match the schema (including unknown keys). |
| `503` | text | A route that needs the database while it is not ready: "Server Manager database not ready — retry shortly." |

**409 and its `detail.code`.** Verified:

| `detail.code` | Extra keys | Meaning | Raised by |
|---|---|---|---|
| `STALE_REVISION` | `current_revision` | The stored configuration changed since the caller read it. | `PUT /configurations/{id}` (also when `expected_revision` is missing), transitions with a `revision`, approval decisions with `expected_revision` |
| `NOT_EDITABLE` | `state` | The workflow state is `editable: false`. | `PUT /configurations/{id}` |
| `LOCKED_FIELDS` | `fields` | A saved value changed a field a transition locked. | `PUT /configurations/{id}` |

```json
{"detail": {"message": "The configuration was changed by someone else since it was loaded.",
            "code": "STALE_REVISION", "current_revision": 1}}
{"detail": {"message": "The configuration cannot be edited in the state 'review'.",
            "code": "NOT_EDITABLE", "state": "review"}}
{"detail": {"message": "Locked fields cannot be changed: os_family", "code": "LOCKED_FIELDS", "fields": ["os_family"]}}
```

Other `409` bodies have no `code`:

```json
{"detail": {"message": "'reserve' is not possible.",
            "reasons": [{"code": "NOT_ORDERABLE", "message": "The configuration is not orderable.",
                         "blockers": ["field:ram:domain"]},
                        {"code": "APPROVAL_PENDING", "message": "Open approvals: Capacity approval for oversize memory (not decided)"}]}}
{"detail": {"message": "'nope' is not available in the state 'review'.",
            "reasons": [{"code": "TRANSITION_NOT_AVAILABLE", "message": "Not available in this state."}]}}
{"detail": {"message": "'order' is not possible.",
            "reasons": [{"code": "EVIDENCE_REQUIRED", "message": "The evidence 'budget-release' is missing.",
                         "evidence": "budget-release"}]}}
{"detail": {"message": "The current configuration does not need this approval.",
            "reasons": [{"code": "APPROVAL_NOT_REQUIRED", "message": "No such open approval."}]}}
{"detail": "'h1' is managed by 'iac-orchestrator' and is read-only"}
```

`APPROVAL_PENDING` names each open approval by the label of its approval type (the type id when it has
no label) and its status in words: `not decided` (`none`), `outdated by a change` (`stale`), `expired`,
`rejected`, `revoked`. `TRANSITION_NOT_AVAILABLE` is also the answer for a transition that exists in the
current state but belongs to another operation (verified: `apply-change` in `review` during a `create`).

A refusal with several reasons is `409`; with only `ROLE_REQUIRED` (or `SELF_APPROVAL`) it is `403`:
`{"detail": {"message": "You cannot record this decision.", "reasons": [{"code": "ROLE_REQUIRED",
"message": "Needs one of the roles: capacity-manager."}]}}`.

`422` with diagnostics (from a release that does not load):

```json
{"detail": {"message": "The catalog was not stored.", "valid": false,
            "diagnostics": [{"code": "UNKNOWN_KEY", "severity": "error",
                             "message": "unknown key 'asert' (known keys: applies_to, …)",
                             "file": "rules.yml", "path": "derivations[6].asert", "line": 100}]}}
```

Known gap: the `configurator/*` routes that take a `server_id` do not check the database first; while
the database is not ready they answer `500` instead of `503`. Without `server_id` they need no database
and answer `200`.

## User input and trusted context

An evaluation has two inputs that never mix.

| | Contents | Source |
|---|---|---|
| **User input** | `product`, `operation`, `values`, `confirmations`, and the `server_id` of the stored configuration to start from | the request body |
| **Trusted context** | the evaluation date, the lifecycle state, event dates, evidence on file, the acting identity and its catalog roles, the approvals recorded so far, the other members of a group and the shared resources they own, the stored baseline (`existing`) | built by the service from stored data and the authenticated identity |

The request models of the configurator routes forbid extra keys. A body that tries to send a context
is refused before any rule runs (verified):

```
POST /configurator/evaluate   {"product": "virtual-server", "operation": "create", "values": {...},
                               "context": {"evaluation_date": "2000-01-01"}}
→ 422  {"detail": [{"type": "extra_forbidden", "loc": ["body", "context"], "msg": "Extra inputs are not permitted", ...}]}
```

and a key inside `values` that is not a declared field is not stored but reported
(`UNDECLARED_FIELD`). The context the service builds:

| `context` key | Value |
|---|---|
| `evaluation_date` | the current UTC time, to the second, fixed once per request |
| `lifecycle_state` | the record's lifecycle state (`none` for a draft that never started) |
| `operation` | the operation of the request |
| `events` | the stored event dates (`{event: {at, confirmed}}`) |
| `evidence` | `{name: true}` for the evidence references on file |
| `actor` | `{id, roles}` — the caller and the catalog roles the platform grants them |
| `approvals` | the recorded granted and rejected decisions of the configuration |
| `groups`, `shared_existing` | for fields with `group_key`: the other stored configurations with the same value (at most 2000 records are scanned) and the share keys of their items |

`existing` is the baseline stored with the configuration (`lifecycle.baseline`, written when a transition
enters a state that has a `lifecycle_state`). The engine itself accepts any context — the CLI and the
tests trust their request file — which is exactly why the REST layer builds it and never takes it.

## Routes

Request bodies are JSON. `Locale` below is the optional query parameter `locale` (at most 16
characters): it selects which text of a locale mapping is returned.

### Inventory

| Method and path | Permission | Request | Response |
|---|---|---|---|
| `GET /servers` | read | query `in_maintenance` (boolean, optional) | `{servers: [server], view: {view, rows: [{id, cells, colors, filters, search}]}}`. Classified fields are removed from each `config` / `hardware_profile`. `view` is the first list view of the catalog, evaluated per record. |
| `GET /servers/{server_id}` | read | | `{server, view}`; `view` is the catalog's first `detail` view evaluated for this record (`{view, sections: [{id, label, icon, rows: [{label, value}]}]}`), or `null` if the catalog has none; `404` for an unknown id |
| `POST /servers` | write | `{name, environment_id, server_type, hostname?, product_id?, service_class_id?, os_type?, os_family_id?, os_version_id?, status?, hardware_profile?, tags?, notes?, ci_id? (36 characters)}` | `{server}`; `422` for a missing required key; `400` for a refused value |
| `PATCH /servers/{server_id}` | write | any subset of the fields above (unknown keys ignored) | `{server}`; `404`; `409` for a record owned by a source system (read-only) |
| `DELETE /servers/{server_id}` | write | | `{ok: true}`; `404`; `409` for a read-only record |
| `GET /statuses` | read | | `{statuses: [id, …]}` — the catalog's status ids in catalog order |
| `GET /stats` | read | | `{total, by_env, by_status, by_type}` |
| `GET /maintenance/{ci_id}` | read | path `ci_id` (1–36 characters) | the maintenance read-model: `{ci_id, server_ids, active, until, source, next_start, note, windows, overrides}`; a CI nobody published for is `200` with empty lists |

A `server` is the record: `id, name, hostname, environment_id, server_type, product_id, service_class_id,
os_family_id, os_version_id, os_type, status, hardware_profile, tags, notes, source, external_id, ci_id,
writeback, read_only, sync_state, sync_error, config, config_schema, revision, catalog_version,
catalog_hash, workflow_state, workflow_entered_at, lifecycle, evaluation, created_by, ordered_by,
ordered_at, created_at, updated_at`. `config` holds the catalog-declared values (and equals
`hardware_profile` for configured servers), `revision` is the integer used for
[optimistic locking](#optimistic-locking), `evaluation` the summary of the last evaluation
(`{at, orderable, completeness, fingerprint, variant, blockers, summary, approvals, shared_keys,
price: {completeness, currency, totals}}`).

### Ingest

| Method and path | Permission | Request | Response |
|---|---|---|---|
| `PUT /servers/external/{source}/{external_id}` | ingest, and `source` = caller's account (or admin) | the server fields of `PATCH /servers`, plus `writeback?` (boolean). `name`, `environment_id`, `server_type` are required only when the record does not exist yet. | `{server, created}`; `403` for a foreign source |
| `DELETE /servers/external/{source}/{external_id}` | ingest (same source rule) | | `{ok: true}`; `404` |
| `POST /servers/import` | ingest | `{servers: [{source, external_id, …}]}`, at most 1000 | `{results: [{source, external_id, ok, created?, id?, error?}], created, updated, failed}` — each item is applied on its own; a foreign source or a refused item is reported in `results`, not as an error status |

Upsert key: `(source, external_id)`. A record with a `source` is read-only in the UI unless `writeback`
is `true`.

### Catalog

| Method and path | Permission | Request | Response |
|---|---|---|---|
| `GET /catalog` | read | `Locale` | The catalog overview, a projection for clients (below). |
| `POST /catalog/reload` | admin | | The overview with `can_manage: true`; re-reads the active source; `422` with diagnostics if the new state is invalid (the old one stays). Announces `catalog_changed` to every instance. |
| `POST /catalog/path` | admin | `{path}` (empty or `null` resets to the default directory) | The overview; `400` for a path outside the plugin root or a missing directory |
| `POST /catalog/check` | admin | `{files?: {path: text}, directory?, run_tests?: true}` | The dry-run report ([below](#the-dry-run-check)) |
| `GET /catalog/tests` | admin | | The test report of the active catalog (`{ok, total, passed, failed, results, catalog}`) |
| `GET /catalog/diagnostics` | admin | | A support bundle with a declared scope (below) |
| `GET /catalog/releases` | admin | | `{releases: [{hash, catalog_id, version, mode, active, note, created_by, created_at, activated_at, files}]}`, newest first, at most 50 |
| `POST /catalog/releases` | admin | `{files?, directory?, activate?: false, note?, run_tests?: true}` | The report with `stored: true` (and `activation` when activated); `422` `{message: "The catalog was not stored.", …report}` otherwise |
| `POST /catalog/releases/{content_hash}/activate` | admin | path (8–64 characters) | The catalog status; `404` for an unknown release; `422` if it no longer loads |
| `POST /catalog/releases/deactivate` | admin | | The catalog status after falling back to the directory / bundled catalog; stored releases are kept |
| `GET /catalog/history` | admin | | `{history: [entry]}` of catalog-level events, newest first, at most 200 |

**Overview (`GET /catalog`)** — deliberately not the catalog: rules, prices, provenance and parameters
stay on the server. Verified keys:

```
loaded, source, catalog, previous_hash, products, environments, statuses, operations, views, exports,
roles, can_manage                      (+ warnings, last_error for administrators)
```

| Key | Content |
|---|---|
| `loaded`, `source`, `catalog`, `previous_hash` | `source` is `{kind: directory\|bundled\|release …}`; non-administrators see only `kind`. `catalog` is `{id, version, hash, schema_version, mode}`. |
| `products` | One entry per non-abstract product: `{id, label, description, tags, ui, operations, variants: [{id, label}], workflow}`. |
| `environments` | `[{id, label, group, group_label, icon, color}]` |
| `statuses` | `[{id, label, color, terminal}]` |
| `operations` | `[{id, label, from_states}]` |
| `views` | The layout of every view: `{id, kind, label, columns: [{id, label, widget, width}], filters: [{id, label}], sections: [{id, label, icon}]}` — never the expressions. |
| `exports` | `[{id, label, format}]` — only those the caller may use. |
| `roles` | The catalog roles the caller holds (for the demo requester `["requester"]`). |
| `warnings`, `last_error` | Diagnostics of the active catalog and of the last rejected attempt (administrators only). |
| `can_manage` | Whether the caller holds `admin`. |

**Support bundle (`GET /catalog/diagnostics`)** lists exactly what it contains
(`contents`: engine, catalog identity, source, section item counts, file names with content hashes,
diagnostics, test summary) and what it leaves out (`excluded`: catalog values, rules and prices;
provenance and source references; stored configurations; user names), so it can be checked before it is
shared.

### Configurator

These routes read only: a draft does not exist until it is saved.

| Method and path | Permission | Request | Response |
|---|---|---|---|
| `POST /configurator/form` | read | `Configurator body`, `Locale` | [The resolved form](#the-resolved-form) |
| `POST /configurator/evaluate` | read | `Configurator body`, `Locale` | [The evaluation result](#the-evaluation-result) |
| `POST /configurator/normalize` | read | `Configurator body` | `{catalog, revision, product, values, defaults_applied, findings}` — the typed, canonical values and the structural findings (type, format, unit, required) without rules and prices |
| `POST /configurator/diff` | read | `Configurator body` with a `server_id` | `{server, values: [change], evaluation: [change]}` — what the given input changes compared with the stored configuration; a `change` is `{path, change: added\|removed\|changed, before?, after?}`; `400` without `server_id` |
| `POST /configurator/choices/{field_id}` | read | `Configurator body`, `Locale`; `field_id` 1–96 characters | [Choices](#choices) |

**Configurator body** (extra keys are refused with `422`):

| Key | Type | Meaning |
|---|---|---|
| `product` | text ≤ 96 | The product id. |
| `operation` | text ≤ 96 | The operation id. Omitted with a `server_id`: the stored operation of the server — or, once that operation is finished, the first operation its lifecycle state allows ([below](#saving-a-configuration)). Omitted without one: the first operation that may start from the state `none`. |
| `values` | mapping | The user's input. With a `server_id`, a given `values` **replaces** the stored configuration for this call; omitted, the stored one is used. |
| `confirmations` | list of text, ≤ 100 | Acknowledged derivation ids. |
| `server_id` | integer | Start from a stored configuration (its lifecycle, baseline, events, approvals). `404` if unknown. |

### Configurations

| Method and path | Permission | Request | Response |
|---|---|---|---|
| `POST /configurations` | write | Configurator body (without `expected_revision`) | `{server, evaluation}` — creates a record |
| `PUT /configurations/{server_id}` | write | Configurator body + `expected_revision` (integer, **mandatory**) | `{server, evaluation}`; `409` `STALE_REVISION` / `NOT_EDITABLE` / `LOCKED_FIELDS` |
| `GET /configurations/{server_id}/evaluation` | read | query `against` (`stored` or a catalog hash, ≤ 64 characters) | `{evaluation, comparison?}` — the stored configuration against the active catalog; with `against` also the differences to the earlier catalog state (`comparison: {available: false, reason}` if that state is no longer stored) |
| `GET /configurations/{server_id}/workflow` | read | `Locale` | The [workflow view](#workflow-approvals-evidence) |
| `POST /configurations/{server_id}/transitions/{transition_id}` | write | `{revision?, catalog_hash?}` | `{server, transition, state, outputs}`; `404`/`409`/`403` |
| `GET /configurations/{server_id}/approvals` | read | | `{approvals: [record]}`, newest first (including revoked) |
| `POST /configurations/{server_id}/approvals` | write | `{type, subject?, decision?: granted\|rejected, reason?, evidence?, expected_revision?}` | `{approval, workflow}` |
| `DELETE /configurations/{server_id}/approvals/{approval_id}` | write | | The workflow view; the decision becomes `revoked` |
| `POST /configurations/{server_id}/evidence` | write | `{name, reference}` (`reference` 1–500 characters) | The workflow view |
| `POST /configurations/{server_id}/events` | **admin** | `{event, at}` (`at` an ISO date or datetime) | The workflow view; records the *confirmed* date of an event by hand; `400` for an unknown event |
| `GET /configurations/{server_id}/history` | read | | `{history: [entry]}`, newest first, at most 200 |
| `GET /configurations/{server_id}/exports/{export_id}` | read | | The rendered export (below); `403` if the caller lacks the export's catalog role; `404` |
| `GET /exports/{export_id}` | read | | A list export over every stored record the caller may read; same shape |

An export answer is `{export, format, content_type, filename, content, errors}`; `content` is the text of the
CSV, JSON or YAML document and `errors` the engine errors of the rendering:

```json
{"export": "order-sheet", "format": "csv", "content_type": "text/csv", "filename": "order-sheet.csv",
 "content": "server,sku,position,quantity,unit,scope\np-web-01,NB-CPU,vCPU,4,vcpu,instance\np-web-01,NB-RAM,Memory,16,GiB,instance\np-web-01,NB-STO,Storage,240,GiB,instance\n",
 "errors": []}
```

An export whose profile lists `roles` is `403` (`ROLE_REQUIRED`) for a caller holding none of them
(verified: a plain requester got `{"message": "You may not use this export.", "reasons": [{"code":
"ROLE_REQUIRED", "message": "Missing role."}]}`, the order desk got the sheet).

A history entry is `{id, server_id, at, actor, action, revision, catalog_hash, detail}`. Actions
include `created`, `configuration_changed`, `transition`, `approval_granted`, `approval_rejected`,
`approval_revoked`, `evidence_recorded`, `event_confirmed`, `exported`; catalog-level entries (with
`server_id: null`) `catalog_stored`, `catalog_activated`, `catalog_releases_deactivated` and list
exports. Details name fields and ids, never field values.

## Saving a configuration

`POST /configurations` and `PUT /configurations/{id}` evaluate, then store:

1. The request is evaluated like `configurator/evaluate`, with the stored context. **A draft may be
   incomplete** — the evaluation travels with the answer — but an evaluation that ended with technical
   errors is refused with `400`.
2. The values of fields the caller may not read ([classification](#classification)) are kept as stored,
   never blanked.
3. Fields with `bind` feed inventory columns: `name`, `hostname`, `environment_id`, `server_type`,
   `status` (only if it is one of the catalog's statuses), `notes`, `tags` (a list), `os_type`,
   `os_family_id`, `os_version_id`, `service_class_id`. A record needs a name: without a valid value
   in the `name`-bound field the answer is `400`. A new record's `status` is, for a product with a
   workflow, the catalog status marked `initial: true` (`planned` in the demo catalog) — a request is
   not in operation before its workflow says so — and otherwise the first catalog status
   ([Catalog format](catalog-format.md#statuses)); its `server_type` is the product's
   `attrs.server_type` or `server`.
4. `config` and `hardware_profile` receive the evaluated `values`; `catalog_version`, `catalog_hash` and
   the `evaluation` summary are stored with the record.
5. If the product has a workflow, a new record starts in its `initial` state. A `PUT` for an operation
   whose `from_states` allows the server's lifecycle state (for example `change` on a server in
   operation) while the workflow is not in its `initial` state restarts the workflow in `initial` and
   clears locks and evidence — and is allowed even in an `editable: false` state. Otherwise locks are
   enforced (`LOCKED_FIELDS`) and `editable: false` states refuse the save (`NOT_EDITABLE`).
   **Which operation a call without `operation` means:** the one stored with the server
   (`lifecycle.operation`), as long as it still has a step to take — a transition that leaves the
   current state and belongs to it (no `operations`, or `operations` naming it) — or the workflow is in
   its `initial` state. Once the stored operation is finished (a new server that went live, an applied
   change, a withdrawn decommissioning), the call means the first operation the server's lifecycle
   state allows. Verified: after `go-live` (workflow state `active`, no transition left for `create`)
   `POST /configurator/form {"server_id": 1}` answered `operation: change`, with `create` unavailable
   and `change` and `decommission` available in `operations`. This applies to every route that takes a
   `server_id` (form, evaluate, choices, the workflow view, saves).
6. `PUT` replaces the stored `values` with the ones given: send the whole configuration, not a patch.
   Only fields that are part of the configuration feed their `bind` column; a column whose field is
   absent keeps its value. When a call names no `values` (a `server_id` without `values`), the stored
   configuration is used, and a field with a `bind` that is missing from it is filled from its inventory
   column (records pushed by a source or migrated have those columns only).

Verified response of a first save (excerpts):

```json
{"server": {"id": 1, "name": "p-web-01", "environment_id": "nimbus:prod", "server_type": "server",
            "product_id": "virtual-server", "service_class_id": "silver", "os_family_id": "tux",
            "status": "planned", "revision": 1, "workflow_state": "draft",
            "lifecycle": {"operation": "create", "confirmations": []},
            "evaluation": {"at": "2026-06-01T10:00:00", "orderable": true, "completeness": "complete",
                           "fingerprint": "3273c67896b9dd634d7fc5fd037eaca1", "variant": "vs-standard",
                           "blockers": 0, "summary": {"not_applicable": 7, "passed": 16}, "approvals": [],
                           "shared_keys": [], "price": {"completeness": "complete", "currency": "NBC", "totals": [...]}},
            "…": "…"},
 "evaluation": { … the evaluation result … }}
```

Here `environment_id`, `service_class_id` and `os_family_id` came from the `bind` of three fields, and
`status: planned` is the catalog's `initial` status.

## Optimistic locking

A stored configuration has an integer **`revision`** (starting at 1). It increases with every successful
`PUT /configurations/{id}`; transitions, approvals, evidence and events do not change it.

- `PUT` requires `expected_revision` — the `revision` of the record the editor loaded. A missing or
  different value is `409` with `detail.code: STALE_REVISION` and `current_revision`; nothing is written.
  The write itself is conditional on the revision, so two simultaneous saves cannot both succeed: the
  second gets the same `409`.
- `POST …/transitions/{id}` accepts `revision`: what the caller looked at. A different value is `409`
  `STALE_REVISION`. `catalog_hash` guards against a catalog that changed in between: the transition is
  refused with the reason `STALE_CATALOG`. The service re-evaluates the configuration against the
  current catalog and revision immediately before it changes the state, and the state change is
  conditional on revision and state, so check and commit cannot refer to different states.
- `POST …/approvals` accepts `expected_revision` the same way.

Do not confuse it with the result's `revision`, a 32-character fingerprint of the *evaluated values*
(below): it identifies a configuration's content, `revision` of the record counts saves.

Verified sequence: `POST /configurations` → `revision: 1`; `PUT` without `expected_revision` → `409
STALE_REVISION (current_revision 1)`; `PUT` with `expected_revision: 5` → the same `409`; `PUT` with
`expected_revision: 1` and the full values → `200`, `revision: 2`.

## The evaluation result

`POST /configurator/evaluate`, the `evaluation` of a save, `GET …/evaluation` and the CLI's
`evaluate` all return this document. Every top-level key (verified against a live response):

| Key | Type | Content |
|---|---|---|
| `catalog` | object | `{id, version, hash, schema_version, mode}` of the catalog that produced it. |
| `revision` | text | A fingerprint (32 hex characters) of the product and the evaluated `values`. Equal revisions mean equal configurations. |
| `product`, `variant`, `operation` | text or `null` | The resolved product, the selected variant, the operation. |
| `context` | object | `{evaluation_date, lifecycle_state, actor}` — the parts of the trusted context worth echoing. |
| `completeness` | `complete` \| `incomplete` \| `unresolved` \| `error` | [Definition](rule-language.md#orderability). |
| `orderable` | boolean | Complete, no blockers, something passed. |
| `blockers` | list of check ids | The checks that stop the operation. |
| `summary` | object | Count of checks per outcome (`{"not_applicable": 7, "passed": 16}`). |
| `values` | object | The normalised values: typed, defaults applied, computed fields filled in, **missing keys omitted**, unavailable values as `{"$state": …}`, quantities as `{value, unit}`, non-integral decimals as strings. `values.options` is the user's *selection*. Fields of classifications the caller may not read are removed ([Classification](#classification)). |
| `defaults_applied` | list of paths | Fields that received their default. |
| `field_states` | object | Per field path (`name`, `disks[0].size`): `{visible, editable, required[, cleared]}`, as evaluated for these values. |
| `checks` | list | Every check ([keys](rule-language.md#codes-of-the-evaluation)): `id, source, outcome, severity, effect, code, message, paths, scope` and where applicable `missing, approval, suggestions, details, rule_id, index, window`. |
| `errors` | list | Technical errors `{source, code, message, path}` — separate from the checks. |
| `needs_input` | list | What the user still has to provide: `{path, reason, checks: [ids]}`, sorted by path. |
| `approvals` | list | Approvals the configuration needs: `{type, subject, check, fingerprint, status, label, decision, roles, evidence, approval_id, valid_until, message}`; `status` is `none`, `granted`, `expired`, `stale`, `rejected` or `recheck`. |
| `derived` | object | `{values, options, changes, confirmations}`: derived values by name; `options` `{selected, effective, added, removed}`; `changes` (what a derivation changed: `{kind: value\|option_added\|option_removed\|option_replaced\|cleared, …, relevance}`); `confirmations` `[{id, message, required, confirmed}]`. |
| `items` | list | Order positions: `{key, sku, label, quantity, unit, scope, derivation, status, attrs, relevance[, share_key]}`; `status` is `new`, `existing` or `unknown`. |
| `price` | object or `null` | [The price estimate](catalog-format.md#price_lists); `null` when no product was resolved (or the caller asked for no price). |
| `objects` | object | The product's objects by role (`{service_level: [{id, type, label, …data}]}`); an object assigned on a condition is present only while the condition holds (the demo catalog delivers the one service level of the chosen class). |
| `outputs` | list | Export ids the operation declares (`operations.exports`). |
| `target_state` | text or `null` | The lifecycle state the operation leads to (`operations.to_state`). |

Verified excerpt (the demo catalog, a silver virtual server):

```json
{"catalog": {"id": "nimbus-demo", "version": "2026.2", "hash": "…", "schema_version": 3, "mode": "demo"},
 "revision": "3273c67896b9dd634d7fc5fd037eaca1",
 "product": "virtual-server", "variant": "vs-standard", "operation": "create",
 "context": {"evaluation_date": "2026-06-01T10:00:00", "lifecycle_state": "none", "actor": "alice"},
 "completeness": "complete", "orderable": true, "blockers": [],
 "summary": {"not_applicable": 7, "passed": 16},
 "defaults_applied": ["encrypted"],
 "derived": {"options": {"selected": [], "effective": ["monitoring"], "added": ["monitoring"], "removed": []},
             "changes": [{"kind": "option_added", "option": "monitoring", "derivation": "derive-class-monitoring",
                          "relevance": ["service"]}, …], …},
 "items": [{"key": "compute", "sku": "NB-CPU", "label": "vCPU", "quantity": 4, "unit": "vcpu",
            "scope": "instance", "derivation": "derive-compute-items", "status": "new", "attrs": {}, "relevance": []}, …],
 "objects": {"service_level": [{"id": "sl-silver", "type": "service-level", "label": "Silver service level",
                                "monitored": true, "commitment": false, "availability_target": "99.5", …}]},
 "outputs": ["order-sheet", "configuration-document"], "target_state": "ordered"}
```

A check about a closed availability window (`OUTSIDE_WINDOW`) says when the window is open and carries
the period as data, so a client can show it without parsing the text. Verified (Bronze variant, evaluated
for 2027-07-01 with the engine):

```json
{"id": "availability:variant:new_order:sales-bronze", "source": "window", "outcome": "failed",
 "severity": "error", "effect": "block", "code": "OUTSIDE_WINDOW",
 "message": "Not available for 'new_order' on 2027-07-01: window 'sales-bronze' (Bronze phase-out) — it ran from 2025-01-01 until 2027-07-01 (end exclusive).",
 "paths": [], "scope": "order",
 "window": {"id": "sales-bronze", "from": "2025-01-01", "until": "2027-07-01", "until_inclusive": false}}
```

`window.from` / `window.until` are `null` for an open bound and for a bound that cannot be resolved (an
event without a confirmed date).

An evaluation never answers `4xx` because of the content of the configuration: bad input is a result
(`failed` checks), not an error. A client reads `orderable` and `blockers`, shows `checks` by `paths`,
and asks for `needs_input`.

## The resolved form

`POST /configurator/form` returns everything a client needs to draw the wizard and nothing it has to
decide: visibility, editability, requiredness and the availability of every choice are evaluated for
the current values. A client that renders this document contains no product logic.

| Key | Content |
|---|---|
| `form` | The form id (`auto` when the catalog has none for this product). |
| `product`, `operation` | As requested; without an `operation` in the request, the one the service chose ([Saving a configuration](#saving-a-configuration)). |
| `steps` | `[{id, label, help, icon, visible, groups: [{id, label, help, icon, columns, visible, fields: [field]}]}]` |
| `confirmations` | The form's confirmations whose condition holds, followed by the derivations' required confirmations: `[{id, message, required[, confirmed]}]`. |
| `result_sections` | Which sections of the result to show (`form.result.sections`, default `checks, derived, items, price, approvals`). |
| `evaluation` | The [evaluation result](#the-evaluation-result) the form was resolved with. |
| `server` | The stored record's summary `{id, name, revision, workflow_state, catalog_hash, catalog_version, read_only, status}`, or `null` for a draft. |
| `operations` | `[{id, available, label}]` — the product's operations and whether the lifecycle state allows each. |

A **field** entry (verified):

```json
{"id": "ram", "path": "ram", "type": "quantity", "label": "Memory", "help": "", "widget": "tiles",
 "span": null, "unit": "GiB", "icon": null, "placeholder": "", "presets": [2, 4, 8, 16, 32, 64, 128, 256],
 "classification": null, "visible": true, "editable": true, "required": true, "messages": [],
 "value": {"value": 16, "unit": "GiB"}, "defaulted": false,
 "domain": {"values": [], "intervals": [{"min": 2, "max": 256, "min_inclusive": true, "max_inclusive": true, "step": 2}],
            "exceptions": ["large-memory"], "unit": "GiB"},
 "choices": [{"id": 2, "label": "2", "available": false,
              "reasons": [{"code": "BELOW_MINIMUM", "message": "2 is below the minimum for this combination.",
                           "check": "vs-memory-matrix", "suggestions": []}],
              "approval_required": false, "undetermined": []}, …]}
```

| Field key | Meaning |
|---|---|
| `id`, `path` | Field name and its path in the input (`disks[].size` for a list entry's field). |
| `type`, `label`, `help`, `widget`, `span`, `unit`, `icon`, `placeholder`, `presets`, `classification` | From the field and the form entry; the form entry wins. `widget` falls back to the [type's default](catalog-format.md#widgets). |
| `visible`, `editable`, `required` | Evaluated now (field state combined with the form entry's `visible` / `editable`). Computed fields are never editable. |
| `messages` | The open checks (not `passed`, not `not_applicable`) that concern this path: `{id, outcome, severity, effect, code, message}`. A rule or derivation that only waits for input (`needs_input`) is attached to a field only if that field is among its missing inputs **and** has no `REQUIRED` message of its own: an empty required field says so once, not once per rule that reads it. The evaluation's `checks` and `needs_input` still list every open point. |
| `value`, `defaulted` | The current normalised value and whether it came from a default (top-level fields only). |
| `domain` | `{values, intervals, exceptions, unit}` with evaluated bounds. **Ranges stay ranges** — an interval is never expanded to a list. |
| `min_items`, `max_items`, `min_length`, `max_length` | If declared. |
| `fields` | For an `object` field: its nested field entries. |
| `item` | For a `list` / `set`: the entry's field description. |
| `choices` | For `enum`, `ref`, `boolean`, lists of those and fields with `presets`: the [choices](#choices). Nested fields get their candidates without verdicts (`available: true`). |

The pseudo field `options` is delivered with `type: set`, `value` (the selection), `effective` (the
effective option ids), `choices` (with `included`), and `groups: [{id, label, select, options}]`.

## Choices

`POST /configurator/choices/{field_id}` judges every candidate value of one field: each is put into a
trial evaluation of the current input, and the verdict says whether it can be chosen **and why not**.

```json
{"field": "service_class",
 "catalog": {"id": "nimbus-demo", "version": "2026.2", "hash": "…", "schema_version": 3, "mode": "demo"},
 "choices": [
   {"id": "bronze", "label": "Bronze", "icon": "looks_3",
    "description": "Best effort, business hours. No services included; no HA pair, no Reef.", "available": false,
    "reasons": [{"code": "INCOMPATIBLE_COMBINATION",
                 "message": "Reef Container OS needs platform monitoring and is offered from Silver upwards.",
                 "check": "compatibility:reef-needs-monitoring", "suggestions": []}],
    "approval_required": false, "undetermined": []},
   {"id": "silver", "label": "Silver", "icon": "looks_two",
    "description": "Extended hours, availability target. Includes monitoring.", "available": true,
    "reasons": [], "approval_required": false, "undetermined": []},
   {"id": "gold", "label": "Gold", "icon": "looks_one",
    "description": "24x7 with a committed availability. Includes monitoring, managed patching and (virtual) the basic backup; needs redundancy.",
    "available": true, "reasons": [], "approval_required": false, "undetermined": ["input.environment"]}]}
```

(Request: `{"product": "virtual-server", "operation": "create", "values": {"os_family": "reef"}}`.)
Gold stays available although the rule `vs-gold-needs-redundancy` fails for this input: the rule
declares `paths: [input.options, input.cluster]`, so it is a requirement on those fields, not on the
service class (see the rules below the table).

| Key | Meaning |
|---|---|
| `available` | No blocking `failed` check that counts against this choice (rules below) results from choosing it. |
| `reasons` | `[{code, message, check, suggestions}]` — the blocking failed checks that count against the choice. |
| `approval_required` | Choosing it needs an approval and nothing else stops it. Such a choice is `available: true`. |
| `undetermined` | Other input paths whose absence keeps the verdict open; `"*"` means the candidate itself is only conditionally selectable (a `source.where` that cannot be decided yet). |
| `included` | (options) The option is part of the product anyway. |
| `icon`, `color`, `group`, `group_label`, `data` | An enum or dimension value carries its `description`, `icon` and `color` where declared. Candidates of a `ref` field take them from the target where it has them: an environment's `icon`, `color`, `group`, `group_label`; an object's `data`, or another item's `attrs`. Verified: the environments of the demo catalog arrive with `icon: verified, color: red, group: campus, group_label: "Campus data centre"`, a storage tier with its `data`. |
| `domain` | At the top level, for a field with a `domain`: `{values, intervals, exceptions, unit}`. |
| `truncated`, `message` | More candidates than `limits.max_choices` (default 200): no verdicts; "use search or enter a value". |

Candidates: an `enum`'s values, a `ref`'s targets, `true`/`false` for a boolean, the item type of a
list, the product's options for `field_id: options`, otherwise the field's `presets` or `domain.values`.
For a field with no candidates (`disks`, a free integer without presets) `choices` is `[]`. For a list or
set field the trial adds the candidate to the current selection.

Which failed checks count against a choice:

1. Engine checks (field, option, compatibility, variant, …) count when their `paths` name the field.
2. Only the **rules** that read the field (in an expression or in `paths`) or a derived value are run in
   the trial. Such a rule, when it fails, counts if it declares no `paths`, or if its `paths` name the
   field. A rule that declares `paths` states what it is a requirement on; a field it merely reads
   stays free.
3. For a multi-select field (`options`, a `list` or a `set`) a check that fails **both with and without
   the candidate** is not a reason against it: a member of a selection is judged by what it adds.
   Verified: with `service_class: gold` and no option selected, `choices/options` reports all six
   options of the virtual server as available although `vs-gold-needs-redundancy` fails in every trial;
   with `service_class: bronze` and `backup-basic` selected it reports `ha-pair` unavailable
   (`OPTION_UNAVAILABLE`), `patch-service` (`OPTION_REQUIRES`: "Managed patching requires the option
   'Monitoring'."), `hardening` (`OPTION_COUPLED`) and `backup-extended` (`OPTION_EXCLUDES`, …).

## Workflow, approvals, evidence

`GET /configurations/{id}/workflow` (and the answers of approval, evidence and event routes) returns the
state of the order process:

| Key | Content |
|---|---|
| `server` | The record summary. |
| `workflow` | The workflow id, or `null` when the product has none (then `state` is `null` and `transitions`, `deadlines` are empty). |
| `state` | `{id, label, entered_at, expires_at, editable, final, expired_from}` — the current state with declared expiries applied (`expired_from` lists the states left by expiry). |
| `states` | `[{id, label}]` — every state of the workflow. |
| `evidence_names` | `[{name, label}]` — the evidence the transitions of the current operation ask for (`requires.evidence`), each once, with the label of the approval type of the same name (else the name). Lets a client offer the names instead of a free text. |
| `transitions` | Every transition that leaves the current state **and belongs to the current operation** (a transition with `operations` is listed only for those operations): `{id, label, to, allowed, reasons, confirm, recheck}`. `reasons` is `[{code, message[, blockers]}]` with the codes `ROLE_REQUIRED`, `NOT_ORDERABLE`, `EVALUATION_INCOMPLETE`, `APPROVAL_PENDING`, `EVIDENCE_REQUIRED`, `EVENT_REQUIRED`, `CONDITION_NOT_MET`, … |
| `deadlines` | `[{id, label, starts_on, status, started_at, due_at, …}]`; a deadline settled by its `ends_on` event has `status: met` or `missed` and `ended_at` ([Units and time](units-and-time.md#deadlines)). |
| `approvals` | The evaluation's approvals plus `can_decide` (would this caller be allowed to record a decision) and `evidence_required`. |
| `evidence` | `{name: {reference, recorded_by, recorded_at}}` |
| `events` | `{event: {at, confirmed}}` |
| `evaluation` | `{orderable, completeness, blockers, revision, catalog}` of the current evaluation. |
| `roles` | The catalog roles of the caller. |
| `locked` | The field paths locked by earlier transitions. |

Verified: for a new configuration in `draft` the caller (a requester) saw
`transitions: [{id: submit, allowed: true, …}, {id: cancel, allowed: true, …}]`, `state.id: draft`,
`deadlines: [{id: delivery, status: not_started, reason: "event 'order_confirmed' has not happened"},
{id: data-deletion, status: not_started, reason: "event 'decommission_confirmed' has not happened"}]`,
`evidence_names: [{name: budget-release, label: "Budget release by the cost centre owner"}]` and
`roles: ["requester"]`. After `order` the only transition was `go-live` and the delivery deadline was
`{status: running, started_at: "2026-06-01T10:00:00", due_at: "2026-06-15"}`; after `go-live` a week
later it was `{status: met, ended_at: "2026-06-08T09:00:00", …}`, `transitions` was empty (the `create`
path is finished) and `evidence_names` was `[]` (the view is then built for the next operation,
`change`).

**Transitions.** `POST …/transitions/{id}` performs a transition: the configuration is evaluated again,
the roles and requirements are checked, the state is written conditionally, `record_events` are stored,
`lock`ed paths are added, the status is updated when the target state has a `lifecycle_state` that is a
catalog status, and the transition's `actions` run. The answer is `{server, transition, state, outputs}`;
`outputs` has one entry per action (`{type: emit_event, name, ok}`, `{type: export, ok, export, format,
filename, content}`, `{type: notify, ok}`). A failing action is reported with `ok: false`; it never undoes
the transition. A transition that does not leave the current state, or that does not belong to the
configuration's operation, is `409` with `TRANSITION_NOT_AVAILABLE`; one that is not allowed `409` with its `reasons` (`403` when the only
reason is `ROLE_REQUIRED`).

**Approvals.** `POST …/approvals` records a decision for an approval the *current* configuration needs
(`type`, optionally the `subject`); otherwise `409` `APPROVAL_NOT_REQUIRED`. The caller needs a catalog
role of the approval type (`ROLE_REQUIRED`), may not approve their own request unless the type allows
it (`SELF_APPROVAL`), and needs an `evidence` reference when the type requires one
(`EVIDENCE_REQUIRED`). The decision is stored with the fingerprint of the covered values, the record's
revision and the catalog hash; `valid_until` is set from the type's `validity`. `decision: rejected` is
recorded likewise. When several decisions match, the best status wins — a later rejection does **not**
override a grant that is still valid (verified). `DELETE …/approvals/{id}` marks a decision `revoked`
(it then no longer counts); it needs a catalog role of the approval type, or `admin`. An approval record
is `{id, server_id, type, decision_kind, subject, fingerprint, decision, decided_by, decided_role,
decided_at, valid_until, reason, evidence, config_revision, catalog_hash}`.

**Evidence** is a reference to a proof held elsewhere (`name`, `reference`); the proof itself is never
stored. If `name` is also an approval type, the caller needs a role of that type.

## Classification

Fields can carry a `classification`, and the manifest's `classifications` maps a classification to the
catalog roles that may read it ([Catalog format](catalog-format.md#manifest)). For a caller without such
a role (and without `admin`) the service removes the field from

- `values` of every evaluation and of `configurator/normalize`,
- `config` and `hardware_profile` of every record (`GET /servers`, `GET /servers/{id}`, saves),
- the differences of `configurator/diff`,
- every export, **before any expression of the export runs** (so a profile cannot copy it; the profile's
  own `exclude_classifications` works the same way and `$exported` leaves the field out).

Verified with `classifications: {confidential: [reviewer]}` on the demo catalog and a stored
`cost_center` (classified `confidential`): the requester's save answer, `GET /servers/{id}` and
`…/evaluation` contained no `cost_center`; the reviewer's and the administrator's did; a requester's later
`PUT` that omitted the field kept the stored value.

A rule still evaluates the real values, so a check that judged a classified field could quote it in its
`message` or `details`. The filter therefore also redacts the *checks*: for a caller who may not read the
field, a check whose `paths` concern a classified field loses its `details` and `suggestions`, its
message becomes "A restricted field does not satisfy this check." (empty when the check passed), and the
field's entry in `field_states` is dropped. Verified with a rule that fails with the message
`Cost centre {input.cost_center} is blocked.` on `paths: [input.cost_center]`: the requester received
`{"outcome": "failed", "code": "CC_LEAK", "message": "A restricted field does not satisfy this check.",
"paths": ["input.cost_center"]}`, the reviewer the full message. The `code` and the `paths` stay visible.
A message of a check *without* such a path is not touched: do not put classified values into the messages
of rules that do not name the field in `paths`.

## Catalog releases

A catalog reaches the platform in one of three ways, and the plugin serves exactly one at a time:

1. the **active release** in the platform database (shared by every cluster instance),
2. else a **directory** inside the plugin root (default `catalog/`),
3. else the bundled demo catalog (`examples/`).

A release is a file set (`{relative path: text}`, at most 200 files, 8 MiB in total, only `.yml`, `.yaml`
and `.json`, no absolute path or `..`, and it must contain the manifest) stored by its **content hash**
and immutable. `POST /catalog/releases` validates it, runs its tests (unless `run_tests: false`),
stores it, and with `activate: true` makes it the catalog of every instance. `activate` on a stored
release validates again first: a release that no longer loads with this engine is never marked active.
A catalog is activated as a whole; if the new state is invalid, the previous one stays active and the
diagnostics are available to administrators. `deactivate` returns to directory or bundled catalog;
stored releases are kept.

Store a release (verified):

```
POST /catalog/releases  {"files": {"catalog.yml": "...", "…": "…"}, "note": "first", "activate": false}
→ 200  {"valid": true, "catalog": {…}, "diagnostics": […], "tests": {…}, "impact": null, "stored": true}
```

with `422 {"message": "The catalog was not stored.", "valid": false, "diagnostics": […]}` if the files do not
load or a test fails. A release list entry carries the file names, not the content.

### The dry-run check

`POST /catalog/check` validates a candidate, runs its tests and previews its effect on stored
configurations. **Nothing is stored or activated.** The body is the same as for a release (`files`, or
`directory` for a directory inside the plugin root; `run_tests` default `true`).

```json
{"valid": true, "catalog": {"id": "nimbus-demo", "version": "2026.2", "hash": "…", "schema_version": 3, "mode": "demo"},
 "diagnostics": [{"code": "UNRESOLVED_CONFLICT", "severity": "warning", "message": "2 contradicting candidates and no resolution — …", "file": "base.yml", "path": "parameters[3]", "line": 75}],
 "tests": {"ok": true, "total": 117, "passed": 117, "failed": 0, "results": […], "catalog": {…}},
 "impact": {"checked": 2, "changed": []}}
```

| Key | Content |
|---|---|
| `valid` | `false` when the files do not load; the answer is then `{valid: false, diagnostics, tests: null, impact: null}` (HTTP `200`). |
| `catalog` | Identity of the candidate. |
| `diagnostics` | Warnings (or all diagnostics when invalid). |
| `tests` | The test report, or `null` (`run_tests: false`, or no tests). The check **runs** the tests even when the manifest's `activation.run_tests` is on, and reports failures instead of refusing. |
| `impact` | Only when a catalog is active and the database is ready: for up to 200 stored configurations that have a product, the active and the candidate catalog evaluate the same request; `{checked, changed: [{server_id, name, before: {orderable, completeness}, after, differences: [≤ 50 of {path, change, before, after}]}]}`. |

A body without a manifest is `400` ("The release has no catalog.yml manifest.").

### Reload, path, history

`POST /catalog/reload` re-reads the active source; `POST /catalog/path` points the plugin at another
directory inside the plugin root (persisted in the plugin's Vault namespace; empty resets); both announce
`catalog_changed` to the other instances. `GET /catalog/history` lists the catalog-level audit entries
(`catalog_stored`, `catalog_activated`, `catalog_releases_deactivated`, list exports).

## Events on the platform bus

The plugin emits these topics (every one is declared in the manifest's `permissions.emit`; the payloads
below were recorded while the routes above ran):

| Topic | When | Payload |
|---|---|---|
| `server_manager:server_created` | a record is created (manually, by ingest or by `POST /configurations`) | the record |
| `server_manager:server_updated` | a record changes (also a failed write-back) | the record plus `changes: {field: {old, new}}` |
| `server_manager:server_deleted` | a record is deleted | the last known record |
| `server_manager:hardware_changed` | the hardware profile / configuration changes | `{server_id, server_name, action: created\|updated, old_profile, new_profile, environment_id, server_type}` |
| `server_manager:status_changed` | the status changes (also through a transition) | `{server_id, server_name, old_status, new_status}` |
| `server_manager:workflow_event` | a transition's `emit_event` action | `{name, transition, server_id, server_name, state, actor}` |
| `server_manager:workflow_notification` | a transition's `notify` action | `{server_id, server_name, transition, message}` |
| `server_manager:export_created` | a transition's `export` action | `{export, format, filename, content, server_id}` |
| `server_manager:catalog_changed` | a reload, a new path or a release activation (**cluster-bridged**; peers re-read the persisted source) | `{catalog_dir, action: reload\|path\|release}` |
| `server_manager:ingest_failed` | a pushed record over the bus was rejected | `{topic, source, external_id, error}` |
| `server_manager:writeback_requested` | a user edits a record whose source pushed `writeback: true` (local bus only) | `{action: update\|delete, source, external_id, server, changes}` |

The plugin consumes `server_manager:register_server`, `server_manager:deregister_server` and
`server_manager:writeback_failed` (push inventory in over the bus: idempotent upsert keyed by `(source,
external_id)`; the emitting plugin must list these topics in its own `permissions.emit`), the maintenance
topics of core API 1.13 (`maintenance:windows_published`, `maintenance:override_started`,
`maintenance:override_ended`; stored per CI and evaluated when read) and `plugin:settings_changed`.
Verified order of events for the demo workflow (create, update, submit, reserve, order, go-live,
reload): `server_created`, `hardware_changed` (created) · `server_updated`, `hardware_changed`
(updated) · submit and reserve emit nothing · order: `workflow_event` (`order_placed`),
`export_created` (`order-sheet`), `status_changed` (planned → ordered) · go-live: `workflow_notification`,
`status_changed` (ordered → active) · reload: `catalog_changed` (cluster-bridged, `action: reload`).
