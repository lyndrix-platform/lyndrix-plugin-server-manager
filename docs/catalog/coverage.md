# Requirement coverage

How each chapter of the requirement set is covered: where it is implemented, which tests show it, and
what is still open. **A** = general requirements, **B** = corrections and detail requirements,
**FIX** = the sixteen concrete corrections of B1.

Test references: `examples/tests/*.yml` are the catalog's own YAML tests (run by
`python -m app.engine test examples` and by `tests/test_catalog_reference.py`); the rest are pytest files
under `tests/`.

## A — general requirements

| Chapter | Implemented in | Shown by | Open |
|---|---|---|---|
| A1 Development goal: YAML only | whole engine; no product knowledge in `app/` or `src/ui/` | demo catalog and its tests, `test_catalog_reference.py::test_public_files_carry_no_operator_content` | the formal proof (A16) is open |
| A2.1 Manifest | `schema.MANIFEST`, `loader._read_manifest`, `_read_files` | `test_engine_loader.py`, `examples/tests/catalog.yml` | units, calendars and parameters are registered sections, not manifest keys |
| A2.2 Extensible data objects | `schema.FIELD`, `model.py` (types, required, default, domain, source, visibility, classification, checks, export), `ServerRecord.config` | `test_engine_evaluate.py`, `test_configurator_service.py` | — |
| A2.3 Strict validation | `spec.Obj` (unknown keys), `loader` (duplicate ids, references, cycles), `yamlio` (duplicate keys) | `examples/tests/catalog.yml`, `test_engine_loader.py` | — |
| A3.1–3.2 Rule language | `expr.py` (operator registry), `rules.RuleRunner` | `test_engine_expr.py`, `docs/catalog/operators.md` (generated, sync-tested) | — |
| A3.3 Uniform context | `evaluate._Run.build_runner`, `configuration._context` | `test_configurator_service.py::test_a_request_cannot_claim_trusted_context` | — |
| A3.4 Missing data | `values.Gap`, `rules.gap_outcome`, `_Run.assemble` (orderability) | `examples/tests/evaluation.yml` (`missing-inputs-are-not-valid`, `declared-unknown-is-unresolved`, …) | — |
| A3.5 Safety | `expr` limits and `Budget`, `check_pattern`, `yamlio` limits | `test_engine_expr.py`, `test_catalog_reference.py::test_engine_has_no_dependency_on_the_platform` | — |
| A4 Product model | `schema.PRODUCT`/`VARIANT`, `_Run.resolve_variant`, `check_compatibility`, `loader._expand_products` | `examples/tests/evaluation.yml` (bundles, variants, compatibility), `test_engine_evaluate.py` | reusable feature groups are expressed with abstract base products and dimensions, there is no separate section |
| A5 Resources | typed objects/lists (`types`), rule `scope`/`counts`, `values.Units`, `members`, shared items | `examples/tests/evaluation.yml` (disks, cluster, shared volume), `test_engine_time_units.py` | effects of a change on dependent objects are shown by re-evaluating the dependants, not pushed to them |
| A6 Options and derivations | `_Run.check_options`, `_Run.run_derivations`, rule `suggest`, `loader._check_derivations` | `examples/tests/evaluation.yml` (options, derived option, confirmation), `examples/tests/paths.yml` (what each service class includes and presupposes), `examples/tests/catalog.yml` (cycle) | — |
| A7 Lifecycle and time | `operations`, `windows`, `timecalc.py`, frozen `evaluation_date` | `examples/tests/evaluation.yml` (window edges, open-ended windows, event-relative), `examples/tests/paths.yml` (create, change and decommission of one server), `test_engine_time_units.py` | — |
| A8 Prices | `pricing.py` | `examples/tests/evaluation.yml` (graduated, volume, rounding, estimate, shared), `test_engine_pricing_workflow_export.py` | proration of a partial period is written as a quantity expression, there is no dedicated key; no invoicing (out of scope) |
| A9 Service properties | `types` + `objects`, product `objects` (also assigned on a condition, `{id, when}`), result `objects` | demo catalog (`service-level` per service class, `backup-policy`, `storage-tier`) | no measurement collection (out of scope) |
| A10 Metadata-driven UI | `Engine.form`, `Engine.choices`, `forms`/`views`, `src/ui/` | `test_configurator_service.py::test_form_is_resolved_on_the_server`, `examples/tests/evaluation.yml` and `examples/tests/paths.yml` (choices), `test_demo_catalog_paths.py` | UI not verified in a browser in this delivery (type-check and build only) |
| A11 Workflows and approvals | `workflow.py` (transitions per operation, deadlines), `configuration.run_transition` / `decide_approval`, `ApprovalRecord` | `examples/tests/process.yml`, `examples/tests/paths.yml` (life cycles), `test_configurator_service.py`, `test_configurator_api.py`, `test_demo_catalog_paths.py` | `notify` emits a bus event; delivery to users is left to a subscriber |
| A12 Evaluation service, result, exports | `evaluate.Engine`, `export.py`, `api.py` | `test_configurator_api.py`, `examples/tests/process.yml` (exports) | — |
| A13 Security | see [security](security.md) | `test_configurator_api.py`, `test_catalog_reference.py`, `test_engine_expr.py` | — |
| A14 Operation and versions | `model/catalog.CatalogStore`, releases, `check_catalog` (impact), `evaluate_stored`, `Engine.compare` | `test_configurator_service.py` (release, rejected reload, comparison) | no automatic converter for 1.x catalogs (decision: one format; guide in [migration](migration.md)) |
| A15 Catalog tests | `testing.py`, CLI | `examples/tests/*.yml`, `test_engine_cli.py` | — |
| A16 Proof "YAML only" | — | not delivered yet | **open:** the additional synthetic catalog suite written without knowledge of the implementation does not exist yet. An operator catalog with 12 products was converted to schema 3 outside this repository; that needed no change to the format, but it exposed engine defects that were then fixed in code (`test_field_findings.py`) |
| A17 Deliverables | `schemas/v3/`, `docs/catalog/*`, `examples/`, CLI, test runner | sync tests in `test_catalog_reference.py` | — |

## B — corrections and detail requirements

| Chapter | Implemented in | Shown by | Open |
|---|---|---|---|
| B1 Corrections (FIX-01…16) | see below | `test_acceptance_corrections.py` | — |
| B2 Discrete values, intervals, population | field `domain`, `tables`, `std.population`, example `atlas-population` | `examples/tests/evaluation.yml` (`discrete-values-are-not-a-range`, `memory-step`, `population-rule`) | — |
| B3 Limit / recommendation / exception / unclear basis | rule `kind` and `on_fail` (outcome, severity, effect independent), `unresolved` | `examples/tests/evaluation.yml` (`recommendation-does-not-block`, `targeted-exception-needs-approval`, `contradicting-parameter-stays-unresolved`) | — |
| B4 Provenance and review status | `schema.PROVENANCE`, parameter `candidates`/`resolution`, `rules.EngineServices.parameter` | demo catalog `base.yml`, `test_engine_evaluate.py` | provenance is stored and enforced (disputed/open → unresolved); there is no UI to browse it |
| B5 Storage and performance properties | typed `objects` (`storage-tier` in the demo), `lookup` | `examples/tests/evaluation.yml` (`vs-archive-not-bootable` via `disk-…` cases) | — |
| B6 Commitment, measurement, compensation separate | typed `objects` (`service-level` with six independent fields) | demo catalog `model.yml` | settlement of credits out of scope |
| B7 Multi-stage ordering, deadlines | `workflows` (states, `lock`, `expires`, `requires`, transition `operations`), `deadlines` (`starts_on`, `ends_on`) | `examples/tests/process.yml`, `examples/tests/paths.yml` | fields are not copied between phases (one record moves through the states); a missed deadline is reported (`overdue`, or `missed` once its `ends_on` event is confirmed late), no escalation action |
| B8 Event-relative periods | window bounds `{event, offset}`, `event_date`, `in_window` | `examples/tests/evaluation.yml` (`event-relative-*`, `unconfirmed-event-is-no-basis`) | — |
| B9 Internal decision vs external evidence | `approval_types.decision`, `workflow.check_grant` | `examples/tests/process.yml` (`external-evidence-cannot-be-replaced`), `test_configurator_service.py` | — |
| B10 Consistency of check, save, approval | `revision` + conditional updates, approval fingerprints, re-evaluation in `run_transition` | `test_acceptance_corrections.py` (14, 15), `test_configurator_service.py` | — |
| B11 Rule templates | `builtin/templates.yml` (`std.*`), `loader.expand_rule` | `test_engine_loader.py`, demo catalog | — |
| B12 Additional acceptance tests | — | `test_acceptance_corrections.py` (one test per row) | — |

## FIX-01 … FIX-16

The old accessors and handlers are removed; each correction is a property of the new engine.

| ID | Now | Test |
|---|---|---|
| FIX-01 | no domain = unrestricted, `values: []` = nothing, unknown product = `UNKNOWN_PRODUCT`, no product = `PRODUCT_REQUIRED` | acceptance 1, 2 |
| FIX-02 | `DUPLICATE_ID` before any index is built; one snapshot serves list and single access | acceptance 3 |
| FIX-03 | an OS family is one dimension value; duplicates are rejected | acceptance 4 |
| FIX-04 | one input field; inventory columns are derived (`bind`); extra keys rejected | acceptance 5 |
| FIX-05 | `AMBIGUOUS_TABLE` at load; `on_overlap: priority` needs distinct priorities | acceptance 6 |
| FIX-06 | ranges are intervals everywhere; choices are never enumerated from a range; table size capped | acceptance 13 |
| FIX-07 | `not_applicable` / `needs_input` / `UNKNOWN_PRODUCT` / `failed` | acceptance 2, 7, 10 |
| FIX-08 | `domain.exceptions[]` with its own `when` and approval | `examples/tests/evaluation.yml` (`exception-does-not-open-other-combinations`) |
| FIX-09 | unknown operator / template / key is a catalog error | acceptance 8 |
| FIX-10 | `MISSING_KEY` with file and line when the catalog is loaded | acceptance 9 |
| FIX-11 | one `applies_to` for global and product rules, derivations and price items | acceptance 10 |
| FIX-12 | `NO_MATCHING_ROW` | acceptance 7 |
| FIX-13 | the rule names the list or the distinct field it counts | acceptance 11, `distinct-count-rule` |
| FIX-14 | missing reference = `needs_input`, unknown reference = `INVALID_REFERENCE`; sums stay open | acceptance 11 |
| FIX-15 | missing key vs number; no truthiness tests | `test_engine_expr.py`, `test_engine_evaluate.py` |
| FIX-16 | immutable snapshot (`FrozenDict`, tuples); API hands out copies | acceptance 12 |

## Final acceptance condition

- No older call path remains: `/validate`, `/catalog/evaluate-combo`, the NiceGUI configurator and the
  hard-coded React wizard are removed. Saving through the configurator, workflow transitions, approvals,
  exports, the catalog tests and the CLI all use `Engine`.
- The plain inventory routes (`POST/PATCH /servers`, ingest) record facts reported by people or other
  systems and do not evaluate them. They cannot order anything, and for a server that is in a catalog
  workflow they refuse the workflow-owned fields.
- Examples, tests and documentation are synthetic (guarded by a test).
