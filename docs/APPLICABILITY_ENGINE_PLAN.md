# Upgrade Plan: Historical-Resolution Applicability Decision-Support System

Branch: `applicability-engine` (branched from preserved `main` @ `b9e6f3b`)

## 1. Current Architecture Summary (Preserved on `main`)

### Backend (`main.py`, `app/`)
- **Entrypoint ([`main.py`](../main.py))**: FastAPI app with CORS enabled, serving `static/` UI and endpoints `GET /health`, `POST /incident`, `POST /feedback`, `GET /incidents`, `POST /reset-memory`, and `POST /seed`. On startup (`lifespan`), validates `.env`, ensures Hindsight bank `incident-memory-agent-demo`, and hydrates `incident_store` from Hindsight Cloud if local cache is empty.
- **Data Models ([`app/models.py`](../app/models.py))**: Defines `EnvironmentInfo`, `FailedFixAttempt`, `IncidentRecord`, `IncidentRequest`, `MatchedIncidentSummary`, `ConditionCheck`, `IncidentResponse`, `FeedbackRequest`, and `FeedbackResponse`.
- **Local Index ([`app/store.py`](../app/store.py))**: Async-locked JSON store (`data/incidents_store.json`) mirroring Hindsight Cloud incident records for deterministic lookup.
- **Hindsight Integration ([`app/hindsight_memory.py`](../app/hindsight_memory.py))**:
  - `retain`: `HindsightMemoryManager.retain_incident` (`aretain` with `document_id=incident.id`, `update_mode="replace"`) and `retain_feedback` (replaces incident doc + writes `-feedback-N` and `-guardrail-N` docs).
  - `recall`: `HindsightMemoryManager.recall_similar_incidents` (`arecall` with `budget="mid"`, `include_chunks=True`, `include_entities=True`), mapping recalled document IDs to `IncidentRecord`s.
  - `reflect`: `areflect` (`budget="low"`) synthesizing verified fixes, mismatches, and failed fixes.
- **Where Verdict Is Currently Produced ([`app/llm_reasoner.py`](../app/llm_reasoner.py))**:
  - `GroqReasoner.reason` currently asks Groq (`openai/gpt-oss-120b` -> `qwen/qwen3-32b` -> `qwen/qwen3.8-27b`) to decide `applies` (`yes` | `partly` | `no`) and `recommended_fix`, then `_finalize_verdict` applies deterministic post-guards (`verified_count == 0` -> `unverified_caution`, empty memory -> `no_memory`) and builds a 5-row `ConditionCheck` table (`build_condition_matrix`).

### Frontend (`static/`)
- [`static/index.html`](../static/index.html), [`static/styles.css`](../static/styles.css), [`static/app.js`](../static/app.js): Warm cream-and-coral single-page SRE assistant with 3 preset scenarios, `Hindsight: ON/OFF` toggle, `Compare Memory OFF vs ON`, 4-state verdict banner, 3-step action plan, `SIDE-BY-SIDE CONDITION CHECK` table, `TRAP AVOIDED` callout, engineer verification form with `"I personally applied this fix"` checkbox, and collapsible Saved Incidents drawer.

---

## 2. Target Upgrade Plan (`applicability-engine`)

### Phase 1: Data Model & Seed Upgrade (`app/models.py`, `scripts/seed.py`)
1. Add `NecessaryCondition` model: `{id, description, field, operator, expected_value}` (operators e.g. `eq`, `in`, `not_eq`, `gte`, `contains`, `root_cause_match`).
2. Extend `EnvironmentInfo` with structured `dependencies` (`dict[str, str]`, e.g., `redis_version`, `pgbouncer`, `db_max_connections`) alongside `version`, `region`, `load`, `config`.
3. Extend `IncidentRecord` with:
   - `resolution` (alongside `fix_that_worked` for backward compatibility)
   - `outcome`: `"verified_success" | "verified_failed" | "unverified"`
   - `necessary_conditions`: `list[NecessaryCondition]`
4. Update `scripts/seed.py` and `parse_incident_from_hindsight` / `format_incident_for_hindsight` so all 12 incidents (including `INC-101`, `INC-102`, `INC-103`, `INC-104`, etc.) carry hand-written `necessary_conditions` and `dependencies`, retained in Hindsight Cloud.

### Phase 2: Deterministic Applicability Engine (`app/applicability.py` + `tests/test_applicability.py`)
1. Create `app/applicability.py` that operates purely deterministically on Hindsight-recalled candidates + current `IncidentRequest`:
   - Select the best candidate historical incident (prioritizing verified outcomes and environment alignment; similarity score is NEVER treated as proof of applicability).
   - Evaluate each `NecessaryCondition` against current incident fields/logs/dependencies -> `"match" | "changed" | "conflict" | "unknown"`.
   - Compute deterministic verdict strictly from condition statuses & incident outcome:
     - No verified incident found -> `"insufficient_evidence"`
     - Any necessary condition == `"conflict"` -> `"not_applicable"`
     - Most conditions == `"unknown"` -> `"insufficient_evidence"`
     - Any necessary condition == `"unknown"` (and no conflicts) -> `"conditionally_applicable"`
     - All necessary conditions == `"match"` and `outcome == "verified_success"` -> `"applicable"`
   - Produce `contradictions`, `evidence_gaps` (exact SRE checks/commands to resolve `unknown` conditions), and `blocked_fixes` (previously failed fixes under matching conditions).
2. Add unit tests (`tests/test_applicability.py`) covering every verdict branch and edge case.

### Phase 3: Fact-Bound LLM Explanation (`app/llm_reasoner.py`)
1. Pass the already-decided deterministic verdict, stored Hindsight incident JSON, and comparison JSON to Groq (`temperature <= 0.2`).
2. Prompt constraint: *"Do NOT change the verdict or statuses. Use ONLY the provided facts. If a fact is not in memory, say 'not in memory'."*
3. Strict JSON output: `{ "why_fix_worked", "matching", "differences", "evidence_needed", "next_steps" }`.
4. Parse in `try/except`, retry once, and fall back to a deterministic template built directly from the comparison table if Groq fails or returns invalid JSON.

### Phase 4: UI Provenance & 4-State Decision Support (`static/index.html`, `static/styles.css`, `static/app.js`)
1. Update verdict banner to 4 explicit states with color coding and WHY headline:
   - `Applicable` (green)
   - `Conditionally applicable` (amber)
   - `Not applicable` (red)
   - `Insufficient evidence` (gray)
2. Render explicit provenance badges: `STORED IN HINDSIGHT` (for incident ID, historical resolution, necessary conditions, contradictions, failed fixes) vs `AI EXPLANATION` (for LLM narrative).
3. Show `Trap Avoided` only when a verified incident was rejected due to a `conflict`.
4. Render the condition comparison table with 4 status badges (`match` / `changed` / `conflict` / `unknown`), plus sections for **Historical Incident Used**, **Why the Old Fix Worked**, **Necessary Conditions**, **Contradictions**, **Evidence Needed Before Proceeding**, and **Recommended Next Steps** (3 numbered steps labeled *"requires engineer approval"*).
5. Preserve `Compare Memory OFF vs ON` and the verification form with the `"I personally applied this fix"` checkbox.

### Phase 5: Learning Loop & Demo Verification (`main.py`, `app/hindsight_memory.py`, `README.md`)
1. On `POST /feedback`, retain a structured verification record in Hindsight including: actual result, environment conditions at verification time, fix applied, verdict the system gave, and whether the system's verdict was correct; refresh/surface `reflect` insights in **Hindsight Memory Summary**.
2. Verify all 3 demo scenarios end-to-end:
   - Example 1 (`payment-service v2.4.1`) -> `Applicable`
   - Example 2 (`payment-service v2.7.1` trap) -> `Not applicable` (conflict highlighted + Trap Avoided)
   - Example 3 (missing key info e.g. Redis/config details) -> `Conditionally applicable` + evidence checklist
   - Post-feedback rerun showing improved assessment.
3. Update `README.md` with `"How Hindsight is used"` and a Mermaid/text architecture diagram.
