"""Pydantic data models for incidents, Hindsight memory records, and applicability decisions."""

from datetime import datetime, timezone
from typing import Literal, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class EnvironmentInfo(BaseModel):
    """Runtime environment attributes compared during fix applicability reasoning."""

    model_config = ConfigDict(extra="allow")

    service: str = Field(..., min_length=1, description="Service or component name")
    version: str = Field(default="unknown", description="Deployed application version")
    region: str = Field(default="unknown", description="Cloud region or cluster")
    load: str = Field(default="normal", description="Traffic/CPU/queue load profile")
    config: str = Field(default="", description="Relevant config flags or settings")
    dependencies: dict[str, str] = Field(
        default_factory=dict,
        description="Structured dependency versions/limits (e.g. redis_version, pgbouncer, db_max_connections)",
    )


class NecessaryCondition(BaseModel):
    """Explicit condition that must hold for a historical resolution to apply safely."""

    id: str
    description: str
    field: str
    operator: Literal[
        "eq",
        "not_eq",
        "in",
        "lt",
        "lte",
        "gt",
        "gte",
        "contains_any",
        "not_contains_any",
    ]
    expected_value: Union[str, int, float, list[str]]
    critical: bool = True
    evidence_command: str = ""


class FailedFixAttempt(BaseModel):
    """A fix that was attempted and failed, with the reason it failed."""

    fix: str
    why_failed: str
    conditions: str = ""
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class IncidentRecord(BaseModel):
    """Canonical stored incident structure persisted in Hindsight and local index."""

    id: str
    title: str
    symptoms: str
    key_log_lines: list[str] = Field(default_factory=list)
    environment: EnvironmentInfo
    root_cause: str = ""
    resolution: str = ""
    fix_that_worked: str = ""
    fixes_that_failed: list[FailedFixAttempt] = Field(default_factory=list)
    necessary_conditions: list[NecessaryCondition] = Field(default_factory=list)
    outcome: Literal["verified_success", "verified_failed", "unverified"] = "unverified"
    verified_status: Literal["verified", "unverified"] = "unverified"
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @model_validator(mode="after")
    def _sync_legacy_fields(self) -> "IncidentRecord":
        if self.resolution and not self.fix_that_worked:
            self.fix_that_worked = self.resolution
        elif self.fix_that_worked and not self.resolution:
            self.resolution = self.fix_that_worked

        if self.outcome == "unverified" and self.verified_status == "verified":
            self.outcome = "verified_success" if self.resolution else "verified_failed"
        elif self.outcome in {"verified_success", "verified_failed"}:
            self.verified_status = "verified"
        return self


class IncidentRequest(BaseModel):
    """Incoming incident triage request."""

    title: str = Field(..., min_length=3)
    symptoms: str = Field(..., min_length=3)
    logs: Union[str, list[str]] = Field(default="")
    environment: EnvironmentInfo
    use_memory: bool = True

    @field_validator("logs")
    @classmethod
    def normalize_logs(cls, value: Union[str, list[str]]) -> list[str]:
        if isinstance(value, str):
            return [line.strip() for line in value.splitlines() if line.strip()]
        return [str(line).strip() for line in value if str(line).strip()]


class MatchedIncidentSummary(BaseModel):
    """Past incident recalled from Hindsight and evaluated for applicability."""

    incident_id: str
    title: str
    similarity_score: float = 0.0
    verified_status: Literal["verified", "unverified"] = "unverified"
    outcome: Literal["verified_success", "verified_failed", "unverified"] = "unverified"
    environment: dict = Field(default_factory=dict)
    root_cause: str = ""
    resolution: str = ""
    fix_that_worked: str = ""
    fixes_that_failed: list[FailedFixAttempt] = Field(default_factory=list)
    necessary_conditions: list[NecessaryCondition] = Field(default_factory=list)
    recalled_excerpt: str = ""


class ConditionCheck(BaseModel):
    """Side-by-side comparison of one environment dimension against top recalled memory."""

    dimension: str
    incoming: str
    recalled: str
    status: Literal["match", "partial", "mismatch"]


class ConditionEvaluation(BaseModel):
    """Deterministic evaluation result for a single NecessaryCondition."""

    condition_id: str
    description: str
    field: str
    operator: str
    expected_value: Union[str, int, float, list[str]]
    actual_value: Optional[str] = None
    status: Literal["match", "changed", "conflict", "unknown"]
    critical: bool = True
    detail: str = ""
    evidence_command: str = ""


class ApplicabilityAssessment(BaseModel):
    """Output of the deterministic historical-resolution applicability engine."""

    verdict: Literal[
        "applicable",
        "conditionally_applicable",
        "not_applicable",
        "insufficient_evidence",
    ]
    verdict_reason: str
    selected_incident_id: Optional[str] = None
    selected_incident_outcome: Optional[str] = None
    condition_evaluations: list[ConditionEvaluation] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    blocked_fixes: list[str] = Field(default_factory=list)


class IncidentResponse(BaseModel):
    """Triage response returned by POST /incident."""

    incident_id: str
    recommended_fix: str
    recommended_steps: list[str] = Field(default_factory=list)
    applies: Literal["yes", "partly", "no"]
    verdict_category: Literal[
        "verified_match",
        "partly_applicable",
        "unverified_caution",
        "condition_mismatch_trap",
        "no_memory",
    ] = "no_memory"
    reasoning: str
    differences_in_conditions: list[str] = Field(default_factory=list)
    condition_matrix: list[ConditionCheck] = Field(default_factory=list)
    applicability: Optional[ApplicabilityAssessment] = None
    naive_rag_trap: Optional[str] = None
    confidence: float = Field(ge=0.0, le=1.0)
    matched_incidents: list[MatchedIncidentSummary] = Field(default_factory=list)
    used_memory: bool = True
    hindsight_reflection: Optional[str] = None
    model_used: str = ""
    warning: Optional[str] = None


class FeedbackRequest(BaseModel):
    """Human engineer verification feedback for a recommended or applied fix."""

    incident_id: str = Field(..., min_length=1)
    fix_applied: str = Field(..., min_length=2)
    outcome: Literal["worked", "failed"]
    notes: str = ""


class FeedbackResponse(BaseModel):
    """Response returned after writing engineer feedback back to Hindsight."""

    status: str
    incident_id: str
    verified_status: Literal["verified", "unverified"]
    outcome: Literal["worked", "failed"]
    hindsight_retained: bool
    learned_guardrail: Optional[str] = None
    message: str
