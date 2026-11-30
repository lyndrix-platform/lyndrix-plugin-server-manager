# Security and permission concept

## Code and operator content are separate

- The repository contains the engine, the UI and a **synthetic** demo catalog. Operator catalogs live
  outside the repository: as a release in the platform database, or in a git-ignored directory inside
  the plugin root. A test (`test_public_files_carry_no_operator_content`) guards the public tree.
- Evaluating a catalog needs no network. The engine package (`app/engine`) imports nothing but the
  standard library and PyYAML; a test enforces that.
- Source references (`provenance.source`, `sources`) are identifiers. They are never dereferenced,
  fetched or shown to users without the administrator permission.
- Operators can validate and test private catalogs locally (`python -m app.engine check|test`); nothing
  is sent anywhere.

## What a catalog can and cannot do

A catalog is data. It can describe rules, prices, forms and workflows — it cannot execute anything.

| Area | Guarantee |
|---|---|
| Expressions | A fixed operator table; no host-language code, no attribute access, no function definitions, no I/O, no network, no dynamic loading. The infix short form is parsed into the same operator nodes and never evaluated as code. |
| Resource use | Limits on expression depth and node count, collection size, string length, steps per evaluation and wall-clock time. Exceeding one ends the evaluation with a technical error — never with "passed". |
| Patterns | Only declared `formats`; patterns with nested unbounded repetition, back-references or look-around are rejected when the catalog is loaded. |
| YAML | Strict reader: no anchors/aliases/merge keys, duplicate keys are errors, size, depth and node count are capped. |
| Files | Manifest paths are relative and confined to the catalog directory; a directory catalog must lie inside the plugin root; uploaded releases are checked for path, type, count and size. |
| Workflow actions | Only the predefined actions `emit_event`, `export`, `notify`. A new external system needs a connector in code; configuring an existing one does not. |
| Exports | Declared formats (JSON, YAML, CSV) built from expressions; CSV cells that look like formulas are neutralised. |
| Secrets | A catalog has no place for secrets and no way to read any. Evidence is stored as a reference to the proof, not the proof. |

## Trusted context versus user input

An evaluation has two inputs that never mix:

- **User input** — `product`, `operation`, `values`, `confirmations`. Undeclared keys are rejected.
- **Trusted context** — evaluation date, lifecycle state, event dates, recorded approvals, evidence on
  file, group members and existing shared resources, the acting identity. The service builds it from
  the database; the request models forbid extra fields, so a caller cannot supply or override it.

A required approval can therefore not be simulated by sending a field, and "now" is one frozen value
per request.

## Permissions

| Permission | Grants |
|---|---|
| `api:read` | inventory, catalog overview, configurator (form, evaluate, choices), workflow view, history |
| `api:write` | save configurations, call transition / approval / evidence routes (the catalog role decides whether the action is allowed) |
| `server_manager:review`, `:approve`, `:order` | nothing by themselves — catalog roles map to them |
| `server_manager:ingest` | push servers as the source named like the calling account |
| `server_manager:admin` | activate, reload, check and re-home catalogs, catalog diagnostics and tests, confirm event dates by hand, act for any ingest source |

**Catalog roles** (`roles` section) are names used by workflows, approval types and exports. Each maps
to platform permissions or platform roles. A catalog can only refer to permissions the platform
administrator actually granted — it cannot create access. Because the mapping is evaluated per request
with the platform's own permission check, removing a permission takes effect immediately.

Rules that hold regardless of configuration:

- An approval that documents an **external** decision (`decision: external_evidence`) needs an evidence
  reference from whoever records it — an administrator included.
- The requester of a configuration cannot approve it (unless the approval type is an acknowledgement or
  explicitly allows self-approval).
- A configured server is changed through the configurator and its workflow only; the plain inventory
  update route refuses the workflow-owned fields.
- Export profiles and views run on data already reduced to what the caller may read.

## Data minimisation

- `GET /catalog` is a projection (products, environments, statuses, views). Rules, prices, parameters
  and provenance stay on the server; a client needs no catalog download to use a form.
- Field **classifications** (`classification` on a field, `classifications` in the manifest) remove
  field values from API responses, views and exports for identities without a matching role. A save by
  such an identity keeps the stored value.
- Logs contain codes, ids, counts and hashes — no catalog values and no configuration values. Catalog
  diagnostics are returned to administrators through the API instead of being logged.
- `GET /catalog/diagnostics` returns a support bundle with a declared scope (`contents`, `excluded`):
  identities, section counts, file hashes, diagnostic codes and a test summary — no content.

## Consistency and audit

- Every stored configuration has a `revision`. A save must name the revision it is based on; a
  transition or approval may name it. A mismatch is refused (`STALE_REVISION`).
- A transition re-evaluates the configuration against the active catalog and the current stored state
  immediately before it changes the state, and the write succeeds only if revision and state are still
  the ones that were evaluated.
- An approval stores the fingerprint of the field values it covers, the revision and the catalog hash.
  If a covered value changes, the approval is `stale`; after its validity it is `expired`.
- Catalog activation, configuration changes, transitions, approvals, evidence and exports are written
  to `server_manager_history` (who, when, what, revision, catalog hash — field names, never values).
- Catalog releases are immutable and addressed by content hash, so the catalog a configuration was
  checked with can be loaded again.
