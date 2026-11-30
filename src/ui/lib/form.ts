// Navigation helpers over a resolved form. They only index what the server
// sent (paths, labels, choices) — no product semantics.
import type { FormField, FormResponse, Plain } from './api'
import { isGap } from './format'

export interface FieldRef { field: FormField; stepIndex: number }

/** Top-level fields of the visible steps, with the index of the step holding them. */
export function indexFields(form: FormResponse | null): FieldRef[] {
  if (!form) return []
  const out: FieldRef[] = []
  form.steps.filter((s) => s.visible).forEach((step, stepIndex) => {
    step.groups.forEach((g) => g.fields.forEach((field) => out.push({ field, stepIndex })))
  })
  return out
}

/** The field an engine path (`input.disks[0].size`, `input.name`) points into. */
export function fieldForPath(refs: FieldRef[], path: string): FieldRef | null {
  const bare = path.startsWith('input.') ? path.slice('input.'.length) : path
  let best: FieldRef | null = null
  for (const ref of refs) {
    const p = ref.field.path
    if (bare === p || bare.startsWith(`${p}.`) || bare.startsWith(`${p}[`)) {
      if (!best || p.length > best.field.path.length) best = ref
    }
  }
  return best
}

/** Label of a choice id among the multi-select fields that report `effective` options. */
export function optionLabeller(refs: FieldRef[]): (id: string) => string {
  const labels = new Map<string, string>()
  refs.forEach(({ field }) => {
    if (!field.effective) return
    ;(field.choices ?? []).forEach((c) => labels.set(String(c.id), c.label))
  })
  return (id: string) => labels.get(id) ?? id
}

/**
 * The input to continue editing a stored configuration with: the evaluated
 * stored values minus undetermined markers. Computed values may stay in —
 * the engine recomputes them and ignores what a client sends for them.
 */
export function seedValues(form: FormResponse): Record<string, Plain> {
  const out: Record<string, Plain> = {}
  Object.entries(form.evaluation.values ?? {}).forEach(([k, v]) => {
    if (isGap(v) || v === null || v === undefined) return
    out[k] = v
  })
  // The multi-select options field reports the user's own selection separately.
  indexFields(form).forEach(({ field }) => {
    if (field.effective && Array.isArray(field.value)) out[field.id] = field.value
  })
  return out
}
