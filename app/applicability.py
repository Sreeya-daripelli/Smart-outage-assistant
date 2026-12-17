"""Deterministic historical-resolution applicability decision engine.

Similarity scores from memory recall never prove that an old fix applies.
Instead, this module evaluates each hand-authored NecessaryCondition against
the current incident's fields, config flags, dependencies, and log evidence.
"""

from __future__ import annotations

import re
from typing import Any, Optional, Union

from app.models import (
    ApplicabilityAssessment,
    ConditionEvaluation,
    IncidentRequest,
    MatchedIncidentSummary,
    NecessaryCondition,
)

_VERSION_RE = re.compile(r"(\d+(?:\.\d+)+)")


def parse_config_kv(config_str: str) -> dict[str, str]:
    """Parse key=value pairs from an environment config string."""
    parsed: dict[str, str] = {}
    if not config_str:
        return parsed
    for token in re.split(r"[,;\n]+", config_str):
        part = token.strip()
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        k = key.strip().lower()
        v = value.strip()
        if k:
            parsed[k] = v
    return parsed


def _parse_version_tuple(raw: str) -> Optional[tuple[int, ...]]:
    """Extract a numeric version tuple (e.g. 'v2.4.1' -> (2, 4, 1))."""
    m = _VERSION_RE.search(str(raw))
    if not m:
        return None
    return tuple(int(part) for part in m.group(1).split("."))


def _parse_numeric(raw: str) -> Optional[float]:
    """Extract leading numeric scalar from strings like '80', '30s', or '120ms'."""
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)", str(raw))
    if not m:
        return None
    return float(m.group(1))


def _extract_field_value(request: IncidentRequest, field: str) -> Optional[str]:
    """Extract a field value from the current incident, returning None ONLY if omitted."""
    env = request.environment
    config_map = parse_config_kv(env.config)
    deps_map = {k.strip().lower(): str(v).strip() for k, v in env.dependencies.items() if str(v).strip()}

    if field == "environment.service":
        val = env.service.strip()
        return val if val and val.lower() != "unknown" else None
    if field == "environment.version":
        val = env.version.strip()
        return val if val and val.lower() != "unknown" else None
    if field == "environment.region":
        val = env.region.strip()
        return val if val and val.lower() != "unknown" else None
    if field == "environment.load":
        val = env.load.strip()
        return val if val and val.lower() != "unknown" else None
    if field == "environment.config":
        val = env.config.strip()
        return val if val else None

    if field.startswith("config."):
        key = field[len("config.") :].strip().lower()
        if key in config_map and config_map[key] != "":
            return config_map[key]
        if key in deps_map and deps_map[key] != "":
            return deps_map[key]
        return None

    if field.startswith("dependencies."):
        key = field[len("dependencies.") :].strip().lower()
        if key in deps_map and deps_map[key] != "":
            return deps_map[key]
        if key in config_map and config_map[key] != "":
            return config_map[key]
        return None

    if field == "logs":
        if not request.logs:
            return None
        return "\n".join(request.logs)

    if field == "logs_and_symptoms":
        combined = "\n".join(request.logs + ([request.symptoms] if request.symptoms else []))
        return combined.strip() or None

    # Allow extra environment attributes if explicitly supplied
    extra_val = getattr(env, field, None)
    if extra_val is not None and str(extra_val).strip() and str(extra_val).strip().lower() != "unknown":
        return str(extra_val).strip()
    return None


def _compare_values(
    operator: str,
    actual: str,
    expected: Union[str, int, float, list[str]],
) -> bool:
    """Evaluate a deterministic comparison operator against a provided field value."""
    actual_norm = actual.strip().lower()

    if operator == "eq":
        return actual_norm == str(expected).strip().lower()
    if operator == "not_eq":
        return actual_norm != str(expected).strip().lower()
    if operator == "in":
        options = [str(item).strip().lower() for item in (expected if isinstance(expected, list) else [expected])]
        for opt in options:
            if opt.endswith(".*") or opt.endswith(".x"):
                prefix = opt[:-1]
                if actual_norm.startswith(prefix):
                    return True
            elif actual_norm == opt:
                return True
        return False
    if operator in {"lt", "lte", "gt", "gte"}:
        # Compare as version tuples when expected contains dots (e.g. "6.2"), else numeric scalars.
        exp_str = str(expected).strip()
        if "." in exp_str and _parse_version_tuple(actual) and _parse_version_tuple(exp_str):
            a_ver = _parse_version_tuple(actual)
            e_ver = _parse_version_tuple(exp_str)
            assert a_ver is not None and e_ver is not None
            max_len = max(len(a_ver), len(e_ver))
            a_pad = a_ver + (0,) * (max_len - len(a_ver))
            e_pad = e_ver + (0,) * (max_len - len(e_ver))
            return {
                "lt": a_pad < e_pad,
                "lte": a_pad <= e_pad,
                "gt": a_pad > e_pad,
                "gte": a_pad >= e_pad,
            }[operator]

        a_num = _parse_numeric(actual)
        e_num = _parse_numeric(exp_str)
        if a_num is None or e_num is None:
            return False
        return {
            "lt": a_num < e_num,
            "lte": a_num <= e_num,
            "gt": a_num > e_num,
            "gte": a_num >= e_num,
        }[operator]
    if operator == "contains_any":
        needles = [str(item).strip().lower() for item in (expected if isinstance(expected, list) else [expected])]
        return any(needle in actual_norm for needle in needles if needle)
    if operator == "not_contains_any":
        needles = [str(item).strip().lower() for item in (expected if isinstance(expected, list) else [expected])]
        return all(needle not in actual_norm for needle in needles if needle)
    return False


def evaluate_condition(
    request: IncidentRequest,
    condition: NecessaryCondition,
) -> ConditionEvaluation:
    """Evaluate one NecessaryCondition against the incoming incident."""
    actual = _extract_field_value(request, condition.field)
    if actual is None:
        return ConditionEvaluation(
            condition_id=condition.id,
            description=condition.description,
            field=condition.field,
            operator=condition.operator,
            expected_value=condition.expected_value,
            actual_value=None,
            status="unknown",
            critical=condition.critical,
            detail=f"Omitted in current incident ({condition.field} not provided).",
            evidence_command=condition.evidence_command,
        )

    matched = _compare_values(condition.operator, actual, condition.expected_value)
    if matched:
        return ConditionEvaluation(
            condition_id=condition.id,
            description=condition.description,
            field=condition.field,
            operator=condition.operator,
            expected_value=condition.expected_value,
            actual_value=actual[:140],
            status="match",
            critical=condition.critical,
            detail=f"{condition.field} matches expected ({condition.operator} {condition.expected_value}).",
            evidence_command=condition.evidence_command,
        )

    status: str = "conflict" if condition.critical else "changed"
    prefix = "Critical conflict" if condition.critical else "Advisory change"
    return ConditionEvaluation(
        condition_id=condition.id,
        description=condition.description,
        field=condition.field,
        operator=condition.operator,
        expected_value=condition.expected_value,
        actual_value=actual[:140],
        status=status,  # type: ignore[arg-type]
        critical=condition.critical,
        detail=(
            f"{prefix}: current {condition.field}='{actual[:80]}' "
            f"does not satisfy {condition.operator} {condition.expected_value}."
        ),
        evidence_command=condition.evidence_command,
    )


def _candidate_outcome(candidate: MatchedIncidentSummary) -> str:
    """Normalize outcome from explicit outcome field or legacy verified_status."""
    if candidate.outcome in {"verified_success", "verified_failed"}:
        return candidate.outcome
    if candidate.verified_status == "verified":
        return "verified_success" if (candidate.resolution or candidate.fix_that_worked) else "verified_failed"
    return "unverified"


def _synthesize_default_conditions(candidate: MatchedIncidentSummary) -> list[NecessaryCondition]:
    """Build baseline conditions if an older stored incident lacks explicit necessary_conditions."""
    env = candidate.environment or {}
    conds: list[NecessaryCondition] = []
    if env.get("service"):
        conds.append(
            NecessaryCondition(
                id=f"{candidate.incident_id}-svc",
                description=f"Service is {env['service']}",
                field="environment.service",
                operator="eq",
                expected_value=str(env["service"]),
                critical=True,
            )
        )
    if env.get("version") and str(env["version"]).lower() != "unknown":
        conds.append(
            NecessaryCondition(
                id=f"{candidate.incident_id}-ver",
                description=f"App version matches {env['version']}",
                field="environment.version",
                operator="eq",
                expected_value=str(env["version"]),
                critical=True,
            )
        )
    return conds


def select_best_candidate(
    request: IncidentRequest,
    candidates: list[MatchedIncidentSummary],
) -> tuple[Optional[MatchedIncidentSummary], list[ConditionEvaluation]]:
    """Deterministically rank verified candidates by condition alignment (never similarity score)."""
    verified = [c for c in candidates if _candidate_outcome(c) != "unverified"]
    if not verified:
        return None, []

    best_candidate: Optional[MatchedIncidentSummary] = None
    best_evals: list[ConditionEvaluation] = []
    best_key: tuple[int, int, int, int, int] = (-1, -999, -1, -999, -1)

    req_service = request.environment.service.strip().lower()
    for cand in verified:
        conditions = cand.necessary_conditions or _synthesize_default_conditions(cand)
        evals = [evaluate_condition(request, cond) for cond in conditions]
        matches = sum(1 for e in evals if e.status == "match")
        conflicts = sum(1 for e in evals if e.status == "conflict")
        unknowns = sum(1 for e in evals if e.status == "unknown")
        same_service = 1 if str((cand.environment or {}).get("service", "")).strip().lower() == req_service else 0
        is_success = 1 if _candidate_outcome(cand) == "verified_success" else 0
        # Prefer same service -> zero/fewest conflicts -> most matches -> fewest unknowns -> verified_success
        rank_key = (same_service, -conflicts, matches, -unknowns, is_success)
        if rank_key > best_key:
            best_key = rank_key
            best_candidate = cand
            best_evals = evals

    return best_candidate, best_evals


def _collect_blocked_fixes(
    request: IncidentRequest,
    candidates: list[MatchedIncidentSummary],
) -> list[str]:
    """Gather failed fixes from matching-service verified incidents so they are never repeated."""
    req_service = request.environment.service.strip().lower()
    blocked: list[str] = []
    seen: set[str] = set()

    for cand in candidates:
        if _candidate_outcome(cand) == "unverified":
            continue
        cand_service = str((cand.environment or {}).get("service", "")).strip().lower()
        if cand_service and req_service and cand_service != req_service:
            continue
        for attempt in cand.fixes_that_failed:
            entry = f"[{cand.incident_id}] Do NOT apply '{attempt.fix}' — {attempt.why_failed}"
            if entry not in seen:
                seen.add(entry)
                blocked.append(entry)
        if _candidate_outcome(cand) == "verified_failed":
            failed_res = cand.resolution or cand.fix_that_worked
            if failed_res:
                entry = f"[{cand.incident_id}] Resolution '{failed_res}' failed verification."
                if entry not in seen:
                    seen.add(entry)
                    blocked.append(entry)
    return blocked


def evaluate_incident(
    request: IncidentRequest,
    candidates: list[MatchedIncidentSummary],
) -> ApplicabilityAssessment:
    """Run the deterministic applicability decision rules over Hindsight-recalled candidates."""
    blocked_fixes = _collect_blocked_fixes(request, candidates)
    selected, evals = select_best_candidate(request, candidates)

    if selected is None:
        return ApplicabilityAssessment(
            verdict="insufficient_evidence",
            verdict_reason=(
                "No verified historical incident exists in Hindsight memory for comparison."
                if not candidates
                else "Only unverified incident records were found; engineer verification is required before applying any fix."
            ),
            selected_incident_id=None,
            selected_incident_outcome=None,
            condition_evaluations=[],
            contradictions=[],
            evidence_gaps=[
                "Collect full error logs and dependency versions, then verify any attempted fix via engineer feedback."
            ],
            blocked_fixes=blocked_fixes,
        )

    outcome = _candidate_outcome(selected)
    contradictions = [e.detail for e in evals if e.status == "conflict"]
    unknown_evals = [e for e in evals if e.status == "unknown"]
    changed_evals = [e for e in evals if e.status == "changed"]

    evidence_gaps: list[str] = []
    for e in unknown_evals:
        gap = f"{e.description} ({e.field} missing)"
        if e.evidence_command:
            gap += f" — run: `{e.evidence_command}`"
        evidence_gaps.append(gap)
    for e in changed_evals:
        gap = f"Verify advisory condition change: {e.description} (current: {e.actual_value})"
        if e.evidence_command:
            gap += f" — check: `{e.evidence_command}`"
        evidence_gaps.append(gap)

    total = len(evals)
    if outcome == "verified_failed":
        return ApplicabilityAssessment(
            verdict="not_applicable",
            verdict_reason=f"Matched incident {selected.incident_id} has outcome verified_failed; its resolution must not be reused.",
            selected_incident_id=selected.incident_id,
            selected_incident_outcome=outcome,
            condition_evaluations=evals,
            contradictions=contradictions or [f"{selected.incident_id} resolution failed verification."],
            evidence_gaps=evidence_gaps,
            blocked_fixes=blocked_fixes,
        )

    if contradictions:
        return ApplicabilityAssessment(
            verdict="not_applicable",
            verdict_reason=(
                f"Critical condition conflict with verified {selected.incident_id}: "
                + contradictions[0]
            ),
            selected_incident_id=selected.incident_id,
            selected_incident_outcome=outcome,
            condition_evaluations=evals,
            contradictions=contradictions,
            evidence_gaps=evidence_gaps,
            blocked_fixes=blocked_fixes,
        )

    if total > 0 and len(unknown_evals) > (total / 2):
        return ApplicabilityAssessment(
            verdict="insufficient_evidence",
            verdict_reason=(
                f"Most necessary conditions ({len(unknown_evals)}/{total}) for {selected.incident_id} "
                "are unknown because required fields were omitted."
            ),
            selected_incident_id=selected.incident_id,
            selected_incident_outcome=outcome,
            condition_evaluations=evals,
            contradictions=[],
            evidence_gaps=evidence_gaps,
            blocked_fixes=blocked_fixes,
        )

    if unknown_evals or changed_evals:
        reasons = []
        if unknown_evals:
            reasons.append(f"{len(unknown_evals)} condition(s) omitted/unknown")
        if changed_evals:
            reasons.append(f"{len(changed_evals)} advisory condition(s) changed")
        return ApplicabilityAssessment(
            verdict="conditionally_applicable",
            verdict_reason=(
                f"No critical conflicts with {selected.incident_id}, but "
                + " and ".join(reasons)
                + "; verify evidence before applying."
            ),
            selected_incident_id=selected.incident_id,
            selected_incident_outcome=outcome,
            condition_evaluations=evals,
            contradictions=[],
            evidence_gaps=evidence_gaps,
            blocked_fixes=blocked_fixes,
        )

    return ApplicabilityAssessment(
        verdict="applicable",
        verdict_reason=(
            f"All {total} necessary conditions match verified incident {selected.incident_id} (verified_success)."
        ),
        selected_incident_id=selected.incident_id,
        selected_incident_outcome=outcome,
        condition_evaluations=evals,
        contradictions=[],
        evidence_gaps=[],
        blocked_fixes=blocked_fixes,
    )
