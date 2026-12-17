"""Groq LLM fix applicability reasoner with retries, model fallback, and safe JSON parsing."""

import json
import logging
import re
from typing import Any, Optional

from groq import APIConnectionError, APIError, APITimeoutError, AsyncGroq, BadRequestError, RateLimitError

from app.config import settings
from app.models import IncidentRequest, MatchedIncidentSummary

logger = logging.getLogger(__name__)


class LLMServiceError(Exception):
    """Raised when both primary and fallback Groq models fail at the API level."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


SYSTEM_PROMPT = """You are an expert SRE Incident Memory Agent. Your job is NOT simple similarity search; you perform strict FIX APPLICABILITY REASONING using verified incident memory from Hindsight.

CRITICAL RULES:
1. TRUST BOUNDARY:
   - Only incidents with verified_status == "verified" count as trusted evidence.
   - Incidents with verified_status == "unverified" are unconfirmed observations and MUST NOT be treated as proven fixes. Never return applies="yes" based solely on unverified incidents.
2. COMPARE CONDITIONS BEFORE RECOMMENDING:
   - Compare service, version, region, load, config, symptoms, and key log lines between the incoming incident and each recalled incident.
   - Look closely for "looks similar but isn't" traps: the same service + same high-level symptom (e.g. 5xx spike) can have a completely different root cause due to a different version, config flag, or log error signature.
3. RESPECT FAILED ATTEMPTS:
   - Check fixes_that_failed on recalled incidents. Never recommend a fix that failed under matching conditions; explicitly warn why that fix failed.
4. APPLICABILITY VERDICT ("yes" | "partly" | "no"):
   - "yes": A verified past incident has matching root cause, log signature, and compatible environment conditions (service, version, config, load).
   - "partly": A verified past incident is related, but key conditions (region, load, version, or config) differ enough that the fix must be adapted or verified before rollout.
   - "no": No verified past match exists, memory was disabled/empty, the recalled fix failed under these conditions, OR the recalled incident looks similar on the surface but differs in version/config/logs (different root cause) so the old fix does NOT apply.

OUTPUT FORMAT:
Return ONLY a single valid JSON object with these exact keys:
{
  "applies": "yes" | "partly" | "no",
  "recommended_fix": "string - concise summary of the actionable fix or diagnostic next step",
  "recommended_steps": ["step 1", "step 2", "step 3"],
  "reasoning": "string - clear explanation referencing verified vs unverified status, failed fixes if any, and why the past fix does or does not apply",
  "differences_in_conditions": ["string", "..."],
  "naive_rag_trap": "string or null - ONLY when at least one VERIFIED incident exists in matched_incidents AND applies is 'no' or 'partly' due to version/config/root-cause mismatch, state in 1 sentence what a plain similarity-search RAG bot would wrongly recommend and why; otherwise null",
  "confidence": 0.0 to 1.0
}
"""


def _strip_think_and_fences(raw: str) -> str:
    """Remove <think>...</think> reasoning blocks and markdown code fences."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return cleaned


def _extract_json_object(raw: str) -> dict[str, Any]:
    """Parse JSON robustly, extracting the outermost {...} object if extra text surrounds it."""
    cleaned = _strip_think_and_fences(raw)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = cleaned[start : end + 1]
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("Response did not contain a valid JSON object.")


def _validate_reasoning_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize and validate fields returned by the LLM."""
    applies = str(data.get("applies", "no")).strip().lower()
    if applies not in {"yes", "partly", "no"}:
        applies = "no"

    recommended_fix = str(data.get("recommended_fix", "")).strip()
    if not recommended_fix:
        recommended_fix = "Investigate live logs, recent deploys, and dependency health before applying changes."

    steps_raw = data.get("recommended_steps", [])
    if isinstance(steps_raw, list):
        recommended_steps = [str(s).strip() for s in steps_raw if str(s).strip()][:3]
    else:
        recommended_steps = []
    if not recommended_steps:
        parts = [p.strip() for p in re.split(r";|\.\s+(?=[A-Z])", recommended_fix) if p.strip()]
        recommended_steps = parts[:3] or [recommended_fix]

    reasoning = str(data.get("reasoning", "")).strip()
    if not reasoning:
        reasoning = "Insufficient structured reasoning returned; review matched incident conditions manually."

    diffs_raw = data.get("differences_in_conditions", [])
    if isinstance(diffs_raw, list):
        differences = [str(item).strip() for item in diffs_raw if str(item).strip()]
    elif isinstance(diffs_raw, str) and diffs_raw.strip():
        differences = [diffs_raw.strip()]
    else:
        differences = []

    naive_rag_trap_raw = data.get("naive_rag_trap")
    naive_rag_trap = (
        str(naive_rag_trap_raw).strip()
        if naive_rag_trap_raw and str(naive_rag_trap_raw).strip().lower() not in {"null", "none", "n/a"}
        else None
    )

    try:
        confidence = float(data.get("confidence", 0.4))
    except (TypeError, ValueError):
        confidence = 0.4
    confidence = round(max(0.0, min(1.0, confidence)), 2)

    return {
        "applies": applies,
        "recommended_fix": recommended_fix,
        "recommended_steps": recommended_steps,
        "reasoning": reasoning,
        "differences_in_conditions": differences,
        "naive_rag_trap": naive_rag_trap,
        "confidence": confidence,
    }


def _finalize_verdict(
    result: dict[str, Any],
    request: IncidentRequest,
    matched_incidents: list[MatchedIncidentSummary],
    use_memory: bool,
) -> dict[str, Any]:
    """Enforce trust boundaries, condition matrix, and crisp verdict_category classification."""
    verified_count = sum(1 for m in matched_incidents if m.verified_status == "verified")
    result["condition_matrix"] = build_condition_matrix(request, matched_incidents)

    if not result.get("recommended_steps"):
        parts = [p.strip() for p in re.split(r";|\.\s+(?=[A-Z])", result["recommended_fix"]) if p.strip()]
        result["recommended_steps"] = parts[:3] or [result["recommended_fix"]]

    if not use_memory or not matched_incidents:
        result["applies"] = "no"
        result["verdict_category"] = "no_memory"
        result["naive_rag_trap"] = None
        result["confidence"] = min(result["confidence"], 0.45)
    elif verified_count == 0:
        # Only unverified matches exist: caution users clearly without falsely claiming a version/config trap.
        result["applies"] = "partly" if result["applies"] == "yes" else result["applies"]
        result["verdict_category"] = "unverified_caution"
        result["naive_rag_trap"] = None
        result["confidence"] = min(result["confidence"], 0.55)
    elif result["applies"] == "yes":
        critical_dims = {"service", "version", "region", "config", "dependency"}
        has_differs = any(
            row.get("status") == "mismatch" and row.get("dimension", "").lower() in critical_dims
            for row in result["condition_matrix"]
        )
        if has_differs:
            result["applies"] = "partly"
            result["verdict_category"] = "partly_applicable"
            result["confidence"] = round(max(0.0, result["confidence"] - 0.12), 2)
            result["naive_rag_trap"] = None
        else:
            result["verdict_category"] = "verified_match"
            result["naive_rag_trap"] = None
        # Keep a Key Differences note if Load differed slightly while staying within tolerance.
        load_row = next((r for r in result["condition_matrix"] if r.get("dimension") == "Load"), None)
        if load_row and load_row.get("status") == "match":
            in_load = str(load_row.get("incoming", "")).strip()
            rec_load = str(load_row.get("recalled", "")).split(" (", 1)[0].strip()
            if in_load.lower() != rec_load.lower():
                note = f"Load within 20% tolerance: incoming '{in_load}' vs '{rec_load}'"
                if not any("load" in d.lower() for d in result.get("differences_in_conditions", [])):
                    result.setdefault("differences_in_conditions", []).append(note)
    elif result["applies"] == "partly":
        result["verdict_category"] = "partly_applicable"
    else:
        result["verdict_category"] = "condition_mismatch_trap"

    return result


def _load_within_tolerance(incoming_load: str, recalled_load: str) -> bool:
    """Return True if traffic level label matches and any rps numbers are within 20%."""
    in_norm = incoming_load.strip().lower()
    rec_norm = recalled_load.strip().lower()
    in_label_m = re.match(r"^\s*([a-z]+)", in_norm)
    rec_label_m = re.match(r"^\s*([a-z]+)", rec_norm)
    if not in_label_m or not rec_label_m or in_label_m.group(1) != rec_label_m.group(1):
        return False

    in_rps_m = re.search(r"(\d+(?:\.\d+)?)\s*rps", in_norm)
    rec_rps_m = re.search(r"(\d+(?:\.\d+)?)\s*rps", rec_norm)
    if in_rps_m and rec_rps_m:
        a = float(in_rps_m.group(1))
        b = float(rec_rps_m.group(1))
        denom = max(a, b)
        return denom == 0 or (abs(a - b) / denom) <= 0.20
    return not in_rps_m and not rec_rps_m


def build_condition_matrix(
    request: IncidentRequest,
    matched_incidents: list[MatchedIncidentSummary],
) -> list[dict[str, str]]:
    """Build an exact side-by-side comparison matrix against the top recalled incident."""
    if not matched_incidents:
        return []
    top = matched_incidents[0]
    if not top.environment:
        return []

    rows: list[dict[str, str]] = []
    checks = [
        ("Service", request.environment.service, str(top.environment.get("service", "-"))),
        ("Version", request.environment.version, str(top.environment.get("version", "-"))),
        ("Region", request.environment.region, str(top.environment.get("region", "-"))),
        ("Load", request.environment.load, str(top.environment.get("load", "-"))),
        ("Config", request.environment.config or "default", str(top.environment.get("config") or "default")),
    ]
    for dim, incoming_val, recalled_val in checks:
        in_norm = incoming_val.strip().lower()
        rec_norm = recalled_val.strip().lower()
        if in_norm == rec_norm:
            status = "match"
        elif dim == "Load" and _load_within_tolerance(incoming_val, recalled_val):
            status = "match"
        elif in_norm and rec_norm and (in_norm in rec_norm or rec_norm in in_norm):
            status = "partial"
        else:
            status = "mismatch"
        rows.append(
            {
                "dimension": dim,
                "incoming": incoming_val,
                "recalled": f"{recalled_val} ({top.incident_id})",
                "status": status,
            }
        )
    return rows


def _build_user_prompt(
    request: IncidentRequest,
    matched_incidents: list[MatchedIncidentSummary],
    hindsight_reflection: Optional[str],
    use_memory: bool,
) -> str:
    """Build the comparison prompt containing the incoming incident and Hindsight memories."""
    incoming_payload = {
        "title": request.title,
        "symptoms": request.symptoms,
        "logs": request.logs,
        "environment": request.environment.model_dump(),
    }
    if not use_memory:
        memory_section = "MEMORY STATUS: Disabled (use_memory=false). No past incidents were recalled from Hindsight."
    elif not matched_incidents:
        memory_section = "MEMORY STATUS: Empty / No matching past incidents recalled from Hindsight."
    else:
        serialized_matches = [m.model_dump() for m in matched_incidents]
        memory_section = (
            f"RECALLED HINDSIGHT INCIDENTS ({len(serialized_matches)}):\n"
            f"{json.dumps(serialized_matches, indent=2)}"
        )
        if hindsight_reflection:
            memory_section += f"\n\nHINDSIGHT REFLECT SYNTHESIS:\n{hindsight_reflection}"

    return (
        f"INCOMING INCIDENT:\n{json.dumps(incoming_payload, indent=2)}\n\n"
        f"{memory_section}\n\n"
        "Compare the incoming incident against the recalled memory (if any) and return the JSON verdict."
    )


def _safe_deterministic_fallback(
    request: IncidentRequest,
    matched_incidents: list[MatchedIncidentSummary],
    use_memory: bool,
    reason: str,
) -> dict[str, Any]:
    """Deterministic safe fallback when LLM returns malformed JSON across all retries."""
    verified_matches = [m for m in matched_incidents if m.verified_status == "verified"]
    if not use_memory or not verified_matches:
        return {
            "applies": "no",
            "recommended_fix": (
                f"Inspect {request.environment.service} ({request.environment.version}) logs, recent config changes, "
                "and downstream dependencies; no verified Hindsight incident fix is available yet."
            ),
            "reasoning": (
                f"Fallback reasoning activated ({reason}). "
                + ("Memory lookup was disabled." if not use_memory else "No engineer-verified past matches were found.")
            ),
            "differences_in_conditions": ["No verified historical baseline available for automated comparison."],
            "condition_matrix": build_condition_matrix(request, matched_incidents),
            "naive_rag_trap": None,
            "confidence": 0.25,
            "model_used": "deterministic-fallback",
            "warning": f"LLM returned malformed JSON after retries; used safe fallback ({reason}).",
        }

    top = verified_matches[0]
    same_service = top.environment.get("service") == request.environment.service
    same_version = top.environment.get("version") == request.environment.version
    diffs = []
    for key in ("service", "version", "region", "load", "config"):
        in_val = getattr(request.environment, key, "")
        old_val = top.environment.get(key, "")
        if str(in_val) != str(old_val):
            diffs.append(f"{key}: incoming='{in_val}' vs {top.incident_id}='{old_val}'")

    applies = "partly" if same_service and not same_version else ("yes" if same_service and same_version else "no")
    return {
        "applies": applies,
        "recommended_fix": top.fix_that_worked or "Verify conditions against matched incident before applying fix.",
        "reasoning": (
            f"Safe fallback compared incoming {request.environment.service} against verified {top.incident_id}. "
            f"LLM JSON parsing failed ({reason})."
        ),
        "differences_in_conditions": diffs or ["Environment fields match closely."],
        "condition_matrix": build_condition_matrix(request, matched_incidents),
        "naive_rag_trap": None,
        "confidence": 0.45 if applies != "no" else 0.3,
        "model_used": "deterministic-fallback",
        "warning": f"LLM returned malformed JSON after retries; used safe fallback ({reason}).",
    }


class GroqReasoner:
    """Calls Groq models with retry, fallback, and safe JSON parsing."""

    def __init__(self) -> None:
        self._client: Optional[AsyncGroq] = None

    @property
    def client(self) -> AsyncGroq:
        if self._client is None:
            self._client = AsyncGroq(api_key=settings.groq_api_key, timeout=35.0)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def _invoke_model(
        self,
        model: str,
        user_prompt: str,
        use_json_mode: bool,
    ) -> str:
        """Invoke a Groq chat completion model with optional JSON response_format."""
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.15,
            "max_tokens": 1400,
        }
        if use_json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        resp = await self.client.chat.completions.create(**kwargs)
        content = resp.choices[0].message.content if resp.choices else ""
        return content or ""

    async def reason(
        self,
        request: IncidentRequest,
        matched_incidents: list[MatchedIncidentSummary],
        hindsight_reflection: Optional[str],
        use_memory: bool,
    ) -> dict[str, Any]:
        """Run fix applicability reasoning with primary -> fallback Groq models and safe fallback."""
        user_prompt = _build_user_prompt(
            request=request,
            matched_incidents=matched_incidents,
            hindsight_reflection=hindsight_reflection,
            use_memory=use_memory,
        )

        attempts: list[tuple[str, bool]] = [
            (settings.primary_model, True),
            (settings.primary_model, False),
            (settings.fallback_model, True),
            (settings.fallback_model, False),
            ("qwen/qwen3.8-27b", False),
        ]

        api_errors: list[str] = []
        parse_errors: list[str] = []

        for model, json_mode in attempts:
            try:
                raw_text = await self._invoke_model(model, user_prompt, json_mode)
            except BadRequestError as exc:
                # Handles Groq function-calling / json_validate_failed 400 errors by retrying without json_object or falling back.
                msg = f"{model} (json_mode={json_mode}) BadRequestError: {exc}"
                logger.warning(msg)
                api_errors.append(msg)
                continue
            except (RateLimitError, APITimeoutError, APIConnectionError, APIError) as exc:
                msg = f"{model} API error: {exc}"
                logger.warning(msg)
                api_errors.append(msg)
                continue
            except Exception as exc:
                msg = f"{model} unexpected error: {exc}"
                logger.warning(msg)
                api_errors.append(msg)
                continue

            try:
                parsed = _extract_json_object(raw_text)
                validated = _validate_reasoning_payload(parsed)
                validated["model_used"] = model
                validated["warning"] = (
                    f"Fallback model {model} used." if model != settings.primary_model else None
                )
                return _finalize_verdict(validated, request, matched_incidents, use_memory)
            except (ValueError, json.JSONDecodeError) as exc:
                msg = f"{model} malformed JSON: {exc}"
                logger.warning(msg)
                parse_errors.append(msg)
                continue

        if parse_errors:
            fallback_res = _safe_deterministic_fallback(
                request=request,
                matched_incidents=matched_incidents,
                use_memory=use_memory,
                reason="; ".join(parse_errors[-2:]),
            )
            return _finalize_verdict(fallback_res, request, matched_incidents, use_memory)

        raise LLMServiceError(
            "Groq LLM failure on both primary "
            f"({settings.primary_model}) and fallback ({settings.fallback_model}): "
            + " | ".join(api_errors[-2:])
        )


groq_reasoner = GroqReasoner()
