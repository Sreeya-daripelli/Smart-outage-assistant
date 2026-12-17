"""Hindsight Cloud memory integration using the official hindsight-client SDK."""

import asyncio
import json
import logging
import re
from typing import Optional

import aiohttp
import hindsight_client_api.exceptions as hs_exc
from hindsight_client import Hindsight

from app.config import settings
from app.models import (
    EnvironmentInfo,
    FailedFixAttempt,
    IncidentRecord,
    IncidentRequest,
    MatchedIncidentSummary,
    NecessaryCondition,
)
from app.store import incident_store

logger = logging.getLogger(__name__)


class HindsightError(Exception):
    """Base exception for Hindsight Cloud integration failures."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class HindsightAuthError(HindsightError):
    """Raised when Hindsight API returns 401 Unauthorized or 403 Forbidden."""

    def __init__(self, message: str = "Hindsight authentication failed (401/403). Check HINDSIGHT_API_KEY.") -> None:
        super().__init__(message, status_code=401)


class HindsightQuotaError(HindsightError):
    """Raised when Hindsight API returns 402 Payment Required / quota exceeded."""

    def __init__(self, message: str = "Hindsight quota or billing limit reached (402). Check your Hindsight Cloud plan.") -> None:
        super().__init__(message, status_code=402)


class HindsightTimeoutError(HindsightError):
    """Raised when a Hindsight Cloud request times out or cannot connect."""

    def __init__(self, message: str = "Hindsight Cloud request timed out. Please retry shortly.") -> None:
        super().__init__(message, status_code=504)


def build_hindsight_client(timeout: float = 45.0) -> Hindsight:
    """Create a configured Hindsight SDK client."""
    return Hindsight(
        base_url=settings.hindsight_base_url,
        api_key=settings.hindsight_api_key,
        timeout=timeout,
    )


def _translate_exception(exc: Exception, operation: str) -> HindsightError:
    """Map SDK/network exceptions into clear HTTP-friendly Hindsight errors."""
    if isinstance(exc, (hs_exc.UnauthorizedException, hs_exc.ForbiddenException)):
        return HindsightAuthError(
            f"Hindsight {operation} failed: invalid or unauthorized API key (status {getattr(exc, 'status', 401)})."
        )
    if isinstance(exc, hs_exc.ApiException):
        status = getattr(exc, "status", 502) or 502
        if status == 402:
            return HindsightQuotaError(
                f"Hindsight {operation} blocked (402 Payment Required / quota exceeded)."
            )
        if status in (401, 403):
            return HindsightAuthError(
                f"Hindsight {operation} unauthorized (status {status}). Verify HINDSIGHT_API_KEY."
            )
        if status in (408, 504):
            return HindsightTimeoutError(f"Hindsight {operation} timed out (status {status}).")
        return HindsightError(
            f"Hindsight {operation} API error (status {status}): {getattr(exc, 'reason', str(exc))}",
            status_code=502,
        )
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, aiohttp.ServerTimeoutError)):
        return HindsightTimeoutError(f"Hindsight {operation} timed out waiting for Hindsight Cloud.")
    if isinstance(exc, aiohttp.ClientError):
        return HindsightTimeoutError(f"Hindsight {operation} network error: {exc}")
    return HindsightError(f"Hindsight {operation} failed: {exc}", status_code=502)


def format_incident_for_hindsight(incident: IncidentRecord) -> str:
    """Format an incident into rich structured text for Hindsight fact & entity extraction."""
    env = incident.environment
    logs_block = "\n".join(f"  - {line}" for line in incident.key_log_lines) or "  - (none)"
    if incident.fixes_that_failed:
        failed_block = "\n".join(
            f"  - FAILED FIX: {f.fix} | WHY FAILED: {f.why_failed} | CONDITIONS: {f.conditions or 'same env'}"
            for f in incident.fixes_that_failed
        )
    else:
        failed_block = "  - (none recorded)"

    deps_str = json.dumps(env.dependencies) if env.dependencies else "{}"
    conds_str = (
        json.dumps([c.model_dump() for c in incident.necessary_conditions])
        if incident.necessary_conditions
        else "[]"
    )
    resolution_text = incident.resolution or incident.fix_that_worked or "none verified yet"

    return (
        f"[INCIDENT_ID: {incident.id}]\n"
        f"Title: {incident.title}\n"
        f"Outcome: {incident.outcome}\n"
        f"Verified Status: {incident.verified_status} "
        f"({'TRUSTED human-engineer verified outcome' if incident.verified_status == 'verified' else 'UNVERIFIED new incident - do NOT treat as trusted fix'})\n"
        f"Timestamp: {incident.timestamp}\n"
        f"Environment:\n"
        f"  - Service: {env.service}\n"
        f"  - Version: {env.version}\n"
        f"  - Region: {env.region}\n"
        f"  - Load: {env.load}\n"
        f"  - Config: {env.config or 'default'}\n"
        f"  - Dependencies: {deps_str}\n"
        f"Symptoms: {incident.symptoms}\n"
        f"Key Log Lines:\n{logs_block}\n"
        f"Root Cause: {incident.root_cause or 'under investigation'}\n"
        f"Resolution: {resolution_text}\n"
        f"Fix That Worked: {incident.fix_that_worked or 'none verified yet'}\n"
        f"Fixes That Failed:\n{failed_block}\n"
        f"Necessary Conditions (JSON): {conds_str}\n"
    )


def parse_incident_from_hindsight(
    doc_id: str, original_text: str, metadata: Optional[dict] = None
) -> Optional[IncidentRecord]:
    """Reconstruct an IncidentRecord from the structured document retained in Hindsight Cloud."""
    if not original_text or "-feedback-" in doc_id or "-guardrail-" in doc_id:
        return None

    lines = original_text.splitlines()
    title = ""
    outcome = "unverified"
    verified_status = "unverified"
    timestamp = ""
    service = ""
    version = "unknown"
    region = "unknown"
    load = "normal"
    config = ""
    dependencies: dict[str, str] = {}
    symptoms = ""
    root_cause = ""
    resolution = ""
    fix_that_worked = ""
    key_log_lines: list[str] = []
    fixes_that_failed: list[FailedFixAttempt] = []
    necessary_conditions: list[NecessaryCondition] = []
    section = ""

    for raw in lines:
        line = raw.strip()
        if line.startswith("Title:"):
            title = line[len("Title:") :].strip()
            section = ""
        elif line.startswith("Outcome:"):
            val = line[len("Outcome:") :].strip()
            if val in {"verified_success", "verified_failed", "unverified"}:
                outcome = val
            section = ""
        elif line.startswith("Verified Status:"):
            verified_status = "verified" if line[len("Verified Status:") :].strip().startswith("verified") else "unverified"
            section = ""
        elif line.startswith("Timestamp:"):
            timestamp = line[len("Timestamp:") :].strip()
            section = ""
        elif line == "Environment:":
            section = "env"
        elif line.startswith("Symptoms:"):
            symptoms = line[len("Symptoms:") :].strip()
            section = ""
        elif line == "Key Log Lines:":
            section = "logs"
        elif line.startswith("Root Cause:"):
            rc = line[len("Root Cause:") :].strip()
            root_cause = "" if rc == "under investigation" else rc
            section = ""
        elif line.startswith("Resolution:"):
            res = line[len("Resolution:") :].strip()
            resolution = "" if res == "none verified yet" else res
            section = ""
        elif line.startswith("Fix That Worked:"):
            fx = line[len("Fix That Worked:") :].strip()
            fix_that_worked = "" if fx == "none verified yet" else fx
            section = ""
        elif line == "Fixes That Failed:":
            section = "failed"
        elif line.startswith("Necessary Conditions (JSON):"):
            raw_json = line[len("Necessary Conditions (JSON):") :].strip()
            try:
                parsed_conds = json.loads(raw_json)
                if isinstance(parsed_conds, list):
                    necessary_conditions = [NecessaryCondition.model_validate(c) for c in parsed_conds]
            except Exception:
                pass
            section = ""
        elif section == "env" and line.startswith("- "):
            item = line[2:]
            if item.startswith("Service:"):
                service = item[len("Service:") :].strip()
            elif item.startswith("Version:"):
                version = item[len("Version:") :].strip()
            elif item.startswith("Region:"):
                region = item[len("Region:") :].strip()
            elif item.startswith("Load:"):
                load = item[len("Load:") :].strip()
            elif item.startswith("Config:"):
                cfg = item[len("Config:") :].strip()
                config = "" if cfg == "default" else cfg
            elif item.startswith("Dependencies:"):
                raw_deps = item[len("Dependencies:") :].strip()
                try:
                    parsed_deps = json.loads(raw_deps)
                    if isinstance(parsed_deps, dict):
                        dependencies = {str(k): str(v) for k, v in parsed_deps.items()}
                except Exception:
                    pass
        elif section == "logs" and line.startswith("- "):
            log_line = line[2:].strip()
            if log_line != "(none)":
                key_log_lines.append(log_line)
        elif section == "failed" and line.startswith("- FAILED FIX:"):
            match = re.match(
                r"^- FAILED FIX:\s*(.*?)\s*\|\s*WHY FAILED:\s*(.*?)\s*\|\s*CONDITIONS:\s*(.*)$",
                line,
            )
            if match:
                fixes_that_failed.append(
                    FailedFixAttempt(
                        fix=match.group(1).strip(),
                        why_failed=match.group(2).strip(),
                        conditions=match.group(3).strip(),
                    )
                )

    meta = metadata or {}
    service = service or str(meta.get("service", "")).strip()
    if not service or not title:
        return None

    return IncidentRecord(
        id=doc_id,
        title=title,
        symptoms=symptoms or title,
        key_log_lines=key_log_lines,
        environment=EnvironmentInfo(
            service=service,
            version=version or str(meta.get("version", "unknown")),
            region=region or str(meta.get("region", "unknown")),
            load=load or str(meta.get("load", "normal")),
            config=config,
            dependencies=dependencies,
        ),
        root_cause=root_cause,
        resolution=resolution or fix_that_worked,
        fix_that_worked=fix_that_worked or resolution,
        fixes_that_failed=fixes_that_failed,
        necessary_conditions=necessary_conditions,
        outcome=outcome,  # type: ignore[arg-type]
        verified_status="verified" if verified_status == "verified" else "unverified",
        timestamp=timestamp or str(meta.get("timestamp", "")),
    )


def _incident_tags(incident: IncidentRecord) -> list[str]:
    """Generate consistent Hindsight tags for filtering and provenance."""
    return [
        f"incident:{incident.id}",
        f"status:{incident.verified_status}",
        f"service:{incident.environment.service}",
        f"region:{incident.environment.region}",
    ]


def _incident_metadata(incident: IncidentRecord) -> dict[str, str]:
    """Generate string-only metadata dict accepted by Hindsight retain."""
    return {
        "incident_id": incident.id,
        "title": incident.title[:200],
        "service": incident.environment.service,
        "version": incident.environment.version,
        "region": incident.environment.region,
        "load": incident.environment.load,
        "verified_status": incident.verified_status,
        "timestamp": incident.timestamp,
    }


class HindsightMemoryManager:
    """Manages Hindsight bank lifecycle, retain, recall, reflect, and feedback learning."""

    def __init__(self, client: Optional[Hindsight] = None) -> None:
        self._client = client

    @property
    def client(self) -> Hindsight:
        if self._client is None:
            self._client = build_hindsight_client()
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def ensure_bank(self) -> None:
        """Idempotently configure the SRE incident memory bank in Hindsight."""
        try:
            await self.client.acreate_bank(
                bank_id=settings.hindsight_bank_id,
                name="AI Incident Memory Agent",
                mission=(
                    "Store SRE production incidents, environment conditions (service, version, region, load, config), "
                    "root causes, verified fixes that worked, and failed fix attempts with why they failed. "
                    "Only engineer-verified outcomes are trusted solutions."
                ),
                retain_mission=(
                    "Extract exact service names, versions, regions, configuration flags, error log signatures, "
                    "root causes, verified fixes that worked, fixes that failed and why, and verified_status."
                ),
                reflect_mission=(
                    "Compare incoming incident conditions against verified past incidents, highlight exact version/config "
                    "mismatches where an old fix does NOT apply, and warn against previously failed fixes."
                ),
            )
        except Exception as exc:
            # Bank creation may return conflict if already configured or succeed idempotently.
            if isinstance(exc, hs_exc.ApiException) and getattr(exc, "status", None) == 409:
                return
            raise _translate_exception(exc, "create_bank") from exc

    async def retain_incident(self, incident: IncidentRecord) -> None:
        """Persist or update an incident document in Hindsight Cloud and local ledger."""
        content = format_incident_for_hindsight(incident)
        try:
            await self.client.aretain(
                bank_id=settings.hindsight_bank_id,
                content=content,
                timestamp=incident.timestamp,
                context=(
                    f"SRE incident {incident.id} for service {incident.environment.service} "
                    f"(verified_status={incident.verified_status})."
                ),
                document_id=incident.id,
                metadata=_incident_metadata(incident),
                tags=_incident_tags(incident),
                update_mode="replace",
            )
        except Exception as exc:
            raise _translate_exception(exc, "retain") from exc

        await incident_store.upsert(incident)

    async def retain_feedback(
        self,
        incident: IncidentRecord,
        fix_applied: str,
        outcome: str,
        notes: str,
    ) -> tuple[IncidentRecord, Optional[str]]:
        """Record engineer feedback on an incident and write incident, feedback, and learned guardrails to Hindsight."""
        learned_guardrail: Optional[str] = None

        if outcome == "worked":
            incident.fix_that_worked = fix_applied
            incident.resolution = fix_applied
            if notes and not incident.root_cause:
                incident.root_cause = notes
            incident.outcome = "verified_success"
            incident.verified_status = "verified"
        else:
            why_text = notes or "Engineer marked fix as failed under these environment conditions."
            cond_text = (
                f"service={incident.environment.service}, version={incident.environment.version}, "
                f"region={incident.environment.region}, load={incident.environment.load}, "
                f"config={incident.environment.config or 'default'}"
            )
            incident.fixes_that_failed.append(
                FailedFixAttempt(
                    fix=fix_applied,
                    why_failed=why_text,
                    conditions=cond_text,
                )
            )
            # An engineer-verified failure is trusted negative evidence in memory.
            incident.outcome = "verified_failed" if not incident.fix_that_worked else "verified_success"
            incident.verified_status = "verified"
            learned_guardrail = (
                f"GUARDRAIL ({incident.environment.service} {incident.environment.version}): "
                f"Do NOT apply '{fix_applied}' when {incident.environment.config or 'conditions match'} — "
                f"failed in {incident.id}: {why_text}"
            )

        # 1) Replace the incident document in Hindsight so its verified_status and fix history stay authoritative.
        await self.retain_incident(incident)

        # 2) Also retain a dedicated feedback learning document so TEMPR recall strongly surfaces the outcome.
        fb_doc_id = f"{incident.id}-feedback-{len(incident.fixes_that_failed) + (1 if outcome == 'worked' else 0)}"
        fb_content = (
            f"[ENGINEER FEEDBACK FOR {incident.id}]\n"
            f"Service: {incident.environment.service} | Version: {incident.environment.version} | "
            f"Region: {incident.environment.region} | Load: {incident.environment.load} | "
            f"Config: {incident.environment.config or 'default'}\n"
            f"Symptoms: {incident.symptoms}\n"
            f"Fix Applied: {fix_applied}\n"
            f"Engineer Verified Outcome: {outcome.upper()}\n"
            f"Engineer Notes / Why: {notes or ('Confirmed fix resolved the incident.' if outcome == 'worked' else 'Fix did not resolve the incident.')}\n"
        )
        try:
            await self.client.aretain(
                bank_id=settings.hindsight_bank_id,
                content=fb_content,
                context=(
                    f"Human SRE verification feedback for {incident.id}: "
                    f"fix '{fix_applied}' {outcome} on {incident.environment.service} {incident.environment.version}."
                ),
                document_id=fb_doc_id,
                metadata={
                    "incident_id": incident.id,
                    "outcome": outcome,
                    "service": incident.environment.service,
                    "version": incident.environment.version,
                    "verified_status": "verified",
                },
                tags=[
                    "feedback",
                    f"outcome:{outcome}",
                    "status:verified",
                    f"service:{incident.environment.service}",
                ],
                update_mode="replace",
            )

            # 3) On failed fixes, retain an explicit anti-pattern guardrail rule so future alerts avoid this trap.
            if learned_guardrail:
                rule_doc_id = f"{incident.id}-guardrail-{len(incident.fixes_that_failed)}"
                await self.client.aretain(
                    bank_id=settings.hindsight_bank_id,
                    content=learned_guardrail,
                    context=f"Learned anti-pattern guardrail from failed fix on {incident.id}.",
                    document_id=rule_doc_id,
                    metadata={
                        "incident_id": incident.id,
                        "type": "guardrail",
                        "service": incident.environment.service,
                        "verified_status": "verified",
                    },
                    tags=[
                        "guardrail",
                        "anti-pattern",
                        "status:verified",
                        f"service:{incident.environment.service}",
                    ],
                    update_mode="replace",
                )
        except Exception as exc:
            raise _translate_exception(exc, "retain feedback") from exc

        return incident, learned_guardrail

    async def recall_similar_incidents(
        self, request: IncidentRequest
    ) -> tuple[list[MatchedIncidentSummary], Optional[str]]:
        """Recall similar incidents from Hindsight using multi-strategy TEMPR search + optional reflect."""
        logs_preview = " | ".join(request.logs[:6]) if request.logs else "(no logs)"
        env = request.environment
        query = (
            f"Service: {env.service}, Version: {env.version}, Region: {env.region}, "
            f"Load: {env.load}, Config: {env.config or 'default'}. "
            f"Title: {request.title}. Symptoms: {request.symptoms}. Logs: {logs_preview}"
        )

        try:
            recall_resp = await self.client.arecall(
                bank_id=settings.hindsight_bank_id,
                query=query,
                budget="mid",
                max_tokens=4096,
                include_chunks=True,
                include_entities=True,
            )
        except hs_exc.NotFoundException:
            return [], None
        except Exception as exc:
            raise _translate_exception(exc, "recall") from exc

        results = getattr(recall_resp, "results", None) or []
        if not results:
            return [], None

        # Map Hindsight recalled chunks/facts back to distinct incident records.
        all_stored = await incident_store.list_all()
        by_id = {inc.id: inc for inc in all_stored}

        matched_map: dict[str, MatchedIncidentSummary] = {}
        unmapped_excerpts: list[str] = []

        for item in results:
            meta = getattr(item, "metadata", None) or {}
            doc_id = getattr(item, "document_id", None) or meta.get("incident_id")
            # Feedback & guardrail docs use "{incident_id}-feedback-N" / "{incident_id}-guardrail-N"
            if doc_id and "-feedback-" in doc_id:
                doc_id = doc_id.split("-feedback-")[0]
            elif doc_id and "-guardrail-" in doc_id:
                doc_id = doc_id.split("-guardrail-")[0]
            text = getattr(item, "text", "") or ""
            scores = getattr(item, "scores", None) or {}
            score = 0.0
            if isinstance(scores, dict) and scores:
                numeric_scores = [float(v) for v in scores.values() if isinstance(v, (int, float))]
                score = round(max(numeric_scores), 3) if numeric_scores else 0.0

            if not doc_id:
                # Fallback: check if INCIDENT_ID appears in recalled text
                for candidate_id in by_id:
                    if candidate_id in text:
                        doc_id = candidate_id
                        break

            if doc_id and doc_id in by_id:
                inc = by_id[doc_id]
                existing = matched_map.get(inc.id)
                if existing is None:
                    matched_map[inc.id] = MatchedIncidentSummary(
                        incident_id=inc.id,
                        title=inc.title,
                        similarity_score=score,
                        verified_status=inc.verified_status,
                        outcome=inc.outcome,
                        environment=inc.environment.model_dump(),
                        root_cause=inc.root_cause,
                        resolution=inc.resolution or inc.fix_that_worked,
                        fix_that_worked=inc.fix_that_worked,
                        fixes_that_failed=inc.fixes_that_failed,
                        necessary_conditions=inc.necessary_conditions,
                        recalled_excerpt=text[:380],
                    )
                else:
                    if score > existing.similarity_score:
                        existing.similarity_score = score
                    if text and text not in existing.recalled_excerpt and len(existing.recalled_excerpt) < 600:
                        existing.recalled_excerpt = f"{existing.recalled_excerpt} | {text[:220]}"
            elif text:
                unmapped_excerpts.append(text[:350])

        # Sort matched incidents: verified first, then highest similarity score.
        matched = sorted(
            matched_map.values(),
            key=lambda m: (1 if m.verified_status == "verified" else 0, m.similarity_score),
            reverse=True,
        )[:5]

        # If Hindsight returned facts without matching local store IDs, include a synthetic summary from Hindsight.
        if not matched and unmapped_excerpts:
            matched.append(
                MatchedIncidentSummary(
                    incident_id="HINDSIGHT-MEMORY",
                    title="Recalled Hindsight Memory Facts",
                    similarity_score=0.5,
                    verified_status="unverified",
                    environment={},
                    root_cause="",
                    fix_that_worked="",
                    fixes_that_failed=[],
                    recalled_excerpt=" | ".join(unmapped_excerpts[:3]),
                )
            )

        # Call Hindsight reflect to synthesize cross-incident verified vs failed patterns.
        reflection_text: Optional[str] = None
        if matched:
            reflect_query = (
                f"For incoming incident on {env.service} (version {env.version}, region {env.region}, "
                f"load {env.load}, config {env.config or 'default'}) with symptoms '{request.symptoms}', "
                "summarize only engineer-verified fixes, any condition mismatches, and any fixes that failed."
            )
            try:
                reflect_resp = await asyncio.wait_for(
                    self.client.areflect(
                        bank_id=settings.hindsight_bank_id,
                        query=reflect_query,
                        budget="low",
                    ),
                    timeout=18.0,
                )
                reflection_text = getattr(reflect_resp, "text", None) or None
            except Exception as exc:
                logger.warning("Optional Hindsight reflect skipped: %s", exc)

        return matched, reflection_text

    async def reset_memory(self) -> None:
        """Delete the Hindsight memory bank, clear local store, and recreate a clean bank."""
        try:
            await self.client.adelete_bank(bank_id=settings.hindsight_bank_id)
        except hs_exc.NotFoundException:
            pass
        except Exception as exc:
            raise _translate_exception(exc, "delete_bank") from exc

        await incident_store.clear()
        await self.ensure_bank()

    async def sync_from_hindsight(self) -> int:
        """Hydrate local incident store directly from Hindsight Cloud documents (e.g. on ephemeral hosts)."""
        try:
            docs_resp = await self.client.alist_documents(
                bank_id=settings.hindsight_bank_id, limit=100
            )
        except hs_exc.NotFoundException:
            return 0
        except Exception as exc:
            logger.warning("Could not list Hindsight documents for sync: %s", exc)
            return 0

        items = getattr(docs_resp, "items", None) or []
        incident_items = [
            item
            for item in items
            if getattr(item, "id", "")
            and "-feedback-" not in item.id
            and "-guardrail-" not in item.id
        ]
        if not incident_items:
            return 0

        sem = asyncio.Semaphore(5)

        async def _fetch_one(item) -> Optional[IncidentRecord]:
            async with sem:
                try:
                    doc = await self.client.documents.get_document(
                        bank_id=settings.hindsight_bank_id,
                        document_id=item.id,
                    )
                    return parse_incident_from_hindsight(
                        doc_id=item.id,
                        original_text=getattr(doc, "original_text", "") or "",
                        metadata=getattr(item, "document_metadata", None),
                    )
                except Exception as exc:
                    logger.warning("Failed syncing Hindsight document %s: %s", item.id, exc)
                    return None

        parsed_records = await asyncio.gather(*(_fetch_one(it) for it in incident_items))
        synced = 0
        for rec in parsed_records:
            if rec is not None:
                await incident_store.upsert(rec)
                synced += 1
        return synced


hindsight_memory = HindsightMemoryManager()
