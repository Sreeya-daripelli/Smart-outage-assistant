"""Seed 12 realistic SRE incidents with explicit necessary_conditions into Hindsight Cloud."""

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
from app.models import EnvironmentInfo, FailedFixAttempt, IncidentRecord, NecessaryCondition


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
            dependencies={"postgres_version": "15.4", "pgbouncer": "disabled", "db_max_connections": "500"},
        ),
        root_cause="HikariCP max pool size (20 per pod across 24 pods) exhausted PostgreSQL max_connections under flash-sale burst.",
        resolution="Increase db_pool_max to 80 behind PgBouncer transaction pooling (pool_mode=transaction) and enable circuit_breaker=true.",
        fix_that_worked="Increase db_pool_max to 80 behind PgBouncer transaction pooling (pool_mode=transaction) and enable circuit_breaker=true.",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Rolling restart of payment-service pods without changing db_pool_max",
                why_failed="All 20 DB connections per pod re-saturated within 90 seconds under sustained flash-sale traffic.",
                conditions="service=payment-service, version=v2.4.1, db_pool_max=20, pgbouncer=disabled",
                timestamp="2026-10-12T14:15:00Z",
            )
        ],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-101-c1",
                description="Affected service is payment-service",
                field="environment.service",
                operator="eq",
                expected_value="payment-service",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-101-c2",
                description="App version in compatible v2.4.x pool-config range",
                field="environment.version",
                operator="in",
                expected_value=["v2.4.0", "v2.4.1", "v2.4.2"],
                critical=True,
                evidence_command="kubectl get deploy payment-service -o jsonpath='{.spec.template.spec.containers[0].image}'",
            ),
            NecessaryCondition(
                id="INC-101-c3",
                description="PgBouncer is not already enabled",
                field="config.pgbouncer",
                operator="eq",
                expected_value="disabled",
                critical=True,
                evidence_command="kubectl get cm payment-service-config -o yaml | grep pgbouncer",
            ),
            NecessaryCondition(
                id="INC-101-c4",
                description="DB connection pool max is capped low (<= 30 per pod)",
                field="config.db_pool_max",
                operator="lte",
                expected_value=30,
                critical=True,
                evidence_command="kubectl get cm payment-service-config -o yaml | grep db_pool_max",
            ),
            NecessaryCondition(
                id="INC-101-c5",
                description="Logs show DB connection pool exhaustion (HikariPool timeout / connection slots)",
                field="logs",
                operator="contains_any",
                expected_value=[
                    "HikariPool-1 - Connection is not available",
                    "remaining connection slots",
                    "Connection is not available",
                ],
                critical=True,
                evidence_command="kubectl logs deploy/payment-service --tail=200 | grep -iE 'connection is not available|remaining connection slots'",
            ),
            NecessaryCondition(
                id="INC-101-c6",
                description="Traffic profile is elevated (high/burst/peak)",
                field="environment.load",
                operator="contains_any",
                expected_value=["high", "burst", "peak", "flash"],
                critical=False,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"stripe_sdk": "11.2.0", "pgbouncer": "enabled", "envoy_version": "1.29"},
        ),
        root_cause="TLS session ticket rotation bug in stripe_sdk 11.2.0 introduced in v2.6.0 causing upstream TLS handshake resets.",
        resolution="Set tls_session_tickets=false and pin stripe_sdk to 11.1.4 (or roll back payment-service to v2.5.8).",
        fix_that_worked="Set tls_session_tickets=false and pin stripe_sdk to 11.1.4 (or roll back payment-service to v2.5.8).",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Increase db_pool_max to 120 and restart PgBouncer (reused INC-101 fix)",
                why_failed="DB pool utilization was only 11% (9/80 active); 5xx errors came from upstream TLS handshake failures, not DB saturation.",
                conditions="service=payment-service, version=v2.6.0, db_pool_max=80, stripe_sdk=11.2.0",
                timestamp="2026-11-03T09:10:00Z",
            )
        ],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-102-c1",
                description="Affected service is payment-service",
                field="environment.service",
                operator="eq",
                expected_value="payment-service",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-102-c2",
                description="App version matches buggy v2.6.x canary release",
                field="environment.version",
                operator="in",
                expected_value=["v2.6.0", "v2.6.1"],
                critical=True,
                evidence_command="kubectl get deploy payment-service -o jsonpath='{.spec.template.spec.containers[0].image}'",
            ),
            NecessaryCondition(
                id="INC-102-c3",
                description="tls_session_tickets is enabled (true)",
                field="config.tls_session_tickets",
                operator="eq",
                expected_value="true",
                critical=True,
                evidence_command="kubectl get cm payment-service-config -o yaml | grep tls_session_tickets",
            ),
            NecessaryCondition(
                id="INC-102-c4",
                description="Logs show upstream TLS handshake errors",
                field="logs",
                operator="contains_any",
                expected_value=["SSLHandshakeException", "TLS_ERROR"],
                critical=True,
                evidence_command="kubectl logs deploy/payment-service -c envoy-sidecar --tail=200 | grep TLS_ERROR",
            ),
        ],
        outcome="verified_success",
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
            dependencies={"redis_version": "7.0.12", "redis_client": "lettuce"},
        ),
        root_cause="After Redis Sentinel promoted a replica, auth-service pods kept writing session tokens to the demoted read-only node due to 300s DNS TTL.",
        resolution="Set sentinel_dns_ttl=5, enable Lettuce topology refresh on READONLY error, and recycle auth-service pods.",
        fix_that_worked="Set sentinel_dns_ttl=5, enable Lettuce topology refresh on READONLY error, and recycle auth-service pods.",
        fixes_that_failed=[],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-103-c1",
                description="Affected service is auth-service",
                field="environment.service",
                operator="eq",
                expected_value="auth-service",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-103-c2",
                description="App version in v3.1.x Sentinel client series",
                field="environment.version",
                operator="in",
                expected_value=["v3.1.0", "v3.1.1", "v3.1.2"],
                critical=True,
            ),
            NecessaryCondition(
                id="INC-103-c3",
                description="Sentinel DNS TTL is high (>= 60s)",
                field="config.sentinel_dns_ttl",
                operator="gte",
                expected_value=60,
                critical=True,
                evidence_command="kubectl get cm auth-service-config -o yaml | grep sentinel_dns_ttl",
            ),
            NecessaryCondition(
                id="INC-103-c4",
                description="Redis server version >= 6.2",
                field="dependencies.redis_version",
                operator="gte",
                expected_value="6.2",
                critical=True,
                evidence_command="redis-cli INFO server | grep redis_version",
            ),
            NecessaryCondition(
                id="INC-103-c5",
                description="Logs show Redis READONLY replica write error",
                field="logs",
                operator="contains_any",
                expected_value=["READONLY", "Topology refresh skipped"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"redis_version": "7.2.4", "redis_client": "lettuce"},
        ),
        root_cause="v3.3.0 raised jwks_cache_ttl to 86400s, preventing pods from fetching the newly rotated signing key kid='k-2026-11'.",
        resolution="Lower jwks_cache_ttl to 300s and trigger background JWKS refresh on unknown kid cache miss.",
        fix_that_worked="Lower jwks_cache_ttl to 300s and trigger background JWKS refresh on unknown kid cache miss.",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Flush Redis Sentinel DNS cache and recycle Redis connections (reused INC-103 fix)",
                why_failed="Redis was already healthy on master role; failure was caused by stale in-memory JWKS public keys, not Redis.",
                conditions="service=auth-service, version=v3.3.0, jwks_cache_ttl=86400",
                timestamp="2026-11-11T04:05:00Z",
            )
        ],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-104-c1",
                description="Affected service is auth-service",
                field="environment.service",
                operator="eq",
                expected_value="auth-service",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-104-c2",
                description="App version matches v3.3.x",
                field="environment.version",
                operator="in",
                expected_value=["v3.3.0", "v3.3.1"],
                critical=True,
                evidence_command="kubectl get deploy auth-service -o jsonpath='{.spec.template.spec.containers[0].image}'",
            ),
            NecessaryCondition(
                id="INC-104-c3",
                description="jwks_cache_ttl is set high (>= 3600s)",
                field="config.jwks_cache_ttl",
                operator="gte",
                expected_value=3600,
                critical=True,
                evidence_command="kubectl get cm auth-service-config -o yaml | grep jwks_cache_ttl",
            ),
            NecessaryCondition(
                id="INC-104-c4",
                description="Logs show JWK keyset verification failure",
                field="logs",
                operator="contains_any",
                expected_value=["JwtVerificationException", "Unable to find JWK"],
                critical=True,
                evidence_command="kubectl logs deploy/auth-service --tail=200 | grep -i JWK",
            ),
            NecessaryCondition(
                id="INC-104-c5",
                description="Redis dependency version >= 6.2 confirmed healthy",
                field="dependencies.redis_version",
                operator="gte",
                expected_value="6.2",
                critical=True,
                evidence_command="redis-cli INFO server | grep redis_version",
            ),
        ],
        outcome="verified_success",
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
            dependencies={"tax_service_version": "v2.1.0"},
        ),
        root_cause="Synchronous 5x retries without exponential backoff or jitter created a 5x retry amplification storm against tax-service.",
        resolution="Cap tax_retry_budget=1 with jittered backoff and enable fallback_tax_table=true during degradation.",
        fix_that_worked="Cap tax_retry_budget=1 with jittered backoff and enable fallback_tax_table=true during degradation.",
        fixes_that_failed=[],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-105-c1",
                description="Affected service is checkout-bff",
                field="environment.service",
                operator="eq",
                expected_value="checkout-bff",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-105-c2",
                description="tax_retry_budget is > 1",
                field="config.tax_retry_budget",
                operator="gt",
                expected_value=1,
                critical=True,
                evidence_command="kubectl get cm checkout-bff-config -o yaml | grep tax_retry_budget",
            ),
            NecessaryCondition(
                id="INC-105-c3",
                description="Logs show repeated tax-service retry attempts",
                field="logs",
                operator="contains_any",
                expected_value=["retrying attempt", "tax-service call timed out"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"kafka_version": "3.6.1"},
        ),
        root_cause="Large batch size (500 records) took >300s to process per poll, causing Kafka coordinator to evict consumers and trigger continuous rebalances.",
        resolution="Reduce max_poll_records from 500 to 50 and raise max_poll_interval_ms to 600000.",
        fix_that_worked="Reduce max_poll_records from 500 to 50 and raise max_poll_interval_ms to 600000.",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Autoscale order-worker pods from 6 to 24 replicas",
                why_failed="Adding more pods triggered additional consumer group rebalances while batches still exceeded max.poll.interval.ms.",
                conditions="service=order-worker, version=v4.0.5, max_poll_records=500",
                timestamp="2026-11-01T16:12:00Z",
            )
        ],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-106-c1",
                description="Affected service is order-worker",
                field="environment.service",
                operator="eq",
                expected_value="order-worker",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-106-c2",
                description="max_poll_records is >= 250",
                field="config.max_poll_records",
                operator="gte",
                expected_value=250,
                critical=True,
                evidence_command="kubectl get cm order-worker-config -o yaml | grep max_poll_records",
            ),
            NecessaryCondition(
                id="INC-106-c3",
                description="Logs show Kafka CommitFailedException or max.poll.interval.ms eviction",
                field="logs",
                operator="contains_any",
                expected_value=["CommitFailedException", "max.poll.interval.ms"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"k8s_version": "1.29", "envoy_version": "1.29"},
        ),
        root_cause="Pods exited immediately on SIGTERM before kube-proxy and Envoy removed their endpoints from upstream pools.",
        resolution="Add Kubernetes lifecycle preStop sleep 15s hook and set terminationGracePeriodSeconds=35.",
        fix_that_worked="Add Kubernetes lifecycle preStop sleep 15s hook and set terminationGracePeriodSeconds=35.",
        fixes_that_failed=[],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-107-c1",
                description="Affected service is api-gateway",
                field="environment.service",
                operator="eq",
                expected_value="api-gateway",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-107-c2",
                description="preStop lifecycle hook is missing (none)",
                field="config.prestop_hook",
                operator="eq",
                expected_value="none",
                critical=True,
                evidence_command="kubectl get deploy -o yaml | grep -A4 preStop",
            ),
            NecessaryCondition(
                id="INC-107-c3",
                description="Logs show 503 connection_termination during pod SIGTERM",
                field="logs",
                operator="contains_any",
                expected_value=["connection_termination", "SIGTERM"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"postgres_version": "15.4"},
        ),
        root_cause="Primary vacuum removed tuples still needed by long-running read queries on replica because hot_standby_feedback was off.",
        resolution="Enable hot_standby_feedback=on and increase max_standby_streaming_delay=120s (and route heavy BI queries to dedicated analytics replica).",
        fix_that_worked="Enable hot_standby_feedback=on and increase max_standby_streaming_delay=120s (and route heavy BI queries to dedicated analytics replica).",
        fixes_that_failed=[],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-108-c1",
                description="Affected service is inventory-db",
                field="environment.service",
                operator="eq",
                expected_value="inventory-db",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-108-c2",
                description="hot_standby_feedback is currently off",
                field="config.hot_standby_feedback",
                operator="eq",
                expected_value="off",
                critical=True,
                evidence_command="psql -c 'SHOW hot_standby_feedback;'",
            ),
            NecessaryCondition(
                id="INC-108-c3",
                description="Logs show conflict with recovery / SerializationFailure",
                field="logs",
                operator="contains_any",
                expected_value=["conflict with recovery", "SerializationFailure"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"elasticsearch_version": "8.11.3"},
        ),
        root_cause="12 concurrent workers pushing 5000-doc bulk payloads overflowed Elasticsearch's 200-slot write thread pool queue.",
        resolution="Reduce bulk_batch_size from 5000 to 1000, cap concurrent_workers=4, and add exponential backoff on 429.",
        fix_that_worked="Reduce bulk_batch_size from 5000 to 1000, cap concurrent_workers=4, and add exponential backoff on 429.",
        fixes_that_failed=[],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-109-c1",
                description="Affected service is search-indexer",
                field="environment.service",
                operator="eq",
                expected_value="search-indexer",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-109-c2",
                description="bulk_batch_size is > 1000",
                field="config.bulk_batch_size",
                operator="gt",
                expected_value=1000,
                critical=True,
                evidence_command="kubectl get cm search-indexer-config -o yaml | grep bulk_batch_size",
            ),
            NecessaryCondition(
                id="INC-109-c3",
                description="Logs show 429 EsRejectedExecutionException",
                field="logs",
                operator="contains_any",
                expected_value=["EsRejectedExecutionException", "status=429"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"chromium_version": "120.0"},
        ),
        root_cause="Headless Chromium contexts were never closed/recycled on render errors, leaking ~25MB per invoice until OOMKill.",
        resolution="Bound Chromium pool to max 4 contexts with try/finally page.close() and recycle browser process every 50 renders.",
        fix_that_worked="Bound Chromium pool to max 4 contexts with try/finally page.close() and recycle browser process every 50 renders.",
        fixes_that_failed=[
            FailedFixAttempt(
                fix="Increase Kubernetes memory limit from 1Gi to 2Gi",
                why_failed="Memory leak persisted linearly; raising limit to 2Gi only delayed the OOMKill crash from 45m to ~110m.",
                conditions="service=notification-worker, version=v2.2.0, chromium_pool=unbounded",
                timestamp="2026-11-14T10:00:00Z",
            )
        ],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-110-c1",
                description="Affected service is notification-worker",
                field="environment.service",
                operator="eq",
                expected_value="notification-worker",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-110-c2",
                description="chromium_pool is unbounded",
                field="config.chromium_pool",
                operator="eq",
                expected_value="unbounded",
                critical=True,
                evidence_command="kubectl get cm notification-worker-config -o yaml | grep chromium_pool",
            ),
            NecessaryCondition(
                id="INC-110-c3",
                description="Logs show exit code 137 OOMKilled and Chromium contexts",
                field="logs",
                operator="contains_any",
                expected_value=["OOMKilled", "Chromium browser contexts"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"postgres_version": "15.4"},
        ),
        root_cause="Kubernetes CronJob concurrencyPolicy=Allow spawned an overlapping run while the first lacked a DB uniqueness constraint.",
        resolution="Set CronJob concurrencyPolicy=Forbid and add UNIQUE(tenant_id, billing_cycle) idempotency key on invoices.",
        fix_that_worked="Set CronJob concurrencyPolicy=Forbid and add UNIQUE(tenant_id, billing_cycle) idempotency key on invoices.",
        fixes_that_failed=[],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-111-c1",
                description="Affected service is billing-cron",
                field="environment.service",
                operator="eq",
                expected_value="billing-cron",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-111-c2",
                description="CronJob concurrencyPolicy is Allow",
                field="config.concurrencyPolicy",
                operator="eq",
                expected_value="Allow",
                critical=True,
                evidence_command="kubectl get cronjob billing-cron -o jsonpath='{.spec.concurrencyPolicy}'",
            ),
            NecessaryCondition(
                id="INC-111-c3",
                description="Logs show overlapping CronJob pod or duplicate charge",
                field="logs",
                operator="contains_any",
                expected_value=["overlapping CronJob", "Duplicate charge"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
            dependencies={"nginx_version": "1.25.3"},
        ),
        root_cause="Prefetch health check hit asset URL seconds before S3 upload completed, caching a negative 404 response for 60 minutes.",
        resolution="Set proxy_cache_valid_404=0s (disable negative 404 caching) and purge stale /media/* keys.",
        fix_that_worked="Set proxy_cache_valid_404=0s (disable negative 404 caching) and purge stale /media/* keys.",
        fixes_that_failed=[],
        necessary_conditions=[
            NecessaryCondition(
                id="INC-112-c1",
                description="Affected service is cdn-edge-proxy",
                field="environment.service",
                operator="eq",
                expected_value="cdn-edge-proxy",
                critical=True,
            ),
            NecessaryCondition(
                id="INC-112-c2",
                description="negative_caching is enabled",
                field="config.negative_caching",
                operator="eq",
                expected_value="enabled",
                critical=True,
                evidence_command="nginx -T | grep proxy_cache_valid",
            ),
            NecessaryCondition(
                id="INC-112-c3",
                description="Logs show edge 404 HIT while origin S3 returns 200",
                field="logs",
                operator="contains_any",
                expected_value=["status=404 x-cache=HIT", "status=200 (object exists"],
                critical=True,
            ),
        ],
        outcome="verified_success",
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
                    f"({incident.environment.service} {incident.environment.version}, {len(incident.necessary_conditions)} conditions)"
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
