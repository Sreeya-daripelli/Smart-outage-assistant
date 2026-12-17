"""Seed 12 realistic SRE incidents into Hindsight Cloud and the local incident ledger."""

import argparse
import asyncio
import sys
from pathlib import Path

# Allow running directly via `python scripts/seed.py` from repo root.
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import settings
from app.hindsight_memory import HindsightError, hindsight_memory
from app.models import EnvironmentInfo, FailedFixAttempt, IncidentRecord


SEED_INCIDENTS: list[IncidentRecord] = [
    IncidentRecord(
        id="INC-101",
        title="payment-service 5xx spike during flash sale (DB connection pool exhaustion)",
        symptoms="HTTP 502/503 spike (>38% error rate) on POST /api/v1/payments/charge; p99 latency jumped from 180ms to 30s.",
        key_log_lines=[
            "ERROR [payment-worker-14] HikariPool-1 - Connection is not available, request timed out after 30000ms.",
            "WARN  [postgres-proxy] pq: remaining connection slots are reserved for non-replication superuser connections",
            "ERROR [http-nio-8080-exec-42] Upstream 503 returned on /api/v1/payments/charge after 30002ms",
        ],
        environment=EnvironmentInfo(
            service="payment-service",
            version="v2.4.1",
            region="ap-south-1",
            load="high (4800 rps flash-sale burst)",
            config="db_pool_max=20, pgbouncer=disabled, circuit_breaker=disabled",
        ),
        root_cause="HikariCP max pool size (20 per pod across 24 pods) exhausted PostgreSQL max_connections under flash-sale burst.",
        fix_that_worked="Increase db_pool_max to 80 behind PgBouncer transaction pooling (pool_mode=transaction) and enable circuit_breaker=true.",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Rolling restart of payment-service pods without changing db_pool_max",
                why_failed="All 20 DB connections per pod re-saturated within 90 seconds under sustained flash-sale traffic.",
                conditions="service=payment-service, version=v2.4.1, db_pool_max=20, pgbouncer=disabled",
                timestamp="2026-10-12T14:15:00Z",
            )
        ],
        verified_status="verified",
        timestamp="2026-10-12T14:40:00Z",
    ),
    IncidentRecord(
        id="INC-102",
        title="payment-service 5xx spike after v2.6.0 deploy (Stripe SDK TLS handshake failure)",
        symptoms="HTTP 502/503 spike (29% error rate) on POST /api/v1/payments/charge immediately following canary rollout; DB CPU normal.",
        key_log_lines=[
            "ERROR [payment-worker-03] javax.net.ssl.SSLHandshakeException: Remote host terminated the handshake",
            "ERROR [envoy-sidecar] upstream_reset_before_response_started{TLS_ERROR} cluster=stripe_api_egress",
            "INFO  [HikariPool-1] active=9/80 idle=71 waiting=0 (DB pool healthy)",
        ],
        environment=EnvironmentInfo(
            service="payment-service",
            version="v2.6.0",
            region="ap-south-1",
            load="normal (950 rps)",
            config="db_pool_max=80, pgbouncer=enabled, stripe_sdk=11.2.0, tls_session_tickets=true",
        ),
        root_cause="TLS session ticket rotation bug in stripe_sdk 11.2.0 introduced in v2.6.0 causing upstream TLS handshake resets.",
        fix_that_worked="Set tls_session_tickets=false and pin stripe_sdk to 11.1.4 (or roll back payment-service to v2.5.8).",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Increase db_pool_max to 120 and restart PgBouncer (reused INC-101 fix)",
                why_failed="DB pool utilization was only 11% (9/80 active); 5xx errors came from upstream TLS handshake failures, not DB saturation.",
                conditions="service=payment-service, version=v2.6.0, db_pool_max=80, stripe_sdk=11.2.0",
                timestamp="2026-11-03T09:10:00Z",
            )
        ],
        verified_status="verified",
        timestamp="2026-11-03T09:35:00Z",
    ),
    IncidentRecord(
        id="INC-103",
        title="auth-service 500/401 spike on /oauth/token after Redis Sentinel failover",
        symptoms="Sudden 45% failure rate on /oauth/token and /oauth/introspect; logins failing across web and mobile.",
        key_log_lines=[
            "ERROR [auth-api-07] io.lettuce.core.RedisCommandExecutionException: READONLY You can't write against a read only replica.",
            "WARN  [sentinel-client] Topology refresh skipped; cached DNS pointing to former primary 10.42.8.19",
        ],
        environment=EnvironmentInfo(
            service="auth-service",
            version="v3.1.0",
            region="us-east-1",
            load="high (3200 rps)",
            config="redis_client=lettuce, sentinel_dns_ttl=300, jwks_cache_ttl=3600",
        ),
        root_cause="After Redis Sentinel promoted a replica, auth-service pods kept writing session tokens to the demoted read-only node due to 300s DNS TTL.",
        fix_that_worked="Set sentinel_dns_ttl=5, enable Lettuce topology refresh on READONLY error, and recycle auth-service pods.",
        fixes_that_failed=[],
        verified_status="verified",
        timestamp="2026-10-19T18:20:00Z",
    ),
    IncidentRecord(
        id="INC-104",
        title="auth-service 401/500 spike after key rotation (JWKS cache TTL bug in v3.3.0)",
        symptoms="401 Unauthorized and 500 errors on /oauth/introspect and downstream API verification; Redis metrics green.",
        key_log_lines=[
            "ERROR [auth-api-11] JwtVerificationException: Unable to find JWK with kid='k-2026-11' in cached keyset",
            "INFO  [redis-health] connected_role=master latency_ms=0.8 errors=0",
        ],
        environment=EnvironmentInfo(
            service="auth-service",
            version="v3.3.0",
            region="us-east-1",
            load="normal (1400 rps)",
            config="redis_client=lettuce, sentinel_dns_ttl=5, jwks_cache_ttl=86400",
        ),
        root_cause="v3.3.0 raised jwks_cache_ttl to 86400s, preventing pods from fetching the newly rotated signing key kid='k-2026-11'.",
        fix_that_worked="Lower jwks_cache_ttl to 300s and trigger background JWKS refresh on unknown kid cache miss.",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Flush Redis Sentinel DNS cache and recycle Redis connections (reused INC-103 fix)",
                why_failed="Redis was already healthy on master role; failure was caused by stale in-memory JWKS public keys, not Redis.",
                conditions="service=auth-service, version=v3.3.0, jwks_cache_ttl=86400",
                timestamp="2026-11-11T04:05:00Z",
            )
        ],
        verified_status="verified",
        timestamp="2026-11-11T04:28:00Z",
    ),
    IncidentRecord(
        id="INC-105",
        title="checkout-bff p99 latency >8s and 504 timeouts due to retry storm",
        symptoms="Checkout page timing out with HTTP 504; tax-service CPU at 100% despite normal user traffic.",
        key_log_lines=[
            "WARN  [checkout-bff] tax-service call timed out after 1500ms, retrying attempt 4/5",
            "ERROR [gateway] upstream request timeout 504 on GET /bff/checkout/summary",
        ],
        environment=EnvironmentInfo(
            service="checkout-bff",
            version="v1.18.2",
            region="eu-west-1",
            load="peak (2100 rps)",
            config="tax_retry_budget=5, retry_backoff=none, fallback_tax_table=disabled",
        ),
        root_cause="Synchronous 5x retries without exponential backoff or jitter created a 5x retry amplification storm against tax-service.",
        fix_that_worked="Cap tax_retry_budget=1 with jittered backoff and enable fallback_tax_table=true during degradation.",
        fixes_that_failed=[],
        verified_status="verified",
        timestamp="2026-10-25T11:50:00Z",
    ),
    IncidentRecord(
        id="INC-106",
        title="order-worker Kafka consumer rebalance storm halting order fulfillment",
        symptoms="Consumer lag climbed past 250k messages; order status updates delayed by 20+ minutes.",
        key_log_lines=[
            "ERROR [order-worker] CommitFailedException: Offset commit cannot be completed since the consumer is not part of an active group",
            "WARN  [kafka-coord] Member order-worker-5 exceeded max.poll.interval.ms (300000ms); triggering group rebalance",
        ],
        environment=EnvironmentInfo(
            service="order-worker",
            version="v4.0.5",
            region="ap-south-1",
            load="high (18k msgs/min)",
            config="max_poll_records=500, max_poll_interval_ms=300000, concurrency=6",
        ),
        root_cause="Large batch size (500 records) took >300s to process per poll, causing Kafka coordinator to evict consumers and trigger continuous rebalances.",
        fix_that_worked="Reduce max_poll_records from 500 to 50 and raise max_poll_interval_ms to 600000.",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Autoscale order-worker pods from 6 to 24 replicas",
                why_failed="Adding more pods triggered additional consumer group rebalances while batches still exceeded max.poll.interval.ms.",
                conditions="service=order-worker, version=v4.0.5, max_poll_records=500",
                timestamp="2026-11-01T16:12:00Z",
            )
        ],
        verified_status="verified",
        timestamp="2026-11-01T16:40:00Z",
    ),
    IncidentRecord(
        id="INC-107",
        title="api-gateway 503 no healthy upstream during Kubernetes HPA scale-down",
        symptoms="Intermittent 503 bursts (~2% of requests) every time HPA scales down backend pods.",
        key_log_lines=[
            "ERROR [envoy-ingress] 503 UC upstream_reset_before_response_started{connection_termination}",
            "INFO  [kube-event] Pod user-profile-7d9f terminating; SIGTERM sent before Endpoints removal propagated",
        ],
        environment=EnvironmentInfo(
            service="api-gateway",
            version="v2.12.0",
            region="us-west-2",
            load="normal (1600 rps)",
            config="prestop_hook=none, terminationGracePeriodSeconds=5, envoy_drain_s=2",
        ),
        root_cause="Pods exited immediately on SIGTERM before kube-proxy and Envoy removed their endpoints from upstream pools.",
        fix_that_worked="Add Kubernetes lifecycle preStop sleep 15s hook and set terminationGracePeriodSeconds=35.",
        fixes_that_failed=[],
        verified_status="verified",
        timestamp="2026-10-28T21:10:00Z",
    ),
    IncidentRecord(
        id="INC-108",
        title="inventory-db read-replica query cancellations and 45s replication lag",
        symptoms="Catalog read queries failing with PostgreSQL ERROR 40001; replica lag spiking above 45 seconds.",
        key_log_lines=[
            "ERROR [catalog-read] psycopg2.errors.SerializationFailure: canceling statement due to conflict with recovery",
            "WARN  [pg-replica-02] replication lag=47.2s replay_lsn stalled on long analytic query",
        ],
        environment=EnvironmentInfo(
            service="inventory-db",
            version="postgres-15.4",
            region="ap-south-1",
            load="high (analytics + storefront reads)",
            config="hot_standby_feedback=off, max_standby_streaming_delay=30s",
        ),
        root_cause="Primary vacuum removed tuples still needed by long-running read queries on replica because hot_standby_feedback was off.",
        fix_that_worked="Enable hot_standby_feedback=on and increase max_standby_streaming_delay=120s (and route heavy BI queries to dedicated analytics replica).",
        fixes_that_failed=[],
        verified_status="verified",
        timestamp="2026-11-06T07:30:00Z",
    ),
    IncidentRecord(
        id="INC-109",
        title="search-indexer 429 EsRejectedExecutionException during catalog bulk reindex",
        symptoms="Search index updates dropping with HTTP 429; newly added SKUs missing from search for >30 minutes.",
        key_log_lines=[
            "ERROR [search-indexer] ElasticsearchStatusException: status=429 EsRejectedExecutionException[rejected execution of coordinating operation, queue capacity = 200]",
            "WARN  [es-cluster] write thread_pool active=16 queue=200 rejected=14820",
        ],
        environment=EnvironmentInfo(
            service="search-indexer",
            version="v1.9.1",
            region="eu-central-1",
            load="burst (bulk reindex 120k docs/min)",
            config="bulk_batch_size=5000, concurrent_workers=12, rate_limit=none",
        ),
        root_cause="12 concurrent workers pushing 5000-doc bulk payloads overflowed Elasticsearch's 200-slot write thread pool queue.",
        fix_that_worked="Reduce bulk_batch_size from 5000 to 1000, cap concurrent_workers=4, and add exponential backoff on 429.",
        fixes_that_failed=[],
        verified_status="verified",
        timestamp="2026-11-09T13:15:00Z",
    ),
    IncidentRecord(
        id="INC-110",
        title="notification-worker OOMKill (Exit 137) generating PDF invoice attachments",
        symptoms="Pods restarting every 45-90 minutes with OOMKilled; invoice emails delayed in DLQ.",
        key_log_lines=[
            "ERROR [kubelet] Container notification-worker terminated with exit code 137 (OOMKilled) limit=1024Mi",
            "WARN  [pdf-renderer] Active headless Chromium browser contexts=38 rss_mb=994",
        ],
        environment=EnvironmentInfo(
            service="notification-worker",
            version="v2.2.0",
            region="us-east-1",
            load="normal (400 invoices/min)",
            config="chromium_pool=unbounded, context_recycle=never, mem_limit=1Gi",
        ),
        root_cause="Headless Chromium contexts were never closed/recycled on render errors, leaking ~25MB per invoice until OOMKill.",
        fix_that_worked="Bound Chromium pool to max 4 contexts with try/finally page.close() and recycle browser process every 50 renders.",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Increase Kubernetes memory limit from 1Gi to 2Gi",
                why_failed="Memory leak persisted linearly; raising limit to 2Gi only delayed the OOMKill crash from 45m to ~110m.",
                conditions="service=notification-worker, version=v2.2.0, chromium_pool=unbounded",
                timestamp="2026-11-14T10:00:00Z",
            )
        ],
        verified_status="verified",
        timestamp="2026-11-14T12:15:00Z",
    ),
    IncidentRecord(
        id="INC-111",
        title="billing-cron duplicate invoice charges on slow midnight batch run",
        symptoms="142 enterprise tenants received duplicate monthly invoices on the 1st of the month.",
        key_log_lines=[
            "WARN  [billing-cron-29381] Job still running after 60s; overlapping CronJob pod billing-cron-29382 started",
            "ERROR [invoice-ledger] Duplicate charge emitted for tenant_id=ent-904 cycle=2026-11",
        ],
        environment=EnvironmentInfo(
            service="billing-cron",
            version="v1.4.0",
            region="us-east-1",
            load="batch (monthly billing)",
            config="concurrencyPolicy=Allow, idempotency_constraint=none",
        ),
        root_cause="Kubernetes CronJob concurrencyPolicy=Allow spawned an overlapping run while the first lacked a DB uniqueness constraint.",
        fix_that_worked="Set CronJob concurrencyPolicy=Forbid and add UNIQUE(tenant_id, billing_cycle) idempotency key on invoices.",
        fixes_that_failed=[],
        verified_status="verified",
        timestamp="2026-11-01T00:15:00Z",
    ),
    IncidentRecord(
        id="INC-112",
        title="cdn-edge-proxy serving stale 404 for newly published product images",
        symptoms="Merchants uploading new product assets see HTTP 404 for up to 60 minutes despite S3 object existing.",
        key_log_lines=[
            "INFO  [edge-pop-bom] GET /media/sku-88412.webp status=404 x-cache=HIT age=1420",
            "INFO  [origin-s3] HEAD /media/sku-88412.webp status=200 (object exists at origin)",
        ],
        environment=EnvironmentInfo(
            service="cdn-edge-proxy",
            version="v5.1.3",
            region="global",
            load="normal",
            config="proxy_cache_valid_404=60m, negative_caching=enabled",
        ),
        root_cause="Prefetch health check hit asset URL seconds before S3 upload completed, caching a negative 404 response for 60 minutes.",
        fix_that_worked="Set proxy_cache_valid_404=0s (disable negative 404 caching) and purge stale /media/* keys.",
        fixes_that_failed=[],
        verified_status="verified",
        timestamp="2026-11-16T15:05:00Z",
    ),
]


async def run_seed(reset: bool = False) -> None:
    """Seed all 12 incidents into Hindsight Cloud and local ledger."""
    settings.validate()
    try:
        if reset:
            print(f"Resetting Hindsight bank '{settings.hindsight_bank_id}'...")
            await hindsight_memory.reset_memory()
        else:
            await hindsight_memory.ensure_bank()

        print(f"Seeding {len(SEED_INCIDENTS)} incidents into Hindsight bank '{settings.hindsight_bank_id}'...")
        sem = asyncio.Semaphore(4)

        async def _seed_one(idx: int, incident: IncidentRecord) -> None:
            async with sem:
                await hindsight_memory.retain_incident(incident)
                print(
                    f"  [{idx:02d}/{len(SEED_INCIDENTS)}] Retained {incident.id} "
                    f"({incident.environment.service} {incident.environment.version})"
                )

        await asyncio.gather(*(_seed_one(idx, inc) for idx, inc in enumerate(SEED_INCIDENTS, start=1)))

        print("Seeding complete.")
    finally:
        await hindsight_memory.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed synthetic SRE incidents into Hindsight.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Clear existing demo bank before seeding.",
    )
    args = parser.parse_args()
    try:
        asyncio.run(run_seed(reset=args.reset))
    except HindsightError as exc:
        print(f"Hindsight error ({exc.status_code}): {exc.message}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Seed failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
