# Rule language

Every check, derivation, price condition, form condition and export column of a catalog is written in
one declarative language. It is YAML data, not code: a fixed table of operators (generated in the
[Operator reference](operators.md)), no host language, no loops except over finite collections, no I/O.
The same evaluator serves the REST API, the UI, ingest, the CLI and the catalog's own tests.

This page covers the language itself: expression forms, namespaces, the four "no value" states, how an
undecidable assertion becomes an outcome, the anatomy of a rule, templates, and the limits. The
catalog sections that contain expressions are described in [Catalog format](catalog-format.md).

## Contents

- [Expression forms](#expression-forms)
- [Infix short form](#infix-short-form)
- [Namespaces](#namespaces)
- [Value states](#value-states)
- [Three-valued logic](#three-valued-logic)
- [Undecidable assertions](#undecidable-assertions)
- [Rule anatomy](#rule-anatomy)
- [Messages](#messages)
- [Outcome, severity and effect](#outcome-severity-and-effect)
- [Orderability](#orderability)
- [Technical errors](#technical-errors)
- [Templates](#templates)
- [Binders, definitions, parameters, tables](#binders-definitions-parameters-tables)
- [Safety limits](#safety-limits)
- [What is deliberately impossible](#what-is-deliberately-impossible)
- [Codes of the evaluation](#codes-of-the-evaluation)

## Expression forms

An expression is one of:

| Form | Example | Meaning |
|---|---|---|
| literal | `4`, `"text"`, `true`, `null` | The value itself. A plain string that does not start with `$` is a **string literal**. |
| reference | `$input.cpu.count`, `$disk.size`, `$input.disks[0]` | A value from a [namespace](#namespaces) or a bound variable. Path segments are separated by `.`; `[n]` or `.n` with a non-negative whole number is a list index. `$$` at the start of a string is a literal `$` (`"$$5"` is the text `$5`). |
| list | `[1, 2, {add: [1, 2]}]` | A list; every element is an expression. |
| operator mapping | `{le: [$input.ram, 64]}` | A mapping with **exactly one key**, the operator name. Its value is the operand(s). |
| infix | `{expr: "input.ram <= 64 and input.cpu in [1, 2]"}` | A short form that is parsed into the same operator tree ([below](#infix-short-form)). |

Operand shapes of an operator (the "Arguments" column of the [Operator reference](operators.md)):

| Shape | Written as | Example |
|---|---|---|
| list of operands | a list; a single non-list value counts as a one-element list | `{le: [$a, $b]}`, `{all: [x, y, z]}` |
| single operand | the operand itself | `{not: $input.flag}`, `{len: $input.disks}` |
| named arguments | a mapping of argument names | `{between: {value: $v, min: 1, max: 9}}`, `{if: {when: c, then: a, else: b}}` |
| flex | a single operand, **or** named arguments including `over` | `{count: $input.disks}`, `{count: {over: $input.disks, as: d, where: ...}}` |

The loader checks every expression: unknown operators (`UNKNOWN_OPERATOR`), wrong operand counts and
unknown argument names (`INVALID_ARGUMENT`), unknown namespaces or variables (`INVALID_REFERENCE`), a
mapping with more than one key (`INVALID_EXPRESSION`; wrap plain data in `{literal: ...}`).

Things that are easy to get wrong:

- **A bare string is not an expression.** `assert: "input.ram <= 4"` is a string literal, not a
  comparison; evaluating it as a condition fails with `TYPE_MISMATCH`. Write `assert: {expr: "input.ram <= 4"}`
  or `assert: {le: [$input.ram, 4]}`.
- **A mapping that is data needs `literal`.** `{literal: {k: "$not a reference"}}` yields the mapping
  unchanged; `{object: {x: $input.n}}` builds a mapping whose values are expressions.
- **Quantities and plain numbers do not mix.** With `ram` a quantity field, `{ge: [$input.ram, 8]}` is
  the technical error `UNIT_MISMATCH`. Compare `{ge: [$input.ram, {qty: [8, GiB]}]}` or
  `{ge: [{magnitude: {value: $input.ram, unit: GiB}}, 8]}`
  ([Units and time](units-and-time.md#quantity-arithmetic)).
- **A list has no fields.** `$input.disks.size` is an error (`INVALID_REFERENCE`, "use map/filter");
  an index beyond the end of a list is a *missing* value; negative indexes do not exist.
- `{literal: ...}`, `{object: ...}` and `{ref: "input.cpu"}` are ordinary operators; `{param: name}`,
  `{def: name}`, `{lookup: ...}`, `{table_lookup: ...}` reach catalog data ([below](#binders-definitions-parameters-tables)).

Verified by evaluating a derivation with `literal`, `$$`, `object`, `ref`, an index and `coalesce`:
`{literal: {k: "$not a reference"}}` gave `{"k": "$not a reference"}`, `"$$5"` gave `"$5"`,
`{object: {x: $input.n, y: [1, 2]}}` gave `{"x": 5, "y": [1, 2]}`, `$input.tags[0]` gave `"a"` and
`$input.tags[7]` gave an unavailable (*missing*) value.

## Infix short form

`{expr: "<text>"}` is an alternative notation for the operator tree. The text is parsed with the
grammar of Python expressions and translated; **nothing is ever executed as code**, and a construct
outside the table is `INVALID_EXPRESSION`. The text is limited to 600 characters, and the resulting tree
to the same node and depth limits as any other expression.

| Supported | Notes |
|---|---|
| numbers, `'text'` / `"text"`, `true` `false` `null` | Python's `True`, `False`, `None` are accepted too. A number with a fraction becomes an exact decimal. A text that starts with `$` stays a literal. |
| names and attribute paths: `input.ram`, `disk.size` | Same as `$input.ram`, `$disk.size`; no `$`. |
| subscripts with a constant: `input.disks[0]`, `input.map['k']` | A non-negative integer or a text. |
| `and`, `or`, `not` | `all`, `any`, `not` — three-valued ([below](#three-valued-logic)). |
| `+ - * / %` and unary `-`, `+` | `add`, `sub`, `mul`, `div`, `mod`, `neg`. |
| `== != < <= > >= in not in` | `eq`, `ne`, `lt`, `le`, `gt`, `ge`, `in`, `not_in`. A chain `1 <= x <= 8` becomes `all` of the pairs. |
| `a if cond else b` | `{if: {when, then, else}}`. |
| lists and tuples: `[1, 2, 3]` | A list. |
| calls `operator(arg, ...)` and `operator(name=value, ...)` | Any operator name. Positional arguments become the operand list; for single-operand and flex operators one argument is the operand. Keyword arguments become named arguments. Positional and keyword arguments cannot be mixed. |

Not supported (each is an `INVALID_EXPRESSION` or `UNKNOWN_OPERATOR`; every form in this table was tried):

| Not available | Instead |
|---|---|
| `as=` in a call (`map(over=x, as=d, value=d)`) | `as` is a keyword of the host grammar and cannot be written. Use the mapping form `{map: {over: $x, as: d, value: $d}}`, which also binds names. |
| calls of operators named like keywords: `def(...)`, `if(...)`, `in(...)` | `{def: name}`; `a if c else b`; `x in [...]`. |
| `**`, `//`, `is`, `is not`, bitwise operators such as `&`, argument unpacking (`f(*xs)`, `f(**kw)`) | use `mul`, `round`, `eq`, `all`. |
| method calls and attributes of values (`input.name.lower()`) | `{lower: $input.name}`. |
| `lambda`, comprehensions, f-strings, dict and set literals, slices (`x[0:1]`), negative subscripts (`x[-1]`) | — |

Verified (each form as the `assert` of a rule in its own catalog): `input.ram <= 4 * input.cpu and
input.cpu in [1, 2, 4]`, `1 <= input.cpu <= 8`, `not (input.cpu > 4)`, `input.cpu if input.ram > 1 else 0`,
`sum(input.disks) > 0`, `count(over=input.disks, where=true) > 0`, `len(input.disks) > 1 and input.disks[0] == 1`,
`between(value=input.ram, min=4, max=64)` load; `map(over=input.disks, as=d, value=d)` is
`INVALID_EXPRESSION … cannot parse … invalid syntax`; `input.name.lower() == 'a'` is `'Call' is not part
of the expression language`; `input.cpu ** 2 > 1` is `'BinOp' is not part of the expression language`;
`input.cpu is None` is `operator Is is not supported`; a text of more than 600 characters is `EXPR_TOO_LARGE`.
`input.m['k'] == 1` and `input.m.k == 1` are the same reference.

## Namespaces

A reference starts with a namespace (or with a variable bound by a binder, a `let` or a template
argument). An unknown first segment is `INVALID_REFERENCE` at load time.

| Namespace | Content | Who controls it |
|---|---|---|
| `input` | The configuration the user typed, after normalisation: typed values, defaults applied, computed fields filled in. `$input.options` is the **effective** option list. | **The user.** The only namespace a caller can influence. |
| `existing` | The stored baseline configuration (normalised) the request is compared with; absent when there is none. | Stored data (set by the service at a transition). |
| `derived` | Values set by derivations. | Catalog + engine. |
| `context` | Facts the engine is told about the situation: `evaluation_date`, `lifecycle_state`, `operation`, `events` (dates by event id), `evidence`, `actor`, `approvals`, `groups`, `shared_existing`, and in tests anything the test sets (such as `pricing_date`). | **Trusted system data.** Built by the service from the database; request bodies cannot carry it ([API](api.md#user-input-and-trusted-context)). |
| `product` | The product being evaluated (after inheritance): `$product.attrs.x`, `$product.fields`, ... | Catalog. |
| `variant` | The selected variant, or an empty mapping. | Catalog. |
| `catalog` | `{id, version, hash, schema_version, mode}` of the active catalog. | System. |
| `result`, `record`, `records`, `exported` | **Exports only**: the evaluation result, the stored record, the list of stored records, and the exportable field values by export name ([Exports](catalog-format.md#exports)). | System. |

Outside an export the last group is simply unavailable (a *missing* value).

Rule of thumb: everything except `input` is trusted system data. `input` is untrusted by definition —
a rule must not assume that a user-supplied value is consistent, and the engine rejects what does not
fit the declared field types before any rule sees it.

A few more names are bound locally:

| Name | Bound in | Value |
|---|---|---|
| `value` | field `checks`, and the `required`, `visible`, `editable` expressions of a field | the field's value |
| `item`, `item_index` | field checks of fields inside an object or a list entry | the enclosing object or list entry and its position |
| `args` | rules that come from a template | the template arguments |
| `<as>` and `<as>_index` | `for_each` and every binder (`as`, default `item`) | the current element and its 0-based position |
| names of a `let` | the rest of the rule | the computed value |
| `candidate` | `source.where` of a `ref` field | the item being offered |
| `row`, `row_index`, `<as>` | export rows and view cells | the current row |

## Value states

A catalog must tell apart four situations that a program would usually merge into "null":

| State | Meaning | How it arises in input | In results |
|---|---|---|---|
| **missing** | the key was never given | the key is absent (or `{"$state": "missing"}`) | the key is left out of `values` |
| **explicitly empty** | the user stated "nothing" | `null` | `null` |
| **unknown** | the user says it is not known (yet) | `{"$state": "unknown"}` | `{"$state": "unknown"}` |
| **not applicable** | the question does not apply | `{"$state": "not_applicable"}` | `{"$state": "not_applicable"}` |

A fifth state, **ambiguous**, is produced only by the engine: a parameter with contradicting
candidates, a table lookup that matches several rows, two derivations that disagree. It cannot be
written in input; `{"$state": "<anything else>"}` is a failed field check and the value becomes unknown.

```yaml
values:
  note: {$state: unknown}        # declared unknown
  other: null                    # explicitly empty
  # a key that is not written at all is missing
```

Inside expressions the first, third, fourth and fifth state travel as an *unavailable* value (a "gap");
an explicit `null` stays `null` until an operation needs an operand, and then it is an unavailable value
of the kind *empty*. The probes tell them apart. Verified with a one-field product and the six inputs:

| Input for `note` | `is_set` | `is_missing` | `is_empty` | `is_unknown` | `is_not_applicable` |
|---|---|---|---|---|---|
| (absent) | false | true | false | false | false |
| `null` | false | false | true | false | false |
| `""` | true | false | true | false | false |
| `{$state: unknown}` | false | false | false | true | false |
| `{$state: not_applicable}` | false | false | false | false | true |
| `"x"` | true | false | false | false | false |

Rules for unavailable values:

- An ordinary operator with an unavailable operand returns an unavailable value (`add`, `le`, `eq` ...).
  Several unavailable operands merge their kinds and paths.
- The probes `is_set`, `is_missing`, `is_empty`, `is_unknown`, `is_not_applicable` look *at* the state
  and always return true or false. `not`, `all`, `any`, `implies`, `if`, `coalesce` and the quantifiers
  decide as described below and in the [Operator reference](operators.md).
- `coalesce` returns the first operand that is available **and** not null.
- **A probe swallows the state.** `assert: {is_set: $input.ram}` on a missing `ram` is plainly *false*
  (a failed rule), not "needs input". Use a probe when "not given" is a real answer; compare the value
  itself (`{ge: [$input.ram, 4]}`) when "not given yet" should ask the user.
- `eq` of `null` with `null` is true, `eq` of `null` with a value is false (not unavailable);
  ordering comparisons with `null` are unavailable.

## Three-valued logic

`all` (and), `any` (or), `not`, `implies` and `if` use three-valued logic: a true/false decision
that is already forced by the decidable operands is made; otherwise the result is unavailable.
Computed with the evaluator (`T` true, `F` false, `U` unavailable):

| a | b | `all: [a, b]` | `any: [a, b]` | `implies: [a, b]` |
|---|---|---|---|---|
| T | T | true | true | true |
| T | F | false | true | false |
| T | U | **U** | true | **U** |
| F | T | false | true | true |
| F | F | false | false | true |
| F | U | **false** | **U** | true |
| U | T | **U** | true | true |
| U | F | **false** | **U** | **U** |
| U | U | **U** | **U** | **U** |

| a | `not: a` |
|---|---|
| T | false |
| F | true |
| U | **U** |

`all` is false as soon as one operand is false, whatever the others are; `any` is true as soon as one
operand is true. `all` and `any` evaluate operands in order and stop at the deciding one, so an error
in a later operand is not reached. An `if` whose `when` is unavailable is unavailable; a `null`
condition is an unavailable value of kind *empty*. Quantifiers (`every`, `some`, `none`, `exactly`) follow
the same principle: `every` is false if one element fails, true only if none is undecided, and an empty
list satisfies `every`.

## Undecidable assertions

When the `assert` of a rule (or any condition) evaluates to an unavailable value, the check is neither
passed nor failed. The outcome comes from the kinds and **paths** of the unavailable operands
(`rules.gap_outcome`):

| Order | Condition on the unavailable value | Outcome |
|---|---|---|
| 1 | every kind is *not applicable* | `not_applicable` |
| 2 | any kind is *unknown* or *ambiguous* | `unresolved` |
| 3 | a *missing* or *empty* kind whose path is not under `input` (`context.…`, `existing`, `derived.…`, `catalog.…`, `product.…`) | `unresolved` |
| 4 | otherwise (missing or empty **user input**) | `needs_input` |

In words: a gap in what the user typed is something the user can fix (`needs_input`); a gap in what the
catalog or the system should know, or an explicit "unknown", is something no input can fix
(`unresolved`).

Verified with eight rules (`ge: [<operand>, 4]`) and the input `{}` / `{ram: 8}`:

| Operand | Result for `{}` | Result for `{ram: 8}` |
|---|---|---|
| `$input.ram` | `needs_input` (`INPUT_REQUIRED`, missing `input.ram`) | `passed` |
| `$context.limit` | `unresolved` (`UNRESOLVED_BASIS`, missing `context.limit`) | `unresolved` |
| `$existing.ram` | `unresolved` (missing `existing`) | `unresolved` |
| `$derived.nothing` | `unresolved` | `unresolved` |
| `{param: open}` with two contradicting candidates | `unresolved` (ambiguous `catalog.parameters.open`) | `unresolved` |
| `{lookup: {section: units, id: nope, field: factor}}` | `unresolved` (missing `catalog.units.nope`) | `unresolved` |
| `$product.attrs.cap` (not defined) | `unresolved` (missing `product.attrs`) | `unresolved` |
| `{is_set: $input.ram}` | `failed` (the probe returned false) | `passed` |

and, for a single rule `ge: [$input.ram, 4]` over the values of `ram`:

| `ram` | absent | `null` | `{$state: unknown}` | `{$state: not_applicable}` | `2` | `8` |
|---|---|---|---|---|---|---|
| outcome | `needs_input` | `needs_input` | `unresolved` | `not_applicable` | `failed` | `passed` |
| completeness | `incomplete` | `incomplete` | `unresolved` | `complete` | `complete` | `complete` |

The rule's own `code` is kept on a `needs_input` result (`RAM_TOO_SMALL` in the test), the message is
generated ("`<title>` needs: input.ram." or "…cannot be decided: …"), and `missing` lists
`{path, reason[, note]}` for every unavailable operand.

## Rule anatomy

A rule is an item of `rules` or of `products.rules`. Keys:

| Key | Type | Meaning |
|---|---|---|
| `id` | identifier | Required. The check id; for `for_each` rules the check ids are `<id>[<index>]`. |
| `title` | text | Shown in generated messages; default `Rule '<id>'`. |
| `applies_to` | `{products, variants, operations, when}` | Uniform applicability filter, the same for rules, derivations and price lists. A request outside `products`, `variants` or `operations` produces **no result at all**. `when` is an expression: false → `not_applicable`; undecidable → an outcome from the [mapping above](#undecidable-assertions) with code `APPLICABILITY_UNDETERMINED`. |
| `when` | expression | Extra applicability condition. With `for_each` it is judged **per element**. It may read the names of `let`; those are computed first (and per element with `for_each`). |
| `for_each` | `{over, as}` | Evaluate the rule once per element of the list `over` (binder variable `as`, default `item`; `<as>_index` is bound too). |
| `let` | mapping name → expression | Named intermediate values, evaluated in order; later ones see earlier ones. |
| `assert` | expression | The condition that must hold. Either `assert` or `steps` (or `use`). |
| `steps` | list of steps | Ordered assertions; the first one that does not pass decides. A step has `assert` (required), `when`, `id`, `message`, `code`, `kind`, `on_fail`, `paths`. A step whose `when` is false is skipped. |
| `kind` | `limit` \| `recommendation` \| `exception` | A preset for outcome, severity and effect ([below](#outcome-severity-and-effect)). |
| `on_fail` | `{outcome, severity, effect, approval}` | What a violated assertion means. `outcome: requires_approval` — also reached through `kind: exception` — must name `approval` (an approval type), on the rule and on each step that declares it (`MISSING_KEY` at load time; `APPROVAL_TYPE_MISSING` if one slips through at run time). |
| `message` | text | Message of a failure (see [Messages](#messages)). Default `<title> is not satisfied.` |
| `code` | text | Code of the result; default `RULE_FAILED` for a failure. |
| `paths` | list of text | Input paths the result refers to (`input.ram`). For `for_each` over a `$` reference, the element's own path (`input.disks[1]`) is added. `paths` also say what the rule is a requirement **on**: a client shows the message at these fields, and when the [choices](api.md#choices) of a field are judged, a failing rule that declares `paths` makes a choice unavailable only if the paths name that field. Example: the demo rule `vs-gold-needs-redundancy` reads `service_class`, `options` and `cluster` but declares `paths: [input.options, input.cluster]` — Gold stays selectable, and the missing redundancy is reported where it is chosen. A rule without `paths` counts against the choices of every field it reads. |
| `suggest` | list of `{set, value, message}` | A proposed fix: set the path to the value (an expression). A suggestion whose value is unavailable is dropped. |
| `expose` | list of `let` names | Copied into the result as `details`. |
| `scope` | `resource` \| `server` \| `node` \| `socket` \| `group` \| `selection` \| `order` | What the rule judges. It is reported in the result and changes nothing else. |
| `counts` | text | What is counted, in words. Descriptive. |
| `use`, `with` | | [Template use](#templates). |
| `enabled` | boolean | `false`: the rule produces nothing. |
| `provenance` | | `status: disputed` or `open` makes the rule `unresolved` (`UNRESOLVED_BASIS`) without evaluating it. |

Order of evaluation of one rule:

1. `enabled: false` → no result.
2. `applies_to.products` / `variants` / `operations` not matched → no result.
3. `provenance.status` is `disputed` or `open` → `unresolved`.
4. `applies_to.when`, then (without `for_each`) `when` — when `when` reads a `let` name, the `let`
   values are computed first: unavailable → outcome from the gap; false → `not_applicable`.
5. With `for_each`: the list (unavailable → an outcome from the gap; one result `not_applicable` if the
   list produced no result at all); per element `when` (false: the element produces no result;
   unavailable: a result for that element); then the body.
6. Body: the `let` bindings in order, then the steps (or the single `assert`). The first step that is
   unavailable or false decides; if all hold, the result is `passed` with the rule's `code`.

Verified with a catalog of these rules (plus two more: one with `provenance: {status: disputed}`, one with
`enabled: false`; excerpts of the output, ids as reported):

```yaml
rules:
  - id: cpu-range
    title: CPU range
    scope: server
    let: {low: 2, high: 64}
    expose: [low, high]
    steps:
      - {id: lower, assert: {ge: [$input.cpu, $low]}, code: CPU_LOW, message: "{input.cpu} is below {low}."}
      - {id: upper, assert: {le: [$input.cpu, $high]}, code: CPU_HIGH, message: "{input.cpu} is above {high}."}
    suggest:
      - {set: cpu, value: 2, message: "Use the minimum of {low}."}
  - id: cpu-recommended
    kind: recommendation
    assert: {ge: [$input.cpu, 4]}
    message: "Fewer than 4 CPUs is not recommended."
  - id: cpu-exception
    kind: exception
    assert: {le: [$input.cpu, 32]}
    on_fail: {approval: waiver}
    message: "More than 32 CPUs needs a waiver."
  - id: info-only
    assert: {le: [$input.cpu, 16]}
    on_fail: {outcome: failed, severity: info, effect: none}
    message: "Above 16 CPUs is unusual."
  - id: disk-size
    scope: resource
    for_each: {over: $input.disks, as: disk}
    when: {gt: [$disk.size, 0]}
    assert: {le: [$disk.size, 100]}
    code: DISK_TOO_BIG
    message: "Disk {disk.name} has {disk.size}."
```

For `cpu: 1`:

```json
{"id": "cpu-range", "outcome": "failed", "severity": "error", "effect": "block", "code": "CPU_LOW",
 "message": "1 is below 2.", "suggestions": [{"path": "cpu", "value": 2, "message": "Use the minimum of 2."}],
 "details": {"low": 2, "high": 64}}
{"id": "cpu-recommended", "outcome": "failed", "severity": "warning", "effect": "warn", "code": "RULE_FAILED",
 "message": "Fewer than 4 CPUs is not recommended."}
```

For `cpu: 40` and disks `a` (50), `b` (500), `c` (0): `cpu-exception` is `requires_approval` (severity
`warning`, effect `block`, `approval: {type: waiver, subject: cpu-exception, status: none, ...}`);
`info-only` is `failed` with severity `info` and effect `none` — it does not block; the rule with the disputed provenance is `unresolved` (`UNRESOLVED_BASIS`, "Rule 'disputed': the basis of this rule is marked 'disputed'.") and the disabled rule is absent;
`disk-size[0]` is `passed`, `disk-size[1]` is `failed` ("Disk b has 500.", `paths: [input.disks[1]]`,
`rule_id: disk-size`, `index: 1`), and disk `c` produces no result because its `when` is false.

Step details that are easy to miss:

- A step's `id` is accepted but is not part of the check id; the check id is the rule's.
- A step's own `message` and `code` win over the rule's `message` and `code`.
- `expose` and `suggest` belong to the rule; they accompany whichever step decided.

## Messages

`message` (of a rule, step, field check, domain exception, derivation item key, confirmation) is text
with `{name}` placeholders, or a mapping locale → text. A placeholder is a reference without the `$`,
optionally with a format: `{input.ram}`, `{disk.size}`, `{min}` (a `let` name), `{args.min}` (a template
argument), `{row.allowed_per_socket}`, `{input.ratio:.1f}`.

| Part | Allowed |
|---|---|
| name | `[A-Za-z_][A-Za-z0-9_.\[\]]*` — the same paths as a reference |
| format | `:` followed by an optional alignment and width (`<`, `>` or `^` plus up to 3 digits), an optional precision (`.1`, `.2`, one or two digits) and an optional type `d`, `f` or `s`. Anything else is `INVALID_MESSAGE` at load time. |

Behaviour:

- A placeholder that cannot be resolved (unavailable, unknown name) is rendered as `?`. **A message can
  never fail an evaluation.**
- A quantity prints as its number and unit (`3.14159 GiB`); with a format the number is formatted and
  the unit appended (`{input.size:.1f}` → `3.1 GiB`). `null` prints as nothing, booleans as `true` /
  `false`, lists as `a, b`, texts unchanged. A message is cut at 10 000 characters.
- Formatting a number with `d` converts it to a whole number first.

Verified with `size: 3.14159 GiB`, `ratio: 2.675`, `count: 7`, `label: ab`:
`plain={input.ratio} f={input.ratio:.1f} f2={input.ratio:8.2f} d={input.count:d} q={input.size}
qf={input.size:.1f} s={input.label:>6} gone={input.nothing} deep={input.size.value} idx={missing}`
rendered `plain=2.675 f=2.7 f2=    2.68 d=7 q=3.14159 GiB qf=3.1 GiB s=    ab gone=? deep=3.14159 idx=?`.
The format `{input.count:5x}` is `INVALID_MESSAGE`.

## Outcome, severity and effect

A check has three **independent** properties.

| Property | Values | Meaning |
|---|---|---|
| `outcome` | `passed`, `failed`, `needs_input`, `requires_approval`, `not_applicable`, `unresolved` | What happened |
| `severity` | `error`, `warning`, `info` | How serious it is, for display |
| `effect` | `block`, `warn`, `none` | What it does to the operation |

The six outcomes:

| Outcome | Meaning | Resolved by |
|---|---|---|
| `passed` | The condition holds. | — |
| `failed` | The condition is violated. | changing the input (or accepting a non-blocking effect) |
| `needs_input` | It cannot be judged because user input is missing. | more input |
| `requires_approval` | It is violated, but a human decision can allow it. | a recorded approval |
| `not_applicable` | The rule does not concern this request. | — |
| `unresolved` | It cannot be judged because the basis is unknown or contradictory. | fixing the catalog or the source data |

Defaults and forced values:

| Preset (`kind`) | outcome | severity | effect |
|---|---|---|---|
| `limit` (default) | `failed` | `error` | `block` |
| `recommendation` | `failed` | `warning` | `warn` |
| `exception` | `requires_approval` | `warning` | `block` |

- The preset for a failed assertion starts as `limit`. Each level — the rule, then the step — applies,
  in this order: its `kind` (which **sets all three properties** to the preset), then the keys of its
  `on_fail`. Later levels override earlier ones. A `kind` on a step therefore also discards a
  `severity` set by the rule's `on_fail` (verified: a rule with `on_fail: {severity: info, effect: none}` and a step with `kind: recommendation` reports `failed` / `warning` / `warn`; a step with `on_fail: {effect: warn}` under the same rule reports `info` / `warn`).
- `on_fail.outcome` may be `failed`, `requires_approval` or `unresolved`; `requires_approval` needs
  `on_fail.approval` (`MISSING_KEY` otherwise). `unresolved` forces `effect: block`.
- A result with outcome `passed` or `not_applicable` always has severity `info` and effect `none`.
  `needs_input` always has severity `info`, and `needs_input`, `requires_approval`, `unresolved`
  always have effect `block` — **an undecided check never counts as good enough**.
- So the three properties vary independently only for `failed`: a `failed` / `info` / `none` check (as
  `info-only` above) is reported but does not block; a `failed` / `warning` / `warn` recommendation
  does not block either.

The mapping of `unresolved` for a *violated* rule is available on purpose: `on_fail: {outcome:
unresolved}` marks "we cannot say" instead of "no".

## Orderability

`orderable` and `completeness` of a result are computed exactly like this (`_Run.assemble`):

```
completeness = "error"       if the evaluation produced any technical error (the errors list)
             = "unresolved"  else if any check has the outcome unresolved
             = "incomplete"  else if any check has the outcome needs_input
             = "complete"    otherwise

blockers = ids of the checks whose outcome is needs_input, requires_approval or unresolved,
           or whose outcome is failed and whose effect is block

orderable = completeness == "complete" and blockers is empty
            and at least one check has the outcome passed and a product was resolved
```

Consequences:

- `completeness` ignores `failed` checks. An evaluation can be `complete` and not orderable (a
  blocking `failed` check) — verified with a request that had an undeclared unit: `completeness:
  complete`, `orderable: false`, `blockers: [field:ram:unknown_unit]`.
- A `failed` check with effect `warn` or `none` is not a blocker.
- A granted approval turns the check that needed it into `passed` (severity `info`, effect `none`).
- The clause "at least one check has passed" is always satisfied once a product is resolved, because the
  `product` check itself is `passed`; it only guards against an evaluation that never started.
- A technical error makes `completeness` `error` and therefore `orderable` false, independent of every
  other check.

## Technical errors

An *outcome* is a statement about the configuration. A *technical error* is a statement that the
evaluation itself could not run: a type or unit mismatch, a division by zero, an unknown reference at
run time, an exceeded limit. Errors are collected in the result's `errors` list, **separately from the
checks**:

```json
{"source": "rule:ram-per-cpu", "code": "DIVISION_BY_ZERO", "message": "division by zero", "path": ""}
```

The part that failed produces no check: the rule, derivation, option condition, price position or field
that raised is simply absent from `checks` and listed in `errors`; evaluation continues with the rest.
`completeness` becomes `error`. Verified with the catalog of the [quick start](tests-and-tools.md#a-first-catalog)
without its `when: {gt: [$input.cpu, 0]}` guard and `cpu: 0`:

```json
{"completeness": "error", "orderable": false, "blockers": ["field:cpu:domain"],
 "errors": [{"source": "rule:ram-per-cpu", "code": "DIVISION_BY_ZERO", "message": "division by zero", "path": ""}]}
```

with `ram-per-cpu` missing from `checks`. Guard divisions with `when`, as the quick start does.

Where errors can come from: `TYPE_MISMATCH`, `UNIT_MISMATCH`, `UNKNOWN_UNIT`, `DIVISION_BY_ZERO`,
`INVALID_REFERENCE`, `GAP_AS_BOOLEAN`, `INVALID_DURATION`, `CALENDAR_REQUIRED`, `UNKNOWN_CALENDAR`,
`UNKNOWN_DURATION_UNIT`, `INVALID_DATE`, `INVALID_STEP`, `UNKNOWN_ROUNDING`, `LIMIT_STEPS`,
`LIMIT_TIME`, `LIMIT_COLLECTION`, `LIMIT_DEPTH`, `LIMIT_STRING`, `LIMIT_CALENDAR`, `DEFINITION_CYCLE`,
`UNKNOWN_PARAMETER`, `UNKNOWN_DEFINITION`, `UNKNOWN_FORMAT`, `UNKNOWN_WINDOW`, `UNKNOWN_TABLE`,
`UNKNOWN_SECTION`, `INVALID_CALENDAR`, `UNKNOWN_EXPORT`, `APPROVAL_TYPE_MISSING`. The loader already rejects most of the
reference kinds, so at run time the type, unit, arithmetic and limit errors dominate. The REST layer
answers a *save* with `400` when the evaluation has errors (an evaluation itself is always `200`).

## Templates

A template is a parameterised rule. It is written in the same language — never a second implementation.

```yaml
templates:
  - id: label-prefix
    description: A text value must start with a prefix that depends on the environment group.
    params:
      value: {required: true}
      prefix: {required: true}
    rule:
      scope: server
      assert: {starts_with: [{arg: value}, {arg: prefix}]}
      code: WRONG_PREFIX
      message: "The name must start with '{args.prefix}'."

rules:
  - id: name-prefix-in-production
    kind: recommendation
    applies_to: {when: {ends_with: [$input.environment, ":prod"]}}
    use: label-prefix
    with: {value: $input.name, prefix: "p-"}
    paths: [input.name]
```

| Element | Meaning |
|---|---|
| `params` | `name → {required, default, description}`. A parameter without `required: true` and without `default` is `null` when not given. |
| `{arg: name}` | Inside the template `rule`, a mapping with the single key `arg` is replaced by the argument — an expression or plain data (a list, a number). |
| `{args.name}` | In **messages** only: shows the argument's value (`{args.prefix}`, `{args.values}` as `1, 2, 4`). A `null` argument prints as nothing. |
| `use` / `with` | On a rule: names the template and gives its arguments. An argument the template does not declare is `UNKNOWN_ARGUMENT`; a missing required one is `MISSING_ARGUMENT`. |
| merge | Keys written on the rule replace the template's keys **as a whole** (no deep merge; lists are not concatenated); a step's own `message` / `code` still beats the rule's. `args` are merged. Templates may use templates up to depth 8 (`TEMPLATE_CYCLE`). |

Verified: a rule that uses `std.range` and sets `message: "CPU {input.cpu} not allowed."` still reports
the template's per-step messages (`1 is below the minimum of 2.`, `9 exceeds the maximum of 8.`),
because the template's steps carry their own messages; a rule that uses `std.maximum` and sets no
`message` reports `9 exceeds the maximum of 8.`. A catalog with `with: {value: 1, mn: 2}` on
`std.minimum` reports `UNKNOWN_ARGUMENT … has no parameter 'mn' (known: value, min)` and
`MISSING_ARGUMENT … needs the argument 'min'`.

### Standard templates

The engine ships these (`app/engine/builtin/templates.yml`). Their ids are reserved (`std.`). `*` marks
a required parameter; the others show their default. Parameters named `value`, `over`, `numerator`
etc. take **expressions**.

| Template | Parameters | Checks | Code(s) |
|---|---|---|---|
| `std.minimum` | `value*`, `min*` | `value >= min` | `BELOW_MINIMUM` |
| `std.maximum` | `value*`, `max*` | `value <= max` | `ABOVE_MAXIMUM` |
| `std.range` | `value*`, `min*`, `max*` | inclusive range, two steps | `BELOW_MINIMUM`, `ABOVE_MAXIMUM` |
| `std.one_of` | `value*`, `values*` | `value in values`; the set is never widened to a range | `NOT_IN_SET` |
| `std.multiple_of` | `value*`, `step*` | `value mod step == 0` (in the unit of `step`) | `NOT_A_MULTIPLE` |
| `std.matrix` | `table*`, `keys*`, `value*`, `min_field` = `min`, `max_field` = `max` | the value lies in the range a table row gives for the key combination (`keys` is a mapping key → expression). A combination without a row is a failure of its own, never a pass. | `NO_MATCHING_ROW`, `BELOW_MINIMUM`, `ABOVE_MAXIMUM` |
| `std.ratio` | `numerator*`, `denominator*`, `min` = null, `max` = null | the ratio lies in the range (an absent bound is open). Division by zero is a technical error: guard with `when`. | `RATIO_OUT_OF_RANGE` |
| `std.count` | `over*`, `min` = null, `max` = null | number of entries of a list; scope `selection` | `COUNT_OUT_OF_RANGE` |
| `std.count_distinct` | `over*`, `field*`, `min` = null, `max` = null | number of different values of a field across a list | `COUNT_OUT_OF_RANGE` |
| `std.sum` | `over*`, `field*`, `min` = null, `max` = null | sum of a field across a list | `SUM_OUT_OF_RANGE` |
| `std.population` | `count*`, `carriers*`, `slots_per_carrier*`, `size*`, `symmetric` = true, `allowed_counts_per_carrier` = null, `max_total` = null | components spread over carriers (sockets, nodes): even spread (when `symmetric`), at most `slots_per_carrier` each, an allowed count per carrier, a resulting capacity `count × size`; scope `socket`; exposes `per_carrier`, `total` | `ASYMMETRIC_POPULATION`, `TOO_MANY_PER_CARRIER`, `POPULATION_NOT_ALLOWED`, `ABOVE_MAXIMUM` |
| `std.compatible` | `table*`, `keys*` | the key combination has a row in the table | `INCOMPATIBLE` |
| `std.mutually_exclusive` | `conditions*` (list of boolean expressions) | at most one is true | `MUTUALLY_EXCLUSIVE` |
| `std.coupled` | `conditions*` | all true or all false | `COUPLED_SELECTION` |
| `std.available_in_window` | `window*` | the evaluation date is inside the window; scope `order` | `OUTSIDE_WINDOW` |
| `std.no_decrease` | `field*` (name without namespace) | `delta(field) >= 0` against the existing configuration | `DECREASE_NOT_ALLOWED` |
| `std.unchanged` | `field*` | the field equals its existing value | `CHANGE_NOT_ALLOWED` |

Each was used in one catalog and evaluated twice. With `cpu: 4, ram: 8`, two tags and `existing.cpu: 4`
all passed except `std.mutually_exclusive` (both conditions were true: "2 of these choices are selected,
but they exclude each other."). With `cpu: 9, ram: 100`, a table without a row for 9, three tags and
`existing.cpu: 12` they failed with, among others:

| Template | Message |
|---|---|
| `std.maximum` (max 8) | `9 exceeds the maximum of 8.` |
| `std.one_of` (1, 2, 4) | `9 is not one of the allowed values (1, 2, 4).` |
| `std.multiple_of` (step 4) | `9 is not a multiple of 4.` |
| `std.matrix` | `No size range is defined for this combination.` (`NO_MATCHING_ROW`) |
| `std.ratio` (max 4) | `The ratio 11.11 is outside the allowed range (–4).` |
| `std.count` (1–2) | `3 entries; allowed are 1–2.` |
| `std.sum` (max 10) | `The total of 14 is outside the allowed range (–10).` |
| `std.population` (9 over 2 carriers) | `9 components cannot be spread evenly over 2 carriers.` |
| `std.coupled` | `These choices belong together: select all of them or none (1 of 2 selected).` |
| `std.no_decrease` | `'cpu' cannot be reduced (change: -3).` |

(An absent bound prints as nothing in `{args.min}`, hence `(–4)`.)

### Writing your own template

1. Put the template in `templates` (any file registered for it). Choose an id without `std.`.
2. Describe the `params`; mark the ones without a sensible default `required: true`.
3. Write the `rule` as a normal rule and use `{arg: name}` wherever a parameter belongs — in `let`,
   `assert`, `steps`, `when`, `paths`.
4. Reference constants in messages with `{args.name}`; reference computed values by their `let` name.
5. Use it with `use` and `with`; prove it with a test.

## Binders, definitions, parameters, tables

**Binders.** `over` names a list, `as` the variable that holds the current element (default `item`);
`<as>_index` holds its position. Operators with binders: `filter`, `map`, `group_by`, `count`,
`count_distinct`, `first`, `sort`, `every`, `some`, `none`, `exactly`, `sum`, `min`, `max`, `avg`; the
rule-level `for_each` and export `rows` work the same way. `where` filters the list first. The variable
is visible in the operator's other arguments (`value`, `where`, `key`, `by`, `satisfy`).

```yaml
assert: {every: {over: $input.disks, as: d, satisfy: {le: [$d.size, {qty: [2048, GiB]}]}}}
```

If `over` is unavailable the result is unavailable; if it is not a list (a mapping, text) it is the error
`TYPE_MISMATCH` (`{entries: ...}` turns a mapping into a list). A list longer than 10 000 entries is
`LIMIT_COLLECTION`. `avg` must declare what an empty list means with `empty: "null"` or `empty: zero`.

**Definitions.** `{def: name}` inserts the expression of a `definitions` item. It is evaluated without
the caller's local variables.

**Parameters.** `{param: name}` reads a `parameters` item — a constant with provenance. A parameter with
contradicting candidates and no resolution, or marked `disputed` / `open`, is unavailable
([Catalog format](catalog-format.md#parameters)); a rule that needs it is `unresolved` instead of using a
guess.

**Catalog objects.** `{lookup: {section: objects, id: <expr>, field: <path>}}` reads an item of any
section (for `objects`: `{...data, id, type, label}`) or one field of it. `{dimension: {dimension: <id>,
value: <expr>, field: <path>}}` reads the entry of a dimension (`label`, `attrs.kernel`, …); an unknown
value is *missing*. An unknown id is a *missing*
value (so a rule using it is `unresolved`), not an error. A `null` id is *empty*.

**Tables.** `{table_lookup: {table: t, keys: {col: <expr>, ...}, field: f}}` finds the rows whose cells
match the given key values and returns the `field` of the single matching row (or the whole row):

| Matching rows | Result |
|---|---|
| none | `null` (a value — not unavailable, not an error) |
| exactly one | the row (or its field) |
| several, all with a `priority`, the highest unique | that row |
| several without a deciding priority | an *ambiguous* unavailable value (`unresolved`) — never "first match" |

A `null` or unavailable key value makes the lookup unavailable. Fewer keys than the table has are
allowed: the lookup then matches every row compatible with the given keys, which is ambiguous when
several do. `{table_rows: {table: t, keys: {...}}}` returns all matching rows (keys may be partial).
Cells are plain values, `"*"`, lists (membership) or `{min, max, min_inclusive, max_inclusive}` ranges
([Catalog format](catalog-format.md#tables)).

Verified with the table `sizing` (keys `vcpu`, `os`; rows `{vcpu: 1–2, os: [tux, reef]}`,
`{vcpu: 1–2, os: [pane]}`, `{vcpu: (3,8], os: "*"}`):

| Input | full lookup (`vcpu`, `os`) | lookup with `vcpu` only | rows matching `vcpu` |
|---|---|---|---|
| `vcpu: 1, os: tux` | the first row's field | ambiguous | 2 |
| `vcpu: 1, os: bsd` | `null` | ambiguous | 2 |
| `vcpu: 3, os: tux` | `null` (3 is excluded by `min_inclusive: false`) | `null` | 0 |
| `vcpu: 4, os: x` | the third row's field | the third row's field | 1 |
| `vcpu: 2` only | unavailable (missing `input.os`) | ambiguous | 2 |

## Safety limits

An evaluation is side-effect free and bounded. These limits are constants of the engine; the two
budgets can be lowered or raised per catalog in the manifest's `limits`.

| Limit | Value | Error |
|---|---|---|
| nodes in one expression | 2000 | `EXPR_TOO_LARGE` (load) |
| nesting depth of one expression | 40 | `EXPR_TOO_DEEP` (load) |
| nesting while evaluating (definitions chain into each other) | 120 nodes; at most 16 definitions inside one another | `LIMIT_DEPTH` |
| text of an infix expression | 600 characters | `EXPR_TOO_LARGE` (load) |
| entries in a collection an operator handles | 10 000 | `LIMIT_COLLECTION` |
| length of a built string (`concat`) | 10 000 characters | `LIMIT_STRING` |
| steps of one evaluation | 400 000 (manifest `limits.max_steps`, at least 1000) | `LIMIT_STEPS` |
| wall-clock time of one evaluation | 3.0 s (manifest `limits.max_seconds`) | `LIMIT_TIME` |
| entries of one input list | 2000 | `TOO_MANY_ITEMS` finding |
| length of a format pattern | 200 characters | `INVALID_PATTERN` (load) |
| template nesting | 8 | `TEMPLATE_CYCLE` (load) |
| rows of a table | 1500 | `TABLE_TOO_LARGE` (load) |
| calendar calculations | 40 000 days | `LIMIT_CALENDAR` |

Exceeding a budget ends the evaluation with a technical error — never with "passed". The step budget is
shared by every check of one evaluation; the time is checked every 512 steps. Verified: a rule
comparing every element of a 20-element list with every other element (`every` inside `every`)
completes under the default budget; with `limits: {max_steps: 1000}` in the manifest the same request
gives `completeness: error`, `orderable: false`, `errors: [{source: rule:nested, code: LIMIT_STEPS,
message: "evaluation exceeded its step budget"}]` and no `nested` check. With 300 elements the default
budget is exceeded too.

## What is deliberately impossible

- **No code.** No host-language expressions, no function definitions, no user-defined operators, no
  attribute or method access, no dynamic loading. The infix form is parsed into operator data, never
  evaluated.
- **No I/O and no network.** An expression can read the request, the catalog and the trusted context;
  nothing else. A `source` reference is an identifier that is never fetched.
- **No recursion.** A definition that refers to itself, directly or through others, is
  `DEFINITION_CYCLE`; templates nest to depth 8 and cannot loop; derivations may not depend on each
  other in a cycle; computed fields neither.
- **No unbounded loops.** The only repetition is over a finite collection, within the limits above.
- **No hidden state.** Evaluation has no side effects, no randomness, no system clock (the evaluation
  date is one frozen value per request), no floating-point arithmetic (decimals are exact).
- **No pattern backtracking bombs.** Format patterns with back-references, look-around or nested
  unbounded repetition are refused.
- **No new capabilities from YAML.** A new operator, widget, export format or connector is an engine
  feature that a catalog names in `requires`; workflow actions are limited to `emit_event`, `export` and
  `notify`.

## Codes of the evaluation

The checks of a result have an `id`, a `source` and a `code`. Rule ids are the catalog's own; the
engine's checks use the ids below. A generated message for an undecidable check uses the code
`INPUT_REQUIRED` (a `needs_input` without a code of its own), `UNRESOLVED_BASIS` (anything else without
a code of its own) or the rule's `code`.

| Check id | `source` | Codes (outcome) |
|---|---|---|
| `product` | product | `PRODUCT` (passed), `PRODUCT_REQUIRED` (needs_input), `UNKNOWN_PRODUCT`, `PRODUCT_NOT_ORDERABLE` (failed) |
| `operation` | operation | `OPERATION` (passed), `OPERATION_REQUIRED` (needs_input), `UNKNOWN_OPERATION`, `OPERATION_NOT_OFFERED`, `OPERATION_NOT_ALLOWED_IN_STATE` (failed), `EXISTING_CONFIGURATION_MISSING` (unresolved) |
| `field:<path>:<code>` (typing findings) | field | `FIELD_TYPE`, `FIELD_FORMAT`, `NOT_A_CHOICE`, `UNIT_MISMATCH`, `UNKNOWN_UNIT`, `UNDECLARED_FIELD`, `TOO_MANY_ITEMS`, `DUPLICATE_ENTRY`, and the date / duration codes of the value parser (failed) |
| `field:<path>:required` | field | `REQUIRED` (needs_input), `VALUE_UNKNOWN` (unresolved: a required value declared unknown) |
| `field:<path>:hidden` | field | `FIELD_NOT_AVAILABLE` (failed) |
| `field:<path>:domain` | field | `DOMAIN`, `DOMAIN_EXCEPTION` (passed), `DOMAIN_EXCEPTION` (requires_approval), `OUTSIDE_DOMAIN` (failed), or a gap outcome |
| `field:<path>:reference` | field | `INVALID_REFERENCE` (failed), `REFERENCE_UNDETERMINED` (needs_input) |
| `field:<path>:min_items` | field | `TOO_FEW_ITEMS` (needs_input) |
| `field:<path>:<check id or index>` | field | the field check's `code`, default `RULE_FAILED` |
| `variant` | variant | `VARIANT` (passed), `VARIANT_UNDETERMINED` (needs_input), `AMBIGUOUS_VARIANT` (unresolved), `NO_MATCHING_VARIANT` (failed) |
| `variant:<id>:fixed:<field>` | variant | `BUNDLE_FIXED_VALUE` (failed) |
| `compatibility`, `compatibility:<row id>` | compatibility | `COMPATIBLE` (passed), `COMPATIBILITY_UNDETERMINED` (needs_input), `INCOMPATIBLE_COMBINATION` (failed) |
| `derivation:<id>`, `derivation:<name>:conflict`, `item:<key>`, `item:<key>:conflict`, `confirmation:<id>` | derivation | `DERIVATION_UNDETERMINED`, `DERIVATION_CONFLICT` (unresolved), `ITEM_QUANTITY`, `CONFIRMATION_REQUIRED` (needs_input) |
| `options`, `options:type`, `option:<id>`, `option:<id>:available`, `option:<id>:requires:<x>`, `:excludes:<x>`, `:coupled:<x>`, `:replaces:<x>`, `option_group:<id>` | option | `OPTIONS` (passed), `UNKNOWN_OPTION`, `OPTION_NOT_OFFERED`, `OPTION_UNAVAILABLE`, `FIELD_TYPE` (id `options:type`: the `options` input is not a list of ids), `OPTION_REQUIRES`, `OPTION_EXCLUDES`, `OPTION_COUPLED`, `OPTION_REPLACES`, `OPTION_GROUP_EXCLUSIVE` (failed), `OPTION_UNDETERMINED`, `OPTION_GROUP_REQUIRED` (needs_input) |
| `operation:<id>:required:<path>` | operation | `REQUIRED` (needs_input) |
| `availability:<owner>:<purpose>:<window>` | window | `WITHIN_WINDOW` (passed), `OUTSIDE_WINDOW` (failed; the message names the window and its period, the check carries `window`: [Units and time](units-and-time.md#windows)), `WINDOW_UNDETERMINED`, `EVALUATION_DATE_MISSING` (unresolved) |
| `operation:<id>:approval:<type>` | operation | `OPERATION_APPROVAL` (requires_approval; the message names the approval type by its `label`: "This operation needs the approval 'Acknowledgement of data deletion'.") |
| `<rule id>`, `<rule id>[<index>]` | rule | the rule's `code`, `RULE_FAILED`, `APPLICABILITY_UNDETERMINED`, `INPUT_REQUIRED`, `UNRESOLVED_BASIS` |

Keys of one check (an object in `checks`): `id`, `source`, `outcome`, `severity`, `effect`, `code`,
`message`, `paths`, `scope`; and where they apply: `missing` (`[{path, reason[, note]}]`),
`approval` (`{type, subject, fingerprint, status, ...}`), `suggestions`, `details`, `rule_id` and
`index` (for_each), `exception` (a domain exception id), `window` (`{id, from, until, until_inclusive}`
on a failed availability check).

Messages the engine generates speak in the catalog's words: the option checks `OPTION_REQUIRES`,
`OPTION_EXCLUDES`, `OPTION_COUPLED` and `OPTION_REPLACES` name the other option by its `label`
("Security hardening can only be selected together with 'Managed patching'."; the suggestion reads "Add
'Managed patching'." and keeps the id in `add`), and `OPERATION_APPROVAL` names the approval type by its
label. Ids are used only where an item has no label.
