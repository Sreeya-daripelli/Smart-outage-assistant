"""Unit tests for the deterministic applicability engine (Phase 1 & 2)."""

import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.applicability import evaluate_condition, evaluate_incident
from app.hindsight_memory import format_incident_for_hindsight, parse_incident_from_hindsight
from app.models import (
    EnvironmentInfo,
    FailedFixAttempt,
    IncidentRecord,
    IncidentRequest,
    MatchedIncidentSummary,
    NecessaryCondition,
)
from scripts.seed import SEED_INCIDENTS


def _to_matched(record: IncidentRecord, similarity_score: float = 0.0) -> MatchedIncidentSummary:
    return MatchedIncidentSummary(
        incident_id=record.id,
        title=record.title,
        similarity_score=similarity_score,
        verified_status=record.verified_status,
        outcome=record.outcome,
        environment=record.environment.model_dump(),
        root_cause=record.root_cause,
        resolution=record.resolution,
        fix_that_worked=record.fix_that_worked,
        fixes_that_failed=record.fixes_that_failed,
        necessary_conditions=record.necessary_conditions,
    )


class ApplicabilityEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.by_id = {inc.id: inc for inc in SEED_INCIDENTS}
        self.all_seeded = [_to_matched(inc, 0.5) for inc in SEED_INCIDENTS]

    def test_seed_has_12_incidents_with_conditions(self) -> None:
        self.assertEqual(len(SEED_INCIDENTS), 12)
        for inc in SEED_INCIDENTS:
            self.assertEqual(inc.outcome, "verified_success")
            self.assertTrue(inc.resolution)
            self.assertGreaterEqual(len(inc.necessary_conditions), 3)

    def test_hindsight_format_and_parse_roundtrip(self) -> None:
        inc_101 = self.by_id["INC-101"]
        text = format_incident_for_hindsight(inc_101)
        parsed = parse_incident_from_hindsight("INC-101", text)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.outcome, "verified_success")
        self.assertEqual(parsed.resolution, inc_101.resolution)
        self.assertEqual(parsed.environment.dependencies, inc_101.environment.dependencies)
        self.assertEqual(len(parsed.necessary_conditions), len(inc_101.necessary_conditions))

    def test_demo_example_1_applicable(self) -> None:
        """Example 1: payment-service v2.4.1 matches all INC-101 conditions -> applicable."""
        req = IncidentRequest(
            title="payment-service 5xx spike during promo surge",
            symptoms="HTTP 502/503 errors >35% on POST /api/v1/payments/charge",
            logs=[
                "ERROR [payment-worker-09] HikariPool-1 - Connection is not available, request timed out after 30000ms.",
                "WARN  [postgres-proxy] pq: remaining connection slots are reserved for non-replication superuser connections",
            ],
            environment=EnvironmentInfo(
                service="payment-service",
                version="v2.4.1",
                region="ap-south-1",
                load="high (4500 rps)",
                config="db_pool_max=20, pgbouncer=disabled, circuit_breaker=disabled",
            ),
        )
        assessment = evaluate_incident(req, self.all_seeded)
        self.assertEqual(assessment.verdict, "applicable")
        self.assertEqual(assessment.selected_incident_id, "INC-101")
        self.assertEqual(assessment.contradictions, [])
        self.assertEqual(assessment.evidence_gaps, [])
        self.assertTrue(any("Rolling restart" in item for item in assessment.blocked_fixes))
        self.assertTrue(all(e.status == "match" for e in assessment.condition_evaluations))

    def test_demo_example_2_trap_not_applicable(self) -> None:
        """Example 2: payment-service v2.7.1 trap -> conflict on critical conditions -> not_applicable."""
        req = IncidentRequest(
            title="payment-service 5xx spike on POST /api/v1/payments/charge",
            symptoms="HTTP 502/503 spike (31% error rate); DB pool and Stripe TLS metrics healthy.",
            logs=[
                "ERROR [payment-worker-12] IdempotencyStoreTimeoutException: Redis Lua lock script exceeded 50ms timeout",
                "WARN  [redis-idempotency-01] BUSY Redis is busy running a script.",
            ],
            environment=EnvironmentInfo(
                service="payment-service",
                version="v2.7.1",
                region="ap-south-1",
                load="normal (1100 rps)",
                config="db_pool_max=80, pgbouncer=enabled, tls_session_tickets=false, idempotency_redis_lua_timeout_ms=50",
            ),
        )
        assessment = evaluate_incident(req, self.all_seeded)
        self.assertEqual(assessment.verdict, "not_applicable")
        self.assertGreaterEqual(len(assessment.contradictions), 1)
        self.assertTrue(any(e.status == "conflict" for e in assessment.condition_evaluations))
        # Ensure nothing was misclassified as unknown since all fields were provided
        self.assertFalse(any(e.status == "unknown" for e in assessment.condition_evaluations))

    def test_demo_example_3_missing_redis_version_conditionally_applicable(self) -> None:
        """Example 3: auth-service v3.3.0 omits redis_version -> unknown -> conditionally_applicable."""
        req = IncidentRequest(
            title="auth-service 401/500 burst on token introspection",
            symptoms="Sudden 401 and 500 responses on /oauth/introspect after key rotation.",
            logs=[
                "ERROR [auth-api-04] JwtVerificationException: Unable to find JWK with kid='k-2026-12' in cached keyset",
            ],
            environment=EnvironmentInfo(
                service="auth-service",
                version="v3.3.0",
                region="us-east-1",
                load="normal (1350 rps)",
                config="redis_client=lettuce, sentinel_dns_ttl=5, jwks_cache_ttl=86400",
                dependencies={},  # redis_version omitted!
            ),
        )
        assessment = evaluate_incident(req, self.all_seeded)
        self.assertEqual(assessment.verdict, "conditionally_applicable")
        self.assertEqual(assessment.selected_incident_id, "INC-104")
        statuses = {e.field: e.status for e in assessment.condition_evaluations}
        self.assertEqual(statuses["dependencies.redis_version"], "unknown")
        self.assertEqual(statuses["environment.version"], "match")
        self.assertTrue(any("redis-cli INFO server" in gap for gap in assessment.evidence_gaps))

    def test_insufficient_evidence_when_no_verified_incidents(self) -> None:
        unverified_only = [
            MatchedIncidentSummary(
                incident_id="INC-NEW",
                title="Unverified payment alert",
                similarity_score=0.99,
                verified_status="unverified",
                outcome="unverified",
                environment={"service": "payment-service", "version": "v2.4.1"},
            )
        ]
        req = IncidentRequest(
            title="payment-service 5xx",
            symptoms="5xx spike",
            logs=["ERROR HikariPool timeout"],
            environment=EnvironmentInfo(service="payment-service", version="v2.4.1"),
        )
        self.assertEqual(evaluate_incident(req, []).verdict, "insufficient_evidence")
        self.assertEqual(evaluate_incident(req, unverified_only).verdict, "insufficient_evidence")

    def test_insufficient_evidence_when_most_conditions_unknown(self) -> None:
        """If > 50% of necessary conditions are omitted/unknown, verdict must be insufficient_evidence."""
        req = IncidentRequest(
            title="payment-service 5xx",
            symptoms="5xx errors reported",
            logs=[],  # omitted
            environment=EnvironmentInfo(
                service="payment-service",
                version="unknown",  # omitted
                region="unknown",
                load="unknown",  # omitted
                config="",  # pgbouncer & db_pool_max omitted
            ),
        )
        assessment = evaluate_incident(req, [_to_matched(self.by_id["INC-101"])])
        self.assertEqual(assessment.verdict, "insufficient_evidence")
        unknown_count = sum(1 for e in assessment.condition_evaluations if e.status == "unknown")
        self.assertGreater(unknown_count, len(assessment.condition_evaluations) / 2)

    def test_non_critical_changed_produces_conditionally_applicable(self) -> None:
        """Non-critical condition mismatch yields 'changed' (not 'conflict') and conditionally_applicable."""
        req = IncidentRequest(
            title="payment-service 5xx spike",
            symptoms="HTTP 503 timeouts",
            logs=["ERROR HikariPool-1 - Connection is not available"],
            environment=EnvironmentInfo(
                service="payment-service",
                version="v2.4.1",
                region="ap-south-1",
                load="low (200 rps)",  # critical=False condition fails -> changed
                config="db_pool_max=20, pgbouncer=disabled",
            ),
        )
        assessment = evaluate_incident(req, [_to_matched(self.by_id["INC-101"])])
        self.assertEqual(assessment.verdict, "conditionally_applicable")
        load_eval = next(e for e in assessment.condition_evaluations if e.field == "environment.load")
        self.assertEqual(load_eval.status, "changed")
        self.assertEqual(assessment.contradictions, [])

    def test_verified_failed_outcome_is_not_applicable(self) -> None:
        failed_inc = MatchedIncidentSummary(
            incident_id="INC-FAIL",
            title="payment-service restart attempt",
            verified_status="verified",
            outcome="verified_failed",
            environment={"service": "payment-service", "version": "v2.4.1"},
            resolution="Rolling restart of pods",
            fixes_that_failed=[
                FailedFixAttempt(fix="Rolling restart of pods", why_failed="Re-saturated in 90s")
            ],
            necessary_conditions=[
                NecessaryCondition(
                    id="c1",
                    description="Service is payment-service",
                    field="environment.service",
                    operator="eq",
                    expected_value="payment-service",
                    critical=True,
                )
            ],
        )
        req = IncidentRequest(
            title="payment-service 5xx",
            symptoms="5xx spike",
            logs=["ERROR timeout"],
            environment=EnvironmentInfo(service="payment-service", version="v2.4.1"),
        )
        assessment = evaluate_incident(req, [failed_inc])
        self.assertEqual(assessment.verdict, "not_applicable")
        self.assertTrue(any("Rolling restart of pods" in b for b in assessment.blocked_fixes))

    def test_unknown_only_when_field_omitted(self) -> None:
        cond = NecessaryCondition(
            id="redis-ver",
            description="Redis >= 6.2",
            field="dependencies.redis_version",
            operator="gte",
            expected_value="6.2",
            critical=True,
        )
        req_omitted = IncidentRequest(
            title="auth error",
            symptoms="401 spike",
            logs=["JwtVerificationException"],
            environment=EnvironmentInfo(service="auth-service", version="v3.3.0", dependencies={}),
        )
        req_wrong_ver = IncidentRequest(
            title="auth error",
            symptoms="401 spike",
            logs=["JwtVerificationException"],
            environment=EnvironmentInfo(
                service="auth-service",
                version="v3.3.0",
                dependencies={"redis_version": "5.0.14"},
            ),
        )
        self.assertEqual(evaluate_condition(req_omitted, cond).status, "unknown")
        self.assertEqual(evaluate_condition(req_wrong_ver, cond).status, "conflict")

    def test_similarity_score_ignored_in_candidate_selection(self) -> None:
        """Candidate with matching conditions wins even if its Hindsight similarity_score is lower."""
        inc_101_low_sim = _to_matched(self.by_id["INC-101"], similarity_score=0.12)
        inc_102_high_sim = _to_matched(self.by_id["INC-102"], similarity_score=0.99)
        req = IncidentRequest(
            title="payment-service 5xx",
            symptoms="5xx spike",
            logs=["ERROR HikariPool-1 - Connection is not available"],
            environment=EnvironmentInfo(
                service="payment-service",
                version="v2.4.1",
                region="ap-south-1",
                load="high (4500 rps)",
                config="db_pool_max=20, pgbouncer=disabled",
            ),
        )
        assessment = evaluate_incident(req, [inc_102_high_sim, inc_101_low_sim])
        self.assertEqual(assessment.selected_incident_id, "INC-101")
        self.assertEqual(assessment.verdict, "applicable")


if __name__ == "__main__":
    unittest.main()
