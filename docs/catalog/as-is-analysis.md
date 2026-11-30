# Catalog module — as-is analysis

State analysed: `main` at release 1.5.0. This document compares the existing catalog module with the
requirement set "fully catalog-driven server configurator (YAML only)". The requirement chapters are
referenced as **A1–A17** (general requirements) and **B1–B12** (corrections to the existing module and
detail requirements); the sixteen concrete corrections of B1 are **FIX-01 … FIX-16**.

All examples in this document are synthetic.

## 1. What exists today

| Area | Implementation | Remarks |
|---|---|---|
| Catalog files | Five fixed files (`hardware`, `environments`, `profiles`, `products`, `settings`) in one directory, `.yml`/`.yaml`/`.json` | File name decides the meaning. No manifest, no schema version check, no capability declaration. |
| Loader | `CatalogLoader` in `app/model/catalog.py` — lazy per-file parse, cached per accessor | A file that fails to parse becomes `{}` and only logs. `reload()` drops every cache; the next reader re-parses file by file, so a broken edit yields a half-new, half-empty catalog. |
| Validation of the catalog itself | None | No structural check, no reference check, duplicate YAML keys are silently merged by PyYAML, duplicate ids overwrite each other in the index. |
| Rule engine | `ConstraintEngine` — 15 named rule types, one Python method each | A new business rule needs a new method plus an entry in the dispatch table. |
| Legacy expressions | `combination_rules[].rule` — Python-syntax boolean, evaluated by a hardened AST walker (`safe_eval_bool`) | Sound sandbox (allowlist, size caps). Any evaluation error is treated as "rule not violated". |
| Product model | `server_products[]` with service classes, OS variants/versions, `resources.vcpu_ram_matrix`, allow-lists per component | Product = orderable thing; no variants, no dimensions beyond OS/service class, no validity windows. |
| Data model of a server | Fixed columns + free-form `hardware_profile` JSON | Keys inside `hardware_profile` are neither declared nor validated; there is no revision counter. |
| Results | `[{rule_id, severity, message}]` | Only violations. "Not evaluated", "input missing", "needs approval" and "passed" are indistinguishable. |
| UI | React wizard (`src/ui/ServerWizard.tsx`, three fixed steps) and a NiceGUI configurator (`app/controller/configurator/`) | Layout, field set, units and some limits are code. Both read the catalog projection from `GET /catalog`. |
| API | `POST /validate`, `POST /catalog/evaluate-combo`, `GET /catalog`, catalog reload / re-home | Saving a server (`POST/PATCH /servers`, ingest) never calls the engine. |
| Prices, workflows, approvals, exports, catalog tests | Not present | `order_workflow` / `requires_approval` on a stage are labels only. |
| Access control | `api:read`, `api:write`, custom `server_manager:ingest` and `server_manager:admin` | Catalog directory confined to the plugin root. |

## 2. Findings in the existing code (B1)

Each row was verified against the code and is covered by a regression test in the implementation.

| ID | Location | Observed behaviour | Consequence |
|---|---|---|---|
| FIX-01 | `ProductCatalog.get_allowed_ids` | Returns `None` for an unknown product, for a missing key **and** for an explicitly empty list | "Nothing allowed" cannot be expressed; a typo in the product id silently lifts every restriction. `HardwareCatalog._filtered_by_product` repeats the truthiness test. |
| FIX-02 | `ProductCatalog.__init__` (also `ProfileCatalog`, `HardwareCatalog`) | `_by_id` is a dict comprehension; with a duplicated id the last entry wins there while `get_all()` still lists both | List view and single access can return different definitions of the same product. |
| FIX-03 | `os_type_for_family` | First match in product order | Two products declaring the same family with different `os_type` resolve by file order. |
| FIX-04 | `ConstraintEngine.validate`, `ValidatePayload` | `os_type` (rule filter) and `os_family_id` (matrix key) are independent caller inputs | A caller can send `os_type: linux` with a Windows family and skip every Windows-only rule. |
| FIX-05 | `matrix_row_for_vcpu` | First row that matches | Overlapping exact/range rows are resolved by order; nothing reports the ambiguity. |
| FIX-06 | `allowed_vcpu_values` | `range(lo, hi + 1)` expanded into a set | A range such as `1 … 10^9` allocates gigabytes; the result also goes to the UI. |
| FIX-07 | `evaluate_combo` | `status: unknown` for: unknown product, product without matrix, missing OS, missing RAM | Four different situations share one status; `_rule_vcpu_ram_matrix` then returns "no issue". |
| FIX-08 | `ram_special_max_gb` | One number per product; anything between the standard maximum and that number is "special" for every OS/vCPU combination | A single exception limit opens every combination of the product. |
| FIX-09 | `ConstraintEngine._eval` | Unknown `type` → `[]` | A misspelled rule type disables the rule without any trace. |
| FIX-10 | `_issue`, `validate_hardware` | `rule["id"]` is read when a violation is reported | A rule without `id` works until it fires, then raises `KeyError` (HTTP 500). The shipped example product contains such a rule. |
| FIX-11 | `validate` | Profile rules honour `applies_to_types` and `applies_to_os`; product rules only `applies_to_types`; `os_storage_limit` re-checks the OS itself and treats an unknown OS differently from the generic filter | The same rule behaves differently depending on where it is declared. |
| FIX-12 | `_rule_cores_ram_ratio`, `_rule_vcpu_ram_ratio`, `get_vcpu_ram_range` | A value above the last tier falls out of the loop → no issue / range `(0, 999999)` | Values outside all tiers pass unchecked. |
| FIX-13 | `_rule_storage_count_limit` | Counts entries for `physical`, distinct product ids otherwise | The counted quantity is decided by the server type, not by the rule. |
| FIX-14 | `_rule_storage_count_limit`, `_storage_total_gb`, `_ram_total_gb` | Entries without `disk_id` are dropped from the distinct count; unknown item ids contribute size 0 | Invalid references vanish from counts and sums instead of being reported. |
| FIX-15 | every `*_minimum` / `*_maximum` handler, `os_storage_limit` | `if actual and max_gb and actual > max_gb` | A limit of `0` and an unset limit are the same; a value of `0` is never checked. |
| FIX-16 | all catalog getters | Return the cached dicts (or shallow `list(...)`/`dict(...)` copies) | Any caller can mutate the active catalog for every later request. |

Further findings outside the FIX list:

- **Fail-open defaults.** Missing profile → `"edc"`; missing tier lists → hard-coded tile values; missing limits → large constants. These are product facts living in code (A1, A10).
- **Partial reload.** A failed parse of one file leaves the others active (A14).
- **No evaluation on write.** Stored servers are never evaluated; there is no record of the catalog state a configuration was checked against (A12, B10).
- **Rule without `id` in the shipped example** (`examples/products.yml`), see FIX-10.
- **`now()` is implicit.** No rule depends on time yet, but nothing provides a frozen evaluation date either (A7).
- **Float arithmetic** in size conversions and messages (A5.3).

## 3. Gap overview against the general requirements

| Chapter | Requirement (short) | Today | Gap |
|---|---|---|---|
| A1 | YAML-only extension within the supported feature classes | Only values inside the five files | Engine capabilities missing for everything listed below |
| A2 | Manifest, registered files, declared extension fields, strict validation | — | Complete |
| A3 | General rule language, uniform context, result states, limits | 15 handlers + legacy expressions | Complete; the handlers must become short forms of the general mechanism |
| A4 | Products, variants, combinable dimensions | Product with OS/service class | Dimensions, variants, compatibility, external references |
| A5 | Typed resources, scopes, units, topologies | Numbers in `hardware_profile` | Complete |
| A6 | Option relations, derivations, suggestions | — | Complete |
| A7 | Operations, lifecycle, time windows, frozen time | Status list | Complete |
| A8 | Prices | — | Complete |
| A9 | Service properties, protection, responsibilities | `service_classes` flags | Generic typed catalog objects |
| A10 | Metadata-driven UI | Fixed wizard | Form metadata + generic renderer |
| A11 | Workflows and approvals | Labels | Complete |
| A12 | Common evaluation service, result format, exports | `/validate` | Complete |
| A13 | Security, separation of code and operator content | Path confinement, safe expression walker | Classification filtering, no catalog content in logs, audit |
| A14 | Atomic activation, versions, existing configurations | Lazy reload | Complete |
| A15 | Catalog tests in YAML | — | Complete |
| A16 | Proof "YAML only" | — | Acceptance suite written without knowledge of the implementation |
| A17 | Deliverables (schemas, references, tools, docs) | Short usage docs | Complete |
| B2 | Discrete values, intervals, steps, tables, population rules | Tile lists, min/max | Domain model |
| B3 | Hard limit / recommendation / approvable exception / unclear basis | `severity` only | Separate outcome, severity and effect |
| B4 | Provenance and review status per value | — | Complete |
| B5 | Extended storage and performance properties | — | Via typed objects and fields |
| B6 | Service commitment, measurement, financial consequences as separate facts | — | Via typed objects |
| B7 | Multi-stage ordering, deadlines | — | Workflow engine |
| B8 | Event-relative periods | — | Time model |
| B9 | Internal decision vs. external evidence | — | Approval types |
| B10 | Consistency between check, save and approval | — | Revisions, fingerprints |
| B11 | Reusable rule templates on the same mechanism | — | Template expansion |
| B12 | Additional acceptance tests for the existing code | — | Test suite |

## 4. Constraints for the implementation

- The repository is public: operator catalogs stay outside (`catalog/` is git-ignored); every example,
  test and document uses invented products, names and numbers.
- Stored servers must survive the upgrade without manual work.
- Initially planned: keep the five-file catalogs loading in a compatibility mode. The owner decided
  against it after this analysis — the old format cannot express several of the required distinctions
  (see FIX-01, FIX-07, FIX-15), so 2.0 has one format and a [migration guide](migration.md).
- The plugin must still load on cores without newer `ctx` helpers and in cluster mode
  (idempotent DDL under the bootstrap advisory lock, no in-process state another instance needs).
- Blocking work (YAML parsing, evaluation, DB) stays off the event loop.
