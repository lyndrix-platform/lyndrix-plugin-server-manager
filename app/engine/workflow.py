"""Declarative workflows: states, transitions, approvals and deadlines.

Pure functions over plain data — persistence, identity and side effects stay
in the plugin service. YAML can only combine the predefined safe actions
(``emit_event``, ``export``, ``notify``); it cannot run code.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from .diagnostics import EvalError
from .loader import Catalog
from .rules import RuleRunner, text_of
from .timecalc import add_duration, compare, event_instant, parse_instant
from .values import is_gap, to_plain


def workflow_for(catalog: Catalog, product_id: Any) -> Mapping[str, Any] | None:
    product = catalog.get("products", product_id) or {}
    return catalog.get("workflows", product["workflow"]) if product.get("workflow") else None


def state_of(workflow: Mapping[str, Any], state_id: Any) -> Mapping[str, Any] | None:
    return next((s for s in workflow["states"] if str(s["id"]) == str(state_id)), None)


def holds_role(catalog: Catalog, role_id: str, permissions: Any, core_roles: Iterable[str]) -> bool:
    """Does an identity hold a catalog role? ``permissions`` is a callable
    ``allows(permission) -> bool`` — the platform's own permission check."""
    role = catalog.get("roles", role_id)
    if role is None:
        return False
    grants = role["grants"]
    if set(map(str, grants.get("roles") or ())) & set(map(str, core_roles or ())):
        return True
    return any(permissions(str(p)) for p in grants.get("permissions") or ())


def roles_of(catalog: Catalog, permissions: Any, core_roles: Iterable[str]) -> list[str]:
    return sorted(str(r) for r in catalog.section("roles") if holds_role(catalog, str(r), permissions, core_roles))


def current_state(catalog: Catalog, workflow: Mapping[str, Any], instance: Mapping[str, Any], now: Any) -> dict:
    """The state an instance is in *now*, applying declared expiries."""
    state_id = str(instance.get("state") or workflow["initial"])
    entered = instance.get("entered_at")
    hops = []
    for _ in range(len(workflow["states"]) + 1):
        state = state_of(workflow, state_id)
        expires = (state or {}).get("expires")
        if not expires or entered is None or now is None:
            break
        calendar = catalog.calendars.get(expires["after"].get("calendar"))
        due = add_duration(parse_instant(entered), expires["after"]["amount"], expires["after"]["unit"], calendar)
        if compare(parse_instant(now), due) < 0:
            return {"state": state_id, "entered_at": to_plain(entered), "expires_at": to_plain(due), "expired_from": hops}
        hops.append(state_id)
        state_id, entered = str(expires["to"]), due
    return {"state": state_id, "entered_at": to_plain(entered), "expires_at": None, "expired_from": hops}


_APPROVAL_STATUS = {"none": "not decided", "stale": "outdated by a change", "expired": "expired",
                    "rejected": "rejected", "revoked": "revoked"}


def transitions(catalog: Catalog, workflow: Mapping[str, Any], *, state: str, actor_roles: Iterable[str],
                evaluation: Mapping[str, Any] | None, instance: Mapping[str, Any],
                context: Mapping[str, Any], claimed: Mapping[str, Any] | None = None,
                locale: str | None = None, operation: str | None = None) -> list[dict]:
    """Every transition leaving ``state`` with a verdict and the reasons against it.

    A transition restricted with ``operations`` belongs to the path of those
    operations only: for any other operation it is not offered at all, so a
    change or a decommissioning never shows the steps of a new order.
    """
    roles = set(map(str, actor_roles))
    operation = operation or (evaluation or {}).get("operation") or context.get("operation")
    if operation is not None:
        context = {**context, "operation": str(operation)}
    out = []
    for spec in workflow.get("transitions") or ():
        if str(state) not in map(str, spec["from"]):
            continue
        if spec.get("operations") and str(operation) not in map(str, spec["operations"]):
            continue
        reasons: list[dict] = []
        wanted = [str(r) for r in spec.get("roles") or ()]
        if wanted and not roles & set(wanted):
            reasons.append({"code": "ROLE_REQUIRED", "message": f"Needs one of the roles: {', '.join(wanted)}."})
        requires = spec.get("requires") or {}
        level = requires.get("evaluation", "none")
        if level != "none":
            if evaluation is None:
                reasons.append({"code": "EVALUATION_REQUIRED", "message": "The configuration has not been evaluated."})
            else:
                if claimed:
                    if claimed.get("revision") not in (None, evaluation["revision"]):
                        reasons.append({"code": "STALE_REVISION",
                                        "message": "The configuration changed since it was checked."})
                    if claimed.get("catalog_hash") not in (None, evaluation["catalog"]["hash"]):
                        reasons.append({"code": "STALE_CATALOG",
                                        "message": "The catalog changed since the configuration was checked."})
                if evaluation["errors"]:
                    reasons.append({"code": "EVALUATION_ERROR", "message": "The evaluation ended with a technical error."})
                elif level == "complete" and evaluation["completeness"] != "complete":
                    reasons.append({"code": "EVALUATION_INCOMPLETE",
                                    "message": f"The evaluation is {evaluation['completeness']}."})
                elif level == "orderable" and not evaluation["orderable"]:
                    reasons.append({"code": "NOT_ORDERABLE", "message": "The configuration is not orderable.",
                                    "blockers": list(evaluation["blockers"])})
        if requires.get("approvals") == "resolved" and evaluation is not None:
            open_ = [a for a in evaluation["approvals"] if a["status"] != "granted"]
            if open_:
                reasons.append({"code": "APPROVAL_PENDING",
                                "message": "Open approvals: " + ", ".join(
                                    f"{a.get('label') or a['type']} ({_APPROVAL_STATUS.get(a['status'], a['status'])})"
                                    for a in open_)})
        evidence = instance.get("evidence") or {}
        for name in requires.get("evidence") or ():
            if not evidence.get(str(name)):
                reasons.append({"code": "EVIDENCE_REQUIRED", "message": f"The evidence '{name}' is missing.",
                                "evidence": str(name)})
        for event in requires.get("events") or ():
            if is_gap(event_instant(instance.get("events") or {}, str(event))):
                reasons.append({"code": "EVENT_REQUIRED", "message": f"The event '{event}' has no confirmed date."})
        if "when" in requires:
            roots = {"input": (evaluation or {}).get("values") or {}, "context": context,
                     "derived": ((evaluation or {}).get("derived") or {}).get("values") or {}}
            runner = RuleRunner(catalog, roots, {**context, "events": instance.get("events") or {}}, locale=locale)
            try:
                verdict = runner.condition(requires["when"], {})
                if is_gap(verdict):
                    reasons.append({"code": "CONDITION_UNDETERMINED", "message": "A precondition cannot be decided."})
                elif not verdict:
                    reasons.append({"code": "CONDITION_NOT_MET", "message": "A precondition is not met."})
            except EvalError as exc:
                reasons.append({"code": exc.code, "message": exc.message})
        out.append({"id": str(spec["id"]), "label": text_of(spec.get("label"), locale) or str(spec["id"]),
                    "to": str(spec["to"]), "allowed": not reasons, "reasons": reasons,
                    "confirm": text_of(spec.get("confirm"), locale) or None,
                    "recheck": bool(spec.get("recheck", False))})
    return out


def apply_transition(workflow: Mapping[str, Any], transition_id: str, instance: Mapping[str, Any], now: Any) -> dict:
    """New instance state after a transition plus the actions to perform."""
    spec = next(t for t in workflow["transitions"] if str(t["id"]) == str(transition_id))
    events = dict(instance.get("events") or {})
    for event in spec.get("record_events") or ():
        events[str(event)] = {"at": to_plain(now), "confirmed": True}
    locked = sorted(set(instance.get("locked") or ()) | set(map(str, spec.get("lock") or ())))
    target = state_of(workflow, spec["to"]) or {}
    return {
        "state": str(spec["to"]), "entered_at": to_plain(now), "events": events, "locked": locked,
        "lifecycle_state": target.get("lifecycle_state"),
        "actions": [dict(a) for a in spec.get("actions") or ()],
    }


def locked_changes(locked: Iterable[str], before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """Locked field paths whose value differs between two plain value documents."""
    missing = object()

    def read(document: Any, path: str) -> Any:
        value = document
        for part in path.replace("[", ".").replace("]", "").split("."):
            if isinstance(value, Mapping) and part in value:
                value = value[part]
            elif isinstance(value, (list, tuple)) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                return missing
        return value

    return [str(path) for path in locked or () if read(before, str(path)) != read(after, str(path))]


def deadlines(catalog: Catalog, workflow: Mapping[str, Any], instance: Mapping[str, Any],
              evaluation: Mapping[str, Any] | None, context: Mapping[str, Any], now: Any) -> list[dict]:
    """Status of every declared deadline. A deadline does not start before its
    event is confirmed and its prerequisites are met — no start is guessed."""
    events = instance.get("events") or {}
    out = []
    for spec in workflow.get("deadlines") or ():
        entry: dict[str, Any] = {"id": str(spec["id"]), "label": text_of(spec.get("label")) or str(spec["id"]),
                                 "starts_on": str(spec["starts_on"])}
        start = event_instant(events, str(spec["starts_on"]))
        if is_gap(start):
            entry.update(status="not_started", reason="; ".join(start.notes()))
            out.append(entry)
            continue
        for restart in spec.get("restart_on") or ():
            again = event_instant(events, str(restart))
            if not is_gap(again) and compare(again, start) > 0:
                start = again
                entry["restarted_by"] = str(restart)
        roots = {"input": (evaluation or {}).get("values") or {}, "context": context}
        runner = RuleRunner(catalog, roots, {**context, "events": events})
        try:
            ready = runner.condition(spec.get("requires"), {})
            paused = runner.condition(spec["pause_when"], {}) if "pause_when" in spec else False
        except EvalError as exc:
            entry.update(status="unknown", reason=exc.message)
            out.append(entry)
            continue
        if is_gap(ready) or not ready:
            entry.update(status="not_started", reason="The prerequisites of this deadline are not met.")
            out.append(entry)
            continue
        duration = spec["duration"]
        due = add_duration(start, duration["amount"], duration["unit"], catalog.calendars.get(duration.get("calendar")))
        entry.update(started_at=to_plain(start), due_at=to_plain(due))
        end = event_instant(events, str(spec["ends_on"])) if spec.get("ends_on") else None
        if end is not None and not is_gap(end) and compare(end, start) >= 0:
            # The awaited event happened: the deadline is settled, in time or late.
            entry.update(ended_at=to_plain(end), status="met" if compare(end, due) <= 0 else "missed")
        elif is_gap(paused) or paused:
            entry["status"] = "paused"
        elif now is not None and compare(parse_instant(now), due) > 0:
            entry["status"] = "overdue"
        else:
            entry["status"] = "running"
        out.append(entry)
    return out


def check_grant(catalog: Catalog, approval_type_id: str, *, actor_id: str, actor_roles: Iterable[str],
                requester_id: str | None, evidence: str | None, decision: str = "granted") -> list[dict]:
    """Why an identity may not record this decision — empty when it may."""
    spec = catalog.get("approval_types", approval_type_id)
    if spec is None:
        return [{"code": "UNKNOWN_APPROVAL_TYPE", "message": f"Unknown approval type '{approval_type_id}'."}]
    reasons = []
    wanted = [str(r) for r in spec["roles"]]
    if not set(wanted) & set(map(str, actor_roles)):
        reasons.append({"code": "ROLE_REQUIRED", "message": f"Needs one of the roles: {', '.join(wanted)}."})
    needs_evidence = spec.get("evidence", "none") == "required" or spec["decision"] == "external_evidence"
    if decision == "granted" and needs_evidence and not (evidence or "").strip():
        reasons.append({"code": "EVIDENCE_REQUIRED",
                        "message": "This approval documents a decision made elsewhere and needs an evidence reference."})
    if not spec.get("self_approval", False) and requester_id and requester_id == actor_id \
            and spec["decision"] != "acknowledgement":
        reasons.append({"code": "SELF_APPROVAL", "message": "The requester cannot approve their own request."})
    return reasons
