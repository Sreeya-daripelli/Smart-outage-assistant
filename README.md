# AI Incident Memory Agent

Built for **HackwithHyderabad** (Theme: *AI Agents That Learn Using Hindsight*).

## Problem

During production outages, on-call SREs waste critical minutes digging through Slack threads, stale runbooks, and ticket trackers. Standard RAG / vector-search bots make this worse by blindly surfacing "similar-looking" incidents (for example, any `payment-service` 5xx spike) even when the deployed version, configuration flags, or underlying root cause is completely different—causing engineers to repeat fixes that already failed.

## Solution

**AI Incident Memory Agent** is an SRE triage and learning agent powered by **Hindsight (Vectorize)** and **Groq** (`openai/gpt-oss-120b` with `qwen/qwen3-32b` fallback). Instead of plain similarity search, it performs **Fix Applicability Reasoning**:

1. **Recalls** past incidents and feedback outcomes from Hindsight Cloud.
2. **Compares Conditions** across `service`, `version`, `region`, `load`, `config`, `symptoms`, and `key_log_lines`.
3. **Decides Applicability** (`yes` | `partly` | `no`) and explicitly warns if a superficially similar incident has a different root cause or if a candidate fix **previously failed**.
4. **Learns from Human Verification**: new incidents start as `unverified`; only human-engineer feedback (`worked` or `failed`) promotes outcomes to trusted `verified` memory in Hindsight.

## Architecture

```
+-----------------------+        HTTP/JSON        +----------------------------+
|  Single-Page SRE UI   | <---------------------> |   FastAPI Backend (main.py)|
|  (static/index.html)  |                         +-------------+--------------+
+-----------------------+                                       |
                                          +---------------------+---------------------+
                                          |                                           |
                                          v                                           v
                        +----------------------------------+        +----------------------------------+
                        | Hindsight Cloud (hindsight-client)|        | Groq Reasoner (llm_reasoner.py)  |
                        | - aretain (incidents + feedback) |        | - Primary: openai/gpt-oss-120b   |
                        | - arecall (TEMPR multi-strategy) |        | - Fallback: qwen/qwen3-32b       |
                        | - areflect (pattern synthesis)   |        | - Fix applicability verdict JSON |
                        +----------------------------------+        +----------------------------------+
```

## How Hindsight Memory Is Used

Hindsight (`hindsight-client`) is the central memory substrate of the agent:

- **What is stored (`client.aretain`)**:
  Each incident is stored as a structured document (`document_id=incident.id`, `update_mode="replace"`) containing `id`, `title`, `symptoms`, `key_log_lines`, `environment` (`service`, `version`, `region`, `load`, `config`), `root_cause`, `fix_that_worked`, `fixes_that_failed` (with reasons), `verified_status` (`verified` vs `unverified`), and `timestamp`, along with `metadata` and `tags` (`status:verified`, `service:...`, `region:...`).
- **How it is recalled (`client.arecall` & `client.areflect`)**:
  When `POST /incident` arrives with `use_memory=true`, the backend queries `client.arecall(bank_id=..., query=..., budget="mid", include_chunks=True, include_entities=True)` to retrieve matching incidents via Hindsight's TEMPR multi-strategy search, and invokes `client.areflect` to synthesize verified fixes, condition mismatches, and failed attempts. Unverified incidents are never treated as trusted fixes.
- **How feedback updates memory (`POST /feedback` -> `client.aretain`)**:
  When an engineer clicks **Worked** or **Failed**, the backend updates the incident's `verified_status` to `verified` (recording either `fix_that_worked` or appending to `fixes_that_failed` with why it failed), replaces the incident document in Hindsight (`document_id=incident.id`), and retains a dedicated feedback document tagged `["feedback", "outcome:<worked|failed>", "status:verified"]` so future recalls immediately reflect the verified outcome.
- **Before / After Demo**:
  - *Before seeding / with memory off*: `applies = "no"`, generic diagnostic guidance, low confidence.
  - *After seeding (`INC-101`)*: `payment-service v2.4.1` 5xx spike matches verified `INC-101` (`applies = "yes"`, recommends raising `db_pool_max` to 80 + PgBouncer, warns that restarting pods failed).
  - *After feedback on a new variant (`v2.7.1` Redis Lua timeout)*: marking the real fix as `worked` updates Hindsight so the next identical alert shifts from `applies = "no"` to `applies = "yes"` with the verified fix.

## Setup & Run

1. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```
2. **Configure environment**:
   ```bash
   cp .env.example .env
   # Fill in HINDSIGHT_API_KEY, HINDSIGHT_BASE_URL=https://api.hindsight.vectorize.io, GROQ_API_KEY
   ```
3. **Seed 12 realistic incidents into Hindsight**:
   ```bash
   python scripts/seed.py
   ```
4. **Start the FastAPI server + UI**:
   ```bash
   uvicorn main:app --reload
   ```
   Open `http://127.0.0.1:8000` in your browser.

## How We Used BAND

**BAND** was used to coordinate the build across backend API design, Hindsight memory schema & SDK integration, Groq applicability reasoning with fallback handling, synthetic SRE seed data authoring, UI implementation, and end-to-end verification against live Hindsight Cloud and Groq APIs.
