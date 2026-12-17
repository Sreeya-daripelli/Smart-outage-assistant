# 60-Second Live Demo Script

Start the server (`uvicorn main:app --reload`) and open `http://127.0.0.1:8000`.

---

## 0:00 - 0:15 | Step 1: Empty-Memory Run
1. Click **Reset Demo Memory** (top right) -> confirms `0` stored incidents in Hindsight.
2. Click preset **Payment 5xx (v2.4.1)** and click **Analyze Incident**.
3. **Point out**: `APPLIES: NO`, low confidence, `Matched Incidents: 0`, and generic triage advice—because Hindsight memory is empty. Notice the newly logged incident appears in the bottom ledger as `unverified`.

## 0:15 - 0:30 | Step 2: Seed Memory & Rerun
1. In a terminal, run:
   ```bash
   python scripts/seed.py
   ```
2. Click **Refresh Ledger** in the UI -> 12 verified SRE incidents appear.
3. Click **Analyze Incident** again on **Payment 5xx (v2.4.1)**.
4. **Point out**: Now Hindsight recalls `INC-101`, `APPLIES: YES`, high confidence, recommends raising `db_pool_max` to 80 + PgBouncer, and surfaces the **Failed Fix Warning** (rolling pod restarts failed within 90s).

## 0:30 - 0:45 | Step 3: "Looks Similar But Isn't" Case
1. Click preset **Payment 5xx (v2.7.1 Trap)** and click **Analyze Incident**.
2. **Point out**: Even though the symptom is the exact same (`HTTP 502/503` 5xx spike on `payment-service /api/v1/payments/charge`), Hindsight recalls `INC-101` & `INC-102`, compares `version` (`v2.7.1` vs `v2.4.1`/`v2.6.0`), `config` (`db_pool_max=80`, `tls_session_tickets=false`, `idempotency_redis_lua_timeout_ms=50`), and logs (`IdempotencyStoreTimeoutException: Redis Lua lock script exceeded 50ms`), and returns **`APPLIES: NO`**—preventing a wrong DB/TLS change.

## 0:45 - 1:00 | Step 4: Engineer Feedback & Improved Recommendation
1. In the **Engineer Verification Feedback** box for the `v2.7.1` incident:
   - Set **Fix Applied**: `Increase idempotency_redis_lua_timeout_ms to 250ms and shard idempotency keys to dedicated Redis cluster`
   - Set **Outcome Notes**: `Verified in ap-south-1: 5xx rate dropped from 31% to 0.02% within 60s`
   - Click **Worked**.
2. Click **Analyze Incident** once more with the **Payment 5xx (v2.7.1 Trap)** preset.
3. **Point out**: The agent now recalls the newly verified `v2.7.1` fix from Hindsight, flips **`APPLIES: YES`**, and recommends the exact verified Redis fix!
