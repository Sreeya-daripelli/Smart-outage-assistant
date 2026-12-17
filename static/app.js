const PRESETS = {
  db_pool: {
    title: "payment-service 5xx spike during promo surge",
    service: "payment-service",
    version: "v2.4.1",
    region: "ap-south-1",
    load: "high (4500 rps)",
    config: "db_pool_max=20, pgbouncer=disabled, circuit_breaker=disabled",
    symptoms: "HTTP 502/503 errors exceeding 35% on POST /api/v1/payments/charge with 30s request timeouts.",
    logs: [
      "ERROR [payment-worker-09] HikariPool-1 - Connection is not available, request timed out after 30000ms.",
      "WARN  [postgres-proxy] pq: remaining connection slots are reserved for non-replication superuser connections",
    ].join("\n"),
  },
  looks_similar: {
    title: "payment-service 5xx spike on POST /api/v1/payments/charge",
    service: "payment-service",
    version: "v2.7.1",
    region: "ap-south-1",
    load: "normal (1100 rps)",
    config: "db_pool_max=80, pgbouncer=enabled, tls_session_tickets=false, idempotency_redis_lua_timeout_ms=50",
    symptoms: "HTTP 502/503 spike (31% error rate) on POST /api/v1/payments/charge; DB pool and Stripe TLS metrics healthy.",
    logs: [
      "ERROR [payment-worker-12] IdempotencyStoreTimeoutException: Redis Lua lock script exceeded 50ms timeout",
      "WARN  [redis-idempotency-01] BUSY Redis is busy running a script. You can only call SCRIPT KILL or SHUTDOWN NOSAVE.",
      "INFO  [HikariPool-1] active=7/80 idle=73 waiting=0",
    ].join("\n"),
  },
  auth_jwks: {
    title: "auth-service 401/500 burst on token introspection",
    service: "auth-service",
    version: "v3.3.0",
    region: "us-east-1",
    load: "normal (1350 rps)",
    config: "redis_client=lettuce, sentinel_dns_ttl=5, jwks_cache_ttl=86400",
    symptoms: "Sudden 401 and 500 responses on /oauth/introspect right after scheduled key rotation.",
    logs: [
      "ERROR [auth-api-04] JwtVerificationException: Unable to find JWK with kid='k-2026-12' in cached keyset",
      "INFO  [redis-health] connected_role=master latency_ms=0.7 errors=0",
    ].join("\n"),
  },
};

const VERDICT_UI = {
  verified_match: {
    cls: "verdict-banner-yes",
    chip: "YES",
    headline: "Yes — Verified Fix Applies",
  },
  partly_applicable: {
    cls: "verdict-banner-partly",
    chip: "CONDITIONAL",
    headline: "Conditionally Applies — verify differences first",
  },
  unverified_caution: {
    cls: "verdict-banner-caution",
    chip: "UNVERIFIED",
    headline: "Possible Match (Unverified) — Proceed With Caution",
  },
  condition_mismatch_trap: {
    cls: "verdict-banner-no",
    chip: "NO",
    headline: "No — Version or Config Differs (Old Fix Unsafe)",
  },
  no_memory: {
    cls: "verdict-banner-no",
    chip: "NO",
    headline: "No — No Verified Past Match Yet",
  },
};

let currentIncidentId = null;
let allIncidents = [];
let activeFilter = "all";

const el = (id) => document.getElementById(id);

function showAlert(message, type = "info") {
  const box = el("global-alert");
  box.textContent = message;
  box.className = `alert ${type === "error" ? "alert-error" : "alert-info"}`;
  box.classList.remove("hidden");
}

function hideAlert() {
  el("global-alert").classList.add("hidden");
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatSimpleMarkdown(raw) {
  const escaped = escapeHtml(raw || "");
  const lines = escaped.split(/\r?\n/);
  let html = "";
  let inList = false;

  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      continue;
    }

    const formatted = trimmed
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");

    if (/^#{1,4}\s+/.test(trimmed)) {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      html += `<h4>${formatted.replace(/^#{1,4}\s+/, "")}</h4>`;
    } else if (/^[-*]\s+/.test(trimmed)) {
      if (!inList) {
        html += "<ul>";
        inList = true;
      }
      html += `<li>${formatted.replace(/^[-*]\s+/, "")}</li>`;
    } else {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      html += `<p>${formatted}</p>`;
    }
  }
  if (inList) html += "</ul>";
  return html;
}

function applyPreset(key) {
  const p = PRESETS[key];
  if (!p) return;
  el("title").value = p.title;
  el("service").value = p.service;
  el("version").value = p.version;
  el("region").value = p.region;
  el("load").value = p.load;
  el("config").value = p.config;
  el("symptoms").value = p.symptoms;
  el("logs").value = p.logs;
  el("triage").scrollIntoView({ behavior: "smooth", block: "start" });
}

function buildPayload(useMemoryOverride = null) {
  return {
    title: el("title").value.trim(),
    symptoms: el("symptoms").value.trim(),
    logs: el("logs").value,
    use_memory: useMemoryOverride !== null ? useMemoryOverride : el("use-memory").checked,
    environment: {
      service: el("service").value.trim(),
      version: el("version").value.trim() || "unknown",
      region: el("region").value.trim() || "unknown",
      load: el("load").value.trim() || "normal",
      config: el("config").value.trim(),
    },
  };
}

async function fetchIncidents() {
  try {
    const res = await fetch("/incidents");
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to load saved incidents.");
    }
    allIncidents = data.incidents || [];
    const stats = data.stats || {};
    const verifiedTotal = stats.verified_count ?? allIncidents.length;
    const failedTotal = stats.failed_attempts_remembered || 0;
    el("bank-badge").textContent = `${verifiedTotal} verified · ${failedTotal} failed blocked`;
    el("ledger-count").textContent = String(allIncidents.length);
    el("nav-ledger-count").textContent = String(allIncidents.length);
    renderMemoryGrid();
  } catch (err) {
    showAlert(err.message, "error");
  }
}

function renderMemoryGrid() {
  const container = el("memory-cards");
  const empty = el("ledger-empty");
  const query = (el("memory-search").value || "").trim().toLowerCase();

  const filtered = allIncidents.filter((inc) => {
    if (activeFilter !== "all" && inc.verified_status !== activeFilter) return false;
    if (!query) return true;
    const env = inc.environment || {};
    const haystack = [
      inc.id,
      inc.title,
      inc.symptoms,
      inc.fix_that_worked,
      env.service,
      env.version,
      env.region,
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(query);
  });

  container.innerHTML = "";
  if (!filtered.length) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  for (const inc of filtered) {
    const env = inc.environment || {};
    const verified = inc.verified_status === "verified";
    const failedCount = (inc.fixes_that_failed || []).length;
    const fixText = inc.fix_that_worked
      ? `<div><strong>Solution:</strong> ${escapeHtml(inc.fix_that_worked)}</div>`
      : `<div class="muted-text">${failedCount ? "No working fix confirmed yet" : "Waiting for feedback"}</div>`;
    const failedHtml = failedCount
      ? `<div class="failed-warning">${failedCount} failed attempt recorded: ${escapeHtml(inc.fixes_that_failed[0].fix)}</div>`
      : "";

    const card = document.createElement("div");
    card.className = "memory-item";
    card.innerHTML = `
      <div class="memory-item-top">
        <span class="mono muted-text">${escapeHtml(inc.id)} · ${escapeHtml((inc.timestamp || "").slice(0, 10))}</span>
        <span class="badge ${verified ? "badge-verified" : "badge-unverified"}">${verified ? "Verified" : "Unverified"}</span>
      </div>
      <h3>${escapeHtml(inc.title)}</h3>
      <div class="memory-meta">${escapeHtml(env.service)} ${escapeHtml(env.version)} · ${escapeHtml(env.region)} · ${escapeHtml(env.load)}</div>
      <div class="muted-text">${escapeHtml(inc.symptoms)}</div>
      ${fixText}
      ${failedHtml}
    `;
    container.appendChild(card);
  }
}

function updateFeedbackButtons() {
  const confirmed = el("confirm-applied").checked;
  el("worked-btn").disabled = !confirmed;
  el("failed-btn").disabled = !confirmed;
}

function renderRecommendation(data, compareOffData = null) {
  currentIncidentId = data.incident_id;
  el("incident-id-pill").textContent = data.incident_id;
  el("incident-id-pill").classList.remove("hidden");

  const category = data.verdict_category || (data.applies === "yes" ? "verified_match" : "no_memory");
  const uiSpec = VERDICT_UI[category] || VERDICT_UI.no_memory;

  const banner = el("verdict-banner");
  banner.className = `verdict-banner ${uiSpec.cls}`;
  el("applies-badge").textContent = uiSpec.chip;
  el("verdict-headline").textContent = uiSpec.headline;

  el("confidence-val").textContent = `${Math.round((data.confidence || 0) * 100)}%`;
  el("used-memory-val").textContent = data.used_memory ? "ON" : "OFF";
  el("model-val").textContent = data.model_used || "-";

  const comparePanel = el("compare-panel");
  if (compareOffData) {
    el("compare-off-verdict").textContent = `${compareOffData.applies.toUpperCase()} · ${Math.round((compareOffData.confidence || 0) * 100)}% confidence`;
    el("compare-off-text").textContent = compareOffData.recommended_fix;
    el("compare-on-verdict").textContent = `${uiSpec.chip} · ${Math.round((data.confidence || 0) * 100)}% confidence`;
    el("compare-on-text").textContent = data.recommended_fix;
    comparePanel.classList.remove("hidden");
  } else {
    comparePanel.classList.add("hidden");
  }

  const warnBox = el("rec-warning");
  if (data.warning) {
    warnBox.textContent = data.warning;
    warnBox.classList.remove("hidden");
  } else {
    warnBox.classList.add("hidden");
  }

  const trapBox = el("trap-avoided-box");
  if (data.naive_rag_trap && (category === "condition_mismatch_trap" || category === "partly_applicable")) {
    el("trap-avoided-text").textContent = data.naive_rag_trap;
    trapBox.classList.remove("hidden");
  } else {
    trapBox.classList.add("hidden");
  }

  // Render 3 scannable numbered steps
  const stepsList = el("recommended-steps-list");
  stepsList.innerHTML = "";
  const steps = (data.recommended_steps && data.recommended_steps.length)
    ? data.recommended_steps
    : [data.recommended_fix];
  for (const step of steps) {
    const li = document.createElement("li");
    li.textContent = step;
    stepsList.appendChild(li);
  }

  el("reasoning-text").textContent = data.reasoning;

  // Prefill Fix Applied only for a verified match; otherwise keep blank so engineers enter what they actually ran.
  el("fix-applied").value = category === "verified_match" ? (data.recommended_fix || "") : "";
  el("feedback-notes").value = "";
  el("confirm-applied").checked = false;
  updateFeedbackButtons();
  el("feedback-status").classList.add("hidden");

  const matrixWrap = el("condition-matrix-wrap");
  const matrixBody = el("condition-matrix-body");
  const evidenceBox = el("evidence-verify-box");
  const evidenceList = el("evidence-verify-list");
  matrixBody.innerHTML = "";
  evidenceList.innerHTML = "";
  const matrixRows = data.condition_matrix || [];
  if (matrixRows.length) {
    const differsRows = [];
    for (const row of matrixRows) {
      const label = row.status === "match" ? "MATCH" : row.status === "partial" ? "PARTIAL" : "DIFFERS";
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${escapeHtml(row.dimension)}</strong></td>
        <td class="mono">${escapeHtml(row.incoming)}</td>
        <td class="mono">${escapeHtml(row.recalled)}</td>
        <td><span class="matrix-badge matrix-${escapeHtml(row.status)}">${label}</span></td>
      `;
      matrixBody.appendChild(tr);
      if (row.status === "mismatch") {
        differsRows.push(row);
      }
    }
    matrixWrap.classList.remove("hidden");

    if (differsRows.length) {
      for (const row of differsRows) {
        const li = document.createElement("li");
        li.textContent = `Verify ${row.dimension}: confirm current '${row.incoming}' is compatible with '${row.recalled}' before applying.`;
        evidenceList.appendChild(li);
      }
      evidenceBox.classList.remove("hidden");
    } else {
      evidenceBox.classList.add("hidden");
    }
  } else {
    matrixWrap.classList.add("hidden");
    evidenceBox.classList.add("hidden");
  }

  const reflectBox = el("reflection-box");
  if (data.hindsight_reflection) {
    el("reflection-text").innerHTML = formatSimpleMarkdown(data.hindsight_reflection);
    reflectBox.classList.remove("hidden");
  } else {
    reflectBox.classList.add("hidden");
  }

  const diffList = el("differences-list");
  diffList.innerHTML = "";
  const diffs = data.differences_in_conditions || [];
  if (!diffs.length) {
    const li = document.createElement("li");
    li.textContent = "All key environment conditions match.";
    diffList.appendChild(li);
  } else {
    for (const d of diffs) {
      const li = document.createElement("li");
      li.textContent = d;
      diffList.appendChild(li);
    }
  }

  const matched = data.matched_incidents || [];
  el("matched-count").textContent = String(matched.length);
  const matchedList = el("matched-list");
  matchedList.innerHTML = "";

  if (!matched.length) {
    matchedList.innerHTML = `<p class="muted-text">${
      data.used_memory
        ? "No matching past incidents found in Hindsight."
        : "Hindsight memory lookup was turned OFF for this run."
    }</p>`;
  } else {
    matched.forEach((m, index) => {
      const env = m.environment || {};
      const verified = m.verified_status === "verified";
      const scoreVal = Number(m.similarity_score || 0);
      const rankBadge = scoreVal > 0 ? `score ${scoreVal.toFixed(2)}` : `Match #${index + 1}`;
      const failedHtml = (m.fixes_that_failed || [])
        .map(
          (f) =>
            `<div class="failed-warning"><strong>Failed Fix:</strong> ${escapeHtml(f.fix)}<br/><strong>Why It Failed:</strong> ${escapeHtml(f.why_failed)}</div>`
        )
        .join("");

      const card = document.createElement("div");
      card.className = "matched-card";
      card.innerHTML = `
        <div class="matched-header">
          <span class="matched-title">${escapeHtml(m.incident_id)} · ${escapeHtml(m.title)}</span>
          <div>
            <span class="badge ${verified ? "badge-verified" : "badge-unverified"}">${verified ? "Verified" : "Unverified"}</span>
            <span class="badge badge-neutral">${escapeHtml(rankBadge)}</span>
          </div>
        </div>
        <div class="muted-text mono">${escapeHtml(env.service || "")} ${escapeHtml(env.version || "")} · ${escapeHtml(env.region || "")} · ${escapeHtml(env.load || "")}</div>
        ${m.root_cause ? `<div><strong>Root Cause:</strong> ${escapeHtml(m.root_cause)}</div>` : ""}
        ${m.fix_that_worked ? `<div><strong>Working Fix:</strong> ${escapeHtml(m.fix_that_worked)}</div>` : ""}
        ${failedHtml}
      `;
      matchedList.appendChild(card);
    });
  }

  el("rec-empty").classList.add("hidden");
  el("rec-loading").classList.add("hidden");
  el("rec-content").classList.remove("hidden");
}

async function handleAnalyze(event) {
  event.preventDefault();
  hideAlert();

  el("analyze-btn").disabled = true;
  el("compare-btn").disabled = true;
  el("rec-empty").classList.add("hidden");
  el("rec-content").classList.add("hidden");
  el("rec-loading").classList.remove("hidden");

  try {
    const res = await fetch("/incident", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(buildPayload()),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Incident analysis failed.");
    }
    renderRecommendation(data);
    await fetchIncidents();
  } catch (err) {
    el("rec-loading").classList.add("hidden");
    el("rec-empty").classList.remove("hidden");
    showAlert(err.message, "error");
  } finally {
    el("analyze-btn").disabled = false;
    el("compare-btn").disabled = false;
  }
}

async function handleCompareMemory() {
  if (!el("title").value.trim() || !el("service").value.trim() || !el("symptoms").value.trim()) {
    showAlert("Fill in title, service, and symptoms first.", "error");
    return;
  }
  hideAlert();
  el("analyze-btn").disabled = true;
  el("compare-btn").disabled = true;
  el("rec-empty").classList.add("hidden");
  el("rec-content").classList.add("hidden");
  el("rec-loading").classList.remove("hidden");

  try {
    const [offRes, onRes] = await Promise.all([
      fetch("/incident", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildPayload(false)),
      }),
      fetch("/incident", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildPayload(true)),
      }),
    ]);
    const offData = await offRes.json();
    const onData = await onRes.json();
    if (!offRes.ok) throw new Error(offData.detail || "Memory OFF run failed.");
    if (!onRes.ok) throw new Error(onData.detail || "Memory ON run failed.");

    el("use-memory").checked = true;
    el("memory-state-label").textContent = "ON";
    renderRecommendation(onData, offData);
    await fetchIncidents();
  } catch (err) {
    el("rec-loading").classList.add("hidden");
    el("rec-empty").classList.remove("hidden");
    showAlert(err.message, "error");
  } finally {
    el("analyze-btn").disabled = false;
    el("compare-btn").disabled = false;
  }
}

async function submitFeedback(outcome) {
  if (!currentIncidentId) return;
  if (!el("confirm-applied").checked) {
    showAlert("Confirm that you personally applied this fix before submitting.", "error");
    return;
  }
  const fixApplied = el("fix-applied").value.trim();
  if (!fixApplied) {
    showAlert("Enter the fix applied before submitting feedback.", "error");
    return;
  }

  hideAlert();
  el("worked-btn").disabled = true;
  el("failed-btn").disabled = true;

  try {
    const res = await fetch("/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        incident_id: currentIncidentId,
        fix_applied: fixApplied,
        outcome,
        notes: el("feedback-notes").value.trim(),
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to record feedback.");
    }
    const statusBox = el("feedback-status");
    statusBox.innerHTML = data.learned_guardrail
      ? `${escapeHtml(data.message)}<br/><strong>New Hindsight Guardrail Learned:</strong> ${escapeHtml(data.learned_guardrail)}`
      : escapeHtml(data.message);
    statusBox.classList.remove("hidden");
    await fetchIncidents();
  } catch (err) {
    showAlert(err.message, "error");
  } finally {
    updateFeedbackButtons();
  }
}

async function handleResetMemory() {
  hideAlert();
  el("reset-btn").disabled = true;
  try {
    const res = await fetch("/reset-memory", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to reset memory.");
    }
    showAlert("Hindsight memory cleared. Ready for an empty-memory run.", "info");
    await fetchIncidents();
  } catch (err) {
    showAlert(err.message, "error");
  } finally {
    el("reset-btn").disabled = false;
  }
}

async function handleSeedDemo() {
  hideAlert();
  el("seed-btn").disabled = true;
  el("seed-btn").textContent = "Loading 12 cases...";
  try {
    const res = await fetch("/seed", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to load demo incidents.");
    }
    showAlert(data.message, "info");
    await fetchIncidents();
  } catch (err) {
    showAlert(err.message, "error");
  } finally {
    el("seed-btn").disabled = false;
    el("seed-btn").textContent = "Load 12 Demo Cases";
  }
}

function toggleLedgerPanel(forceOpen = null) {
  const panel = el("ledger-panel");
  const btn = el("toggle-ledger-btn");
  const shouldOpen = forceOpen !== null ? forceOpen : panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !shouldOpen);
  btn.textContent = shouldOpen ? "Hide Saved Incidents" : "Show Saved Incidents";
  if (shouldOpen) {
    el("ledger").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

document.addEventListener("DOMContentLoaded", () => {
  el("use-memory").addEventListener("change", (e) => {
    el("memory-state-label").textContent = e.target.checked ? "ON" : "OFF";
  });

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
  });

  el("incident-form").addEventListener("submit", handleAnalyze);
  el("compare-btn").addEventListener("click", handleCompareMemory);
  el("incident-form").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      el("incident-form").requestSubmit();
    }
  });

  el("confirm-applied").addEventListener("change", updateFeedbackButtons);
  el("worked-btn").addEventListener("click", () => submitFeedback("worked"));
  el("failed-btn").addEventListener("click", () => submitFeedback("failed"));
  el("seed-btn").addEventListener("click", handleSeedDemo);
  el("refresh-btn").addEventListener("click", fetchIncidents);
  el("reset-btn").addEventListener("click", handleResetMemory);
  el("toggle-ledger-btn").addEventListener("click", () => toggleLedgerPanel());
  el("toggle-ledger-nav").addEventListener("click", () => toggleLedgerPanel(true));

  document.querySelectorAll("[data-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeFilter = btn.dataset.filter;
      document.querySelectorAll("[data-filter]").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      renderMemoryGrid();
    });
  });

  el("memory-search").addEventListener("input", renderMemoryGrid);

  applyPreset("db_pool");
  fetchIncidents();
});
