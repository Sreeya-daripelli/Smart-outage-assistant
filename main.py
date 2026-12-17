"""FastAPI entrypoint for the AI Incident Memory Agent."""

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.applicability import evaluate_incident
from app.config import settings
from app.hindsight_memory import HindsightError, hindsight_memory
from app.llm_reasoner import LLMServiceError, groq_reasoner
from app.models import (
    ApplicabilityAssessment,
    FeedbackRequest,
    FeedbackResponse,
    IncidentRecord,
    IncidentRequest,
    IncidentResponse,
)
from app.store import incident_store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Validate configuration, ensure the Hindsight bank exists, and hydrate from Hindsight if local cache is empty."""
    settings.validate()
    try:
        await hindsight_memory.ensure_bank()
        existing = await incident_store.list_all()
        if not existing:
            synced = await hindsight_memory.sync_from_hindsight()
            logger.info("Hydrated %d incidents from Hindsight Cloud on startup.", synced)
    except HindsightError as exc:
        logger.warning("Startup Hindsight bank check warning: %s", exc.message)
    yield
    await hindsight_memory.close()
    await groq_reasoner.close()


app = FastAPI(
    title="AI Incident Memory Agent",
    description="SRE Incident Memory Agent with Fix Applicability Reasoning powered by Hindsight and Groq.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.exception_handler(HindsightError)
async def hindsight_exception_handler(_request: Request, exc: HindsightError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.exception_handler(LLMServiceError)
async def llm_exception_handler(_request: Request, exc: LLMServiceError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.get("/", include_in_schema=False)
async def serve_ui():
    """Serve the single-page SRE console UI."""
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return JSONResponse({"status": "ok", "message": "UI not found; API is running."})
    return FileResponse(index_path)


@app.get("/health")
async def health_check():
    """Basic readiness endpoint."""
    incidents = await incident_store.list_all()
    return {
        "status": "ok",
        "bank_id": settings.hindsight_bank_id,
        "stored_incidents": len(incidents),
    }


def _map_assessment_to_response_fields(
    assessment: ApplicabilityAssessment,
    matched_incidents: list,
    reasoning_result: dict,
) -> dict:
    """Apply deterministic applicability verdict over legacy response fields when feature flag is enabled."""
    verdict_map = {
        "applicable": ("yes", "verified_match", 0.95),
        "conditionally_applicable": ("partly", "partly_applicable", 0.65),
        "not_applicable": ("no", "condition_mismatch_trap", 0.9),
        "insufficient_evidence": ("no", "no_memory", 0.35),
    }
    applies, category, conf = verdict_map[assessment.verdict]
    if assessment.verdict == "insufficient_evidence" and matched_incidents:
        if all(m.verified_status == "unverified" for m in matched_incidents):
            category = "unverified_caution"
            applies = "partly"
            conf = 0.45

    selected = next(
        (m for m in matched_incidents if m.incident_id == assessment.selected_incident_id),
        None,
    )
    recommended_fix = (
        (selected.resolution or selected.fix_that_worked)
        if selected and assessment.verdict in {"applicable", "conditionally_applicable"}
        else reasoning_result["recommended_fix"]
    )
    return {
        "applies": applies,
        "verdict_category": category,
        "confidence": conf,
        "recommended_fix": recommended_fix,
        "reasoning": assessment.verdict_reason,
    }


@app.post("/incident", response_model=IncidentResponse)
async def analyze_incident(payload: IncidentRequest) -> IncidentResponse:
    """Recall similar incidents from Hindsight, reason on fix applicability, and retain the new unverified incident."""
    settings.validate()
    matched_incidents = []
    reflection_text = None

    if payload.use_memory:
        matched_incidents, reflection_text = await hindsight_memory.recall_similar_incidents(
            payload
        )

    assessment: ApplicabilityAssessment | None = None
    if settings.use_applicability_engine:
        assessment = evaluate_incident(payload, matched_incidents if payload.use_memory else [])

    reasoning_result = await groq_reasoner.reason(
        request=payload,
        matched_incidents=matched_incidents,
        hindsight_reflection=reflection_text,
        use_memory=payload.use_memory,
    )

    if assessment is not None:
        overrides = _map_assessment_to_response_fields(assessment, matched_incidents, reasoning_result)
        reasoning_result.update(overrides)

    incident_id = f"INC-{uuid.uuid4().hex[:6].upper()}"
    new_record = IncidentRecord(
        id=incident_id,
        title=payload.title,
        symptoms=payload.symptoms,
        key_log_lines=payload.logs,
        environment=payload.environment,
        root_cause="Pending engineer verification",
        fix_that_worked="",
        fixes_that_failed=[],
        verified_status="unverified",
        timestamp=datetime.now(timezone.utc).isoformat(),
    )

    # Persist new incident as unverified in Hindsight so engineer feedback can verify it later.
    await hindsight_memory.retain_incident(new_record)

    return IncidentResponse(
        incident_id=incident_id,
        recommended_fix=reasoning_result["recommended_fix"],
        recommended_steps=reasoning_result.get("recommended_steps", []),
        applies=reasoning_result["applies"],
        verdict_category=reasoning_result.get("verdict_category", "no_memory"),
        reasoning=reasoning_result["reasoning"],
        differences_in_conditions=reasoning_result["differences_in_conditions"],
        condition_matrix=reasoning_result.get("condition_matrix", []),
        applicability=assessment,
        naive_rag_trap=reasoning_result.get("naive_rag_trap"),
        confidence=reasoning_result["confidence"],
        matched_incidents=matched_incidents,
        used_memory=payload.use_memory,
        hindsight_reflection=reflection_text,
        model_used=reasoning_result["model_used"],
        warning=reasoning_result.get("warning"),
    )


@app.post("/feedback", response_model=FeedbackResponse)
async def submit_feedback(payload: FeedbackRequest) -> FeedbackResponse:
    """Record human-verified fix outcome ('worked' or 'failed') back into Hindsight."""
    settings.validate()
    incident = await incident_store.get(payload.incident_id)
    if incident is None:
        raise HTTPException(
            status_code=404,
            detail=f"Incident '{payload.incident_id}' not found. Run POST /incident or check GET /incidents.",
        )

    updated, learned_guardrail = await hindsight_memory.retain_feedback(
        incident=incident,
        fix_applied=payload.fix_applied,
        outcome=payload.outcome,
        notes=payload.notes,
    )

    return FeedbackResponse(
        status="recorded",
        incident_id=updated.id,
        verified_status=updated.verified_status,
        outcome=payload.outcome,
        hindsight_retained=True,
        learned_guardrail=learned_guardrail,
        message=(
            f"Feedback recorded in Hindsight for {updated.id}: fix marked '{payload.outcome}' "
            f"and status updated to '{updated.verified_status}'."
        ),
    )


@app.get("/incidents")
async def list_incidents():
    """List all stored incidents and memory intelligence stats from the synchronized ledger."""
    incidents = await incident_store.list_all()
    verified_count = sum(1 for inc in incidents if inc.verified_status == "verified")
    failed_remembered = sum(len(inc.fixes_that_failed) for inc in incidents)
    return {
        "bank_id": settings.hindsight_bank_id,
        "count": len(incidents),
        "stats": {
            "verified_count": verified_count,
            "unverified_count": len(incidents) - verified_count,
            "failed_attempts_remembered": failed_remembered,
        },
        "incidents": [inc.model_dump() for inc in incidents],
    }


@app.post("/reset-memory")
async def reset_memory():
    """Clear the Hindsight demo bank and local incident ledger for empty-memory demos."""
    settings.validate()
    await hindsight_memory.reset_memory()
    return {
        "status": "reset",
        "bank_id": settings.hindsight_bank_id,
        "count": 0,
        "message": "Hindsight memory bank and local incident ledger cleared.",
    }


@app.post("/seed")
async def seed_demo_data():
    """Seed the 12 realistic demo incidents into Hindsight Cloud (convenient for cloud deploys without shell access)."""
    settings.validate()
    from scripts.seed import SEED_INCIDENTS

    await hindsight_memory.ensure_bank()
    sem = asyncio.Semaphore(4)

    async def _seed_one(incident: IncidentRecord) -> None:
        async with sem:
            await hindsight_memory.retain_incident(incident)

    await asyncio.gather(*(_seed_one(inc) for inc in SEED_INCIDENTS))
    incidents = await incident_store.list_all()
    return {
        "status": "seeded",
        "bank_id": settings.hindsight_bank_id,
        "count": len(incidents),
        "message": f"Seeded {len(SEED_INCIDENTS)} verified incidents into Hindsight Cloud.",
    }
