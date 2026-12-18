import {
  apiRequest,
  escapeHtml,
  fetchCurrentUser,
  statusBadgeClass,
} from "/static/js/api.js";
import { t, translateStatus } from "/static/js/i18n.js";

function showFeedback(message, isError = false) {
  const errEl = document.getElementById("agent-error");
  const okEl = document.getElementById("agent-success");
  if (isError) {
    okEl.classList.add("hidden");
    errEl.textContent = message;
    errEl.classList.remove("hidden");
  } else {
    errEl.classList.add("hidden");
    okEl.textContent = message;
    okEl.classList.remove("hidden");
  }
}

function fmtTime(val) {
  if (!val) return t("msg_na");
  try {
    return new Date(val).toLocaleString();
  } catch {
    return String(val);
  }
}

function renderOverview(ov) {
  const cards = [
    { label: t("card_discovery_runs"), val: ov.discovery_runs.total, sub: JSON.stringify(ov.discovery_runs.by_status) },
    { label: t("card_discovery_sources"), val: `${ov.discovery_sources.enabled}/${ov.discovery_sources.total}`, sub: `${t("label_failed")}: ${ov.discovery_sources.failing}` },
    { label: t("card_pending_candidates"), val: ov.candidates.pending, sub: `${t("label_total")}: ${ov.candidates.total}` },
    { label: t("card_extractions_review"), val: ov.extractions.awaiting_review, sub: `${t("label_total")}: ${ov.extractions.total}` },
    { label: t("card_docs_review"), val: ov.official_documents.awaiting_review, sub: `OCR: ${ov.official_documents.ocr_required}` },
    { label: t("card_proposed_schemes"), val: ov.scheme_versions.pending_approval, sub: `${t("label_total")}: ${ov.scheme_versions.total}` },
    { label: t("card_proposed_rules"), val: ov.proposed_rules.pending_review, sub: `${t("label_total")}: ${ov.proposed_rules.total}` },
    { label: t("card_matching_events"), val: ov.matching_events.total, sub: JSON.stringify(ov.matching_events.by_status) },
    { label: t("card_pending_wa"), val: ov.whatsapp_notifications.pending, sub: `${t("label_sent")}: ${ov.whatsapp_notifications.sent}` },
    { label: t("card_failed_wa"), val: ov.whatsapp_notifications.failed, sub: JSON.stringify(ov.whatsapp_notifications.deliveries_by_status) },
  ];
  document.getElementById("agent-overview-cards").innerHTML = cards
    .map(
      (c) => `
      <article class="card stat-card">
        <p class="muted">${escapeHtml(c.label)}</p>
        <p class="stat-value">${escapeHtml(String(c.val))}</p>
        <p class="form-hint">${escapeHtml(c.sub)}</p>
      </article>`
    )
    .join("");
}

function renderDiscovery(sources, runs, candidates, reloadAll) {
  document.getElementById("agent-sources-table").innerHTML = sources.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>${escapeHtml(t("th_name"))}</th><th>${escapeHtml(t("th_level"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_last_checked"))}</th><th>${escapeHtml(t("th_action"))}</th></tr></thead><tbody>${sources
        .map(
          (s) => `<tr>
            <td>${escapeHtml(s.name)}</td>
            <td>${escapeHtml(s.government_level)}</td>
            <td><span class="${statusBadgeClass(s.is_enabled ? "active" : "inactive")}">${escapeHtml(s.is_enabled ? t("status_enabled") : t("status_disabled"))}</span></td>
            <td>${escapeHtml(fmtTime(s.last_checked_at))}</td>
            <td><button type="button" class="btn btn-secondary btn-toggle-source" data-id="${s.id}" data-next="${!s.is_enabled}">${escapeHtml(s.is_enabled ? t("btn_disable") : t("btn_enable"))}</button></td>
          </tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_sources"))}</p>`;

  document.querySelectorAll(".btn-toggle-source").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-id");
      const nextEnabled = btn.getAttribute("data-next") === "true";
      try {
        await apiRequest(`/api/admin/scheme-discovery/sources/${id}`, {
          method: "PATCH",
          body: JSON.stringify({ is_enabled: nextEnabled }),
        });
        showFeedback(t("msg_action_completed"));
        await reloadAll();
      } catch (err) {
        showFeedback(err.message, true);
      }
    });
  });

  document.getElementById("agent-discovery-runs").innerHTML = runs.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>${escapeHtml(t("th_trigger"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_created_updated"))}</th><th>${escapeHtml(t("th_started"))}</th></tr></thead><tbody>${runs
        .slice(0, 10)
        .map(
          (r) => `<tr><td>#${r.id}</td><td>${escapeHtml(r.trigger_type)}</td><td><span class="${statusBadgeClass(r.status)}">${escapeHtml(translateStatus(r.status))}</span></td><td>+${r.candidates_created} / ~${r.candidates_updated} (${r.sources_failed} err)</td><td>${escapeHtml(fmtTime(r.started_at))}</td></tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_runs"))}</p>`;

  document.getElementById("agent-candidates-table").innerHTML = candidates.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>${escapeHtml(t("th_title"))}</th><th>${escapeHtml(t("th_level"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_action"))}</th></tr></thead><tbody>${candidates
        .slice(0, 20)
        .map(
          (c) => `<tr>
            <td>${escapeHtml(c.title)}</td>
            <td>${escapeHtml(c.government_level)}</td>
            <td><span class="${statusBadgeClass(c.review_status)}">${escapeHtml(translateStatus(c.review_status))}</span></td>
            <td>
              <button type="button" class="btn btn-secondary btn-inspect-cand" data-id="${c.id}">${escapeHtml(t("btn_inspect"))}</button>
              <button type="button" class="btn btn-secondary btn-extract-cand" data-id="${c.id}">${escapeHtml(t("btn_extract_ai"))}</button>
              <button type="button" class="btn btn-secondary btn-fetch-doc" data-id="${c.id}">${escapeHtml(t("btn_fetch_doc"))}</button>
            </td>
          </tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_candidates"))}</p>`;

  document.querySelectorAll(".btn-inspect-cand").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const c = await apiRequest(`/api/admin/scheme-discovery/candidates/${btn.getAttribute("data-id")}`);
        const detail = document.getElementById("agent-candidate-detail");
        detail.innerHTML = `<h4>${escapeHtml(c.title)}</h4><p>${escapeHtml(c.summary)}</p><p class="muted"><a href="${escapeHtml(c.source_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(c.source_url)}</a></p><pre style="white-space:pre-wrap;font-size:0.85rem;">${escapeHtml(c.source_excerpt || "")}</pre>`;
        detail.classList.remove("hidden");
      } catch (err) {
        showFeedback(err.message, true);
      }
    });
  });

  document.querySelectorAll(".btn-extract-cand").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await apiRequest(`/api/admin/scheme-extractions/candidates/${btn.getAttribute("data-id")}/extract`, { method: "POST" });
        showFeedback(t("msg_action_completed"));
        await reloadAll();
      } catch (err) {
        showFeedback(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });
  });

  document.querySelectorAll(".btn-fetch-doc").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await apiRequest(`/api/admin/scheme-discoveries/${btn.getAttribute("data-id")}/documents/fetch`, {
          method: "POST",
          body: JSON.stringify({}),
        });
        showFeedback(t("msg_action_completed"));
        await reloadAll();
      } catch (err) {
        showFeedback(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });
  });
}

function renderExtractionsAndDocs(extractions, docs, reloadAll) {
  document.getElementById("agent-extractions-table").innerHTML = extractions.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>${escapeHtml(t("th_scheme"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_confidence"))}</th><th>${escapeHtml(t("th_action"))}</th></tr></thead><tbody>${extractions
        .slice(0, 20)
        .map(
          (e) => `<tr>
            <td>#${e.id}</td>
            <td>${escapeHtml(e.extracted_data?.scheme_name || `Discovery #${e.discovery_id}`)}</td>
            <td><span class="${statusBadgeClass(e.extraction_status)}">${escapeHtml(translateStatus(e.extraction_status))}</span></td>
            <td>${escapeHtml(String(e.confidence_score))}</td>
            <td>
              <button type="button" class="btn btn-secondary btn-view-ext" data-id="${e.id}">${escapeHtml(t("btn_inspect"))}</button>
              <button type="button" class="btn btn-primary btn-review-ext" data-id="${e.id}" data-decision="verified">${escapeHtml(t("btn_verify"))}</button>
              <button type="button" class="btn btn-secondary btn-review-ext" data-id="${e.id}" data-decision="rejected">${escapeHtml(t("btn_reject"))}</button>
            </td>
          </tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_extractions"))}</p>`;

  document.querySelectorAll(".btn-view-ext").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const e = await apiRequest(`/api/admin/scheme-extractions/${btn.getAttribute("data-id")}`);
        const detail = document.getElementById("agent-extraction-detail");
        detail.innerHTML = `
          <h4>Extraction #${e.id} (${escapeHtml(e.extraction_status)})</h4>
          <p><strong>Unknown:</strong> ${escapeHtml((e.unknown_fields || []).join(", ") || t("msg_none"))}</p>
          <p><strong>Conflicts:</strong> ${escapeHtml((e.conflicting_information || []).join("; ") || t("msg_none"))}</p>
          <pre style="white-space:pre-wrap;font-size:0.82rem;">${escapeHtml(JSON.stringify(e.extracted_data, null, 2))}</pre>
          <pre style="white-space:pre-wrap;font-size:0.82rem;">${escapeHtml(JSON.stringify(e.evidence_map, null, 2))}</pre>
        `;
        detail.classList.remove("hidden");
      } catch (err) {
        showFeedback(err.message, true);
      }
    });
  });

  document.querySelectorAll(".btn-review-ext").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const decision = btn.getAttribute("data-decision");
      if (!window.confirm(t("msg_confirm_action"))) return;
      try {
        await apiRequest(`/api/admin/scheme-extractions/${btn.getAttribute("data-id")}/review`, {
          method: "POST",
          body: JSON.stringify({ decision, review_notes: `Reviewed via Admin Agent Console (${decision})` }),
        });
        showFeedback(t("msg_action_completed"));
        await reloadAll();
      } catch (err) {
        showFeedback(err.message, true);
      }
    });
  });

  document.getElementById("agent-documents-table").innerHTML = docs.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>${escapeHtml(t("th_format"))}</th><th>${escapeHtml(t("th_status"))}</th><th>OCR</th><th>${escapeHtml(t("th_action"))}</th></tr></thead><tbody>${docs
        .slice(0, 20)
        .map(
          (d) => `<tr>
            <td>#${d.id}</td>
            <td>${escapeHtml(d.detected_format)}</td>
            <td><span class="${statusBadgeClass(d.processing_status)}">${escapeHtml(translateStatus(d.processing_status))}</span></td>
            <td>${d.ocr_required ? escapeHtml(t("status_ocr_required")) : escapeHtml(t("opt_no"))}</td>
            <td>${d.processing_status === "failed" ? `<button type="button" class="btn btn-secondary btn-retry-doc" data-id="${d.id}">${escapeHtml(t("btn_retry"))}</button>` : escapeHtml(t("msg_na"))}</td>
          </tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_docs_admin"))}</p>`;

  document.querySelectorAll(".btn-retry-doc").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await apiRequest(`/api/admin/official-documents/${btn.getAttribute("data-id")}/retry`, { method: "POST" });
        showFeedback(t("msg_action_completed"));
        await reloadAll();
      } catch (err) {
        showFeedback(err.message, true);
      }
    });
  });
}

function renderApprovals(versions, rules, reloadAll) {
  document.getElementById("agent-scheme-versions").innerHTML = versions.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>${escapeHtml(t("th_type"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_diff"))}</th><th>${escapeHtml(t("th_action"))}</th></tr></thead><tbody>${versions
        .slice(0, 20)
        .map(
          (v) => `<tr>
            <td>#${v.id} (v${v.version_number})</td>
            <td>${escapeHtml(v.proposal_type)}</td>
            <td><span class="${statusBadgeClass(v.approval_status)}">${escapeHtml(translateStatus(v.approval_status))}</span></td>
            <td><details><summary>${escapeHtml(v.proposed_values?.name || v.proposed_values?.scheme_code || "Details")}</summary><pre style="white-space:pre-wrap;font-size:0.8rem;">Prev: ${escapeHtml(JSON.stringify(v.previous_values))}\nNext: ${escapeHtml(JSON.stringify(v.proposed_values))}</pre></details></td>
            <td>${
              v.approval_status === "pending_approval"
                ? `<button type="button" class="btn btn-primary btn-review-sv" data-id="${v.id}" data-decision="approved">${escapeHtml(t("btn_approve"))}</button> <button type="button" class="btn btn-secondary btn-review-sv" data-id="${v.id}" data-decision="rejected">${escapeHtml(t("btn_reject"))}</button>`
                : escapeHtml(fmtTime(v.reviewed_at))
            }</td>
          </tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_proposals"))}</p>`;

  document.querySelectorAll(".btn-review-sv").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!window.confirm(t("msg_confirm_action"))) return;
      const decision = btn.getAttribute("data-decision");
      try {
        await apiRequest(`/api/admin/scheme-versions/${btn.getAttribute("data-id")}/review`, {
          method: "POST",
          body: JSON.stringify({ decision, review_notes: `Reviewed via console (${decision})` }),
        });
        showFeedback(t("msg_action_completed"));
        await reloadAll();
      } catch (err) {
        showFeedback(err.message, true);
      }
    });
  });

  document.getElementById("agent-proposed-rules").innerHTML = rules.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>${escapeHtml(t("th_version"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_criteria"))}</th><th>${escapeHtml(t("th_action"))}</th></tr></thead><tbody>${rules
        .slice(0, 20)
        .map(
          (r) => `<tr>
            <td>#${r.id}</td>
            <td>v${escapeHtml(r.rule_version)} (${r.is_active ? "Active" : "Inactive"})</td>
            <td><span class="${statusBadgeClass(r.status)}">${escapeHtml(translateStatus(r.status))}</span></td>
            <td><details><summary>${r.criteria_payload.length} criteria</summary><pre style="white-space:pre-wrap;font-size:0.8rem;">${escapeHtml(JSON.stringify(r.criteria_payload, null, 2))}</pre></details></td>
            <td>${
              r.status === "pending_review"
                ? `<button type="button" class="btn btn-primary btn-review-rule" data-id="${r.id}" data-decision="active">${escapeHtml(t("btn_approve_activate"))}</button> <button type="button" class="btn btn-secondary btn-review-rule" data-id="${r.id}" data-decision="rejected">${escapeHtml(t("btn_reject"))}</button>`
                : escapeHtml(fmtTime(r.reviewed_at))
            }</td>
          </tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_rules"))}</p>`;

  document.querySelectorAll(".btn-review-rule").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!window.confirm(t("msg_confirm_action"))) return;
      const decision = btn.getAttribute("data-decision");
      try {
        await apiRequest(`/api/admin/proposed-eligibility-rules/${btn.getAttribute("data-id")}/review`, {
          method: "POST",
          body: JSON.stringify({ decision, review_notes: `Rule reviewed via console (${decision})` }),
        });
        showFeedback(t("msg_action_completed"));
        await reloadAll();
      } catch (err) {
        showFeedback(err.message, true);
      }
    });
  });
}

function renderMatching(matching) {
  const oc = matching.outcome_counts || {};
  document.getElementById("agent-matching-outcomes").innerHTML = [
    ["status_likely_eligible", oc.likely_eligible || 0],
    ["status_insufficient_information", oc.insufficient_information || 0],
    ["status_manual_verification", oc.manual_verification || 0],
    ["status_not_eligible", oc.not_eligible || 0],
  ]
    .map(
      ([k, v]) => `<article class="card stat-card"><p class="muted">${escapeHtml(t(k))}</p><p class="stat-value">${v}</p></article>`
    )
    .join("");

  const schemes = matching.scheme_summaries || [];
  document.getElementById("agent-scheme-matching").innerHTML = schemes.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>${escapeHtml(t("th_scheme"))}</th><th>${escapeHtml(t("status_likely_eligible"))}</th><th>${escapeHtml(t("status_insufficient_information"))}</th><th>${escapeHtml(t("status_manual_verification"))}</th><th>${escapeHtml(t("status_not_eligible"))}</th></tr></thead><tbody>${schemes
        .map(
          (s) => `<tr><td>${escapeHtml(s.scheme_name)}</td><td>${s.likely_eligible}</td><td>${s.insufficient_information}</td><td>${s.manual_verification}</td><td>${s.not_eligible}</td></tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_matching"))}</p>`;

  const events = matching.recent_events || [];
  document.getElementById("agent-recent-match-events").innerHTML = events.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>${escapeHtml(t("th_scheme"))}</th><th>${escapeHtml(t("th_type"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_created"))}</th></tr></thead><tbody>${events
        .slice(0, 15)
        .map(
          (e) => `<tr><td>#${e.id}</td><td>${escapeHtml(e.scheme_name)}</td><td>${escapeHtml(e.event_type)}</td><td><span class="${statusBadgeClass(e.status)}">${escapeHtml(translateStatus(e.status))}</span></td><td>${escapeHtml(fmtTime(e.created_at))}</td></tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_matching"))}</p>`;
}

function renderWhatsApp(waStatus, templates, dispatchData, pending, failed, deliveries, emailDeliveries, reloadAll) {
  const warnEl = document.getElementById("agent-scheduler-warning");
  if (!dispatchData.scheduler?.scheduler_active) {
    warnEl.textContent = t("msg_scheduler_disabled_warning");
    warnEl.classList.remove("hidden");
  } else {
    warnEl.classList.add("hidden");
  }

  document.getElementById("agent-wa-config-status").innerHTML = `
    <p class="muted"><strong>API:</strong> ${escapeHtml(waStatus.api_version)} · <strong>Ready:</strong> ${waStatus.is_ready_for_sending ? t("opt_yes") : t("opt_no")} · <strong>App Secret:</strong> ${waStatus.app_secret_configured ? t("status_enabled") : t("status_disabled")}</p>
  `;

  document.getElementById("agent-wa-templates").innerHTML = `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>${escapeHtml(t("th_type"))}</th><th>${escapeHtml(t("th_language"))}</th><th>${escapeHtml(t("th_name"))}</th><th>${escapeHtml(t("th_status"))}</th></tr></thead><tbody>${templates
    .map(
      (tpl) => `<tr><td>${escapeHtml(tpl.event_type)}</td><td>${escapeHtml(tpl.language_code)}</td><td>${escapeHtml(tpl.template_name)}</td><td>${tpl.is_approved ? escapeHtml(t("status_approved")) : escapeHtml(t("status_pending"))}</td></tr>`
    )
    .join("")}</tbody></table></div>`;

  const runs = dispatchData.runs || [];
  document.getElementById("agent-dispatch-runs").innerHTML = runs.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>${escapeHtml(t("th_trigger"))}</th><th>${escapeHtml(t("th_status"))}</th><th>Sent/Skip/Fail</th><th>${escapeHtml(t("th_started"))}</th></tr></thead><tbody>${runs
        .slice(0, 10)
        .map(
          (r) => `<tr><td>#${r.id}</td><td>${escapeHtml(r.trigger_type)}</td><td><span class="${statusBadgeClass(r.status)}">${escapeHtml(translateStatus(r.status))}</span></td><td>${r.events_sent} / ${r.events_skipped} / ${r.events_failed}</td><td>${escapeHtml(fmtTime(r.started_at))}</td></tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_empty_runs"))}</p>`;

  document.getElementById("agent-pending-notifs").innerHTML = pending.length
    ? `<ul class="criteria-list">${pending.slice(0, 10).map((n) => `<li>#${n.id} (${escapeHtml(n.event_type)})</li>`).join("")}</ul>`
    : `<p class="muted">${escapeHtml(t("msg_none"))}</p>`;

  document.getElementById("agent-failed-notifs").innerHTML = failed.length
    ? `<ul class="criteria-list">${failed
        .slice(0, 10)
        .map(
          (n) => `<li>#${n.id} (${escapeHtml(n.event_type)}): ${escapeHtml(n.last_error || "failed")} <button type="button" class="btn btn-secondary btn-retry-notif" data-id="${n.id}">${escapeHtml(t("btn_retry"))}</button></li>`
        )
        .join("")}</ul>`
    : `<p class="muted">${escapeHtml(t("msg_none"))}</p>`;

  document.querySelectorAll(".btn-retry-notif").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await apiRequest(`/api/admin/notifications/${btn.getAttribute("data-id")}/retry`, { method: "POST" });
        showFeedback(t("msg_action_completed"));
        await reloadAll();
      } catch (err) {
        showFeedback(err.message, true);
      }
    });
  });

  document.getElementById("agent-wa-deliveries").innerHTML = deliveries.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>Template</th><th>Lang</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_error"))}</th></tr></thead><tbody>${deliveries
        .slice(0, 15)
        .map(
          (d) => `<tr><td>#${d.id}</td><td>${escapeHtml(d.template_name || "")}</td><td>${escapeHtml(d.language_code || "")}</td><td><span class="${statusBadgeClass(d.delivery_status)}">${escapeHtml(translateStatus(d.delivery_status))}</span></td><td>${escapeHtml(d.error_message || "")}</td></tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_no_wa_deliveries"))}</p>`;

  const emailEl = document.getElementById("agent-email-deliveries");
  if (emailEl) {
    emailEl.innerHTML = (emailDeliveries || []).length
      ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>ID</th><th>${escapeHtml(t("th_subject"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_error"))}</th></tr></thead><tbody>${emailDeliveries
          .slice(0, 15)
          .map(
            (e) => `<tr><td>#${e.id}</td><td>${escapeHtml(e.subject || "")}</td><td><span class="${statusBadgeClass(e.delivery_status)}">${escapeHtml(translateStatus(e.delivery_status))}</span></td><td>${escapeHtml(e.error_message || "")}</td></tr>`
          )
          .join("")}</tbody></table></div>`
      : `<p class="muted">${escapeHtml(t("msg_no_email_deliveries"))}</p>`;
  }
}

function renderAudit(audit) {
  document.getElementById("agent-audit-table").innerHTML = audit.length
    ? `<div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>${escapeHtml(t("th_category"))}</th><th>${escapeHtml(t("th_action"))}</th><th>${escapeHtml(t("th_status"))}</th><th>${escapeHtml(t("th_summary"))}</th><th>${escapeHtml(t("th_created"))}</th></tr></thead><tbody>${audit
        .map(
          (a) => `<tr><td>${escapeHtml(a.category)}</td><td>${escapeHtml(a.action)}</td><td><span class="${statusBadgeClass(a.status)}">${escapeHtml(translateStatus(a.status))}</span></td><td>${escapeHtml(a.summary)}</td><td>${escapeHtml(fmtTime(a.timestamp))}</td></tr>`
        )
        .join("")}</tbody></table></div>`
    : `<p class="muted">${escapeHtml(t("msg_none"))}</p>`;
}

document.addEventListener("DOMContentLoaded", async () => {
  const loadingEl = document.getElementById("agent-loading");
  const errorEl = document.getElementById("agent-error");
  const contentEl = document.getElementById("agent-content");

  const user = await fetchCurrentUser();
  if (!user) {
    window.location.href = "/login";
    return;
  }
  if (user.role !== "admin") {
    loadingEl.classList.add("hidden");
    errorEl.textContent = t("msg_access_denied_admin");
    errorEl.classList.remove("hidden");
    return;
  }

  let latestSnapshot = null;

  async function loadAll() {
    const [
      overview,
      sources,
      runs,
      candidates,
      extractions,
      docs,
      versions,
      rules,
      matching,
      waStatus,
      templates,
      dispatchData,
      pending,
      failed,
      deliveries,
      emailDeliveries,
      audit,
    ] = await Promise.all([
      apiRequest("/api/admin/agent-dashboard/overview"),
      apiRequest("/api/admin/scheme-discovery/sources"),
      apiRequest("/api/admin/scheme-discovery/runs"),
      apiRequest("/api/admin/scheme-discovery/candidates"),
      apiRequest("/api/admin/scheme-extractions"),
      apiRequest("/api/admin/agent-dashboard/documents"),
      apiRequest("/api/admin/agent-dashboard/scheme-versions"),
      apiRequest("/api/admin/proposed-eligibility-rules"),
      apiRequest("/api/admin/agent-dashboard/matching-summary"),
      apiRequest("/api/admin/whatsapp/status"),
      apiRequest("/api/admin/whatsapp/templates"),
      apiRequest("/api/admin/notifications/dispatch-runs"),
      apiRequest("/api/admin/notifications/pending"),
      apiRequest("/api/admin/notifications/failed"),
      apiRequest("/api/admin/agent-dashboard/whatsapp-deliveries-redacted"),
      apiRequest("/api/admin/agent-dashboard/email-deliveries-redacted"),
      apiRequest("/api/admin/agent-dashboard/audit"),
    ]);

    latestSnapshot = {
      overview,
      sources,
      runs,
      candidates,
      extractions,
      docs,
      versions,
      rules,
      matching,
      waStatus,
      templates,
      dispatchData,
      pending,
      failed,
      deliveries,
      emailDeliveries,
      audit,
    };

    renderOverview(overview);
    renderDiscovery(sources, runs, candidates, loadAll);
    renderExtractionsAndDocs(extractions, docs, loadAll);
    renderApprovals(versions, rules, loadAll);
    renderMatching(matching);
    renderWhatsApp(waStatus, templates, dispatchData, pending, failed, deliveries, emailDeliveries, loadAll);
    renderAudit(audit);
  }

  try {
    await loadAll();
    loadingEl.classList.add("hidden");
    contentEl.classList.remove("hidden");

    document.getElementById("btn-admin-refresh-all")?.addEventListener("click", loadAll);
    document.getElementById("btn-trigger-discovery")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      try {
        await apiRequest("/api/admin/scheme-discovery/run", { method: "POST" });
        showFeedback(t("msg_action_completed"));
        await loadAll();
      } catch (err) {
        showFeedback(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });
    document.getElementById("btn-trigger-dispatch")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      try {
        await apiRequest("/api/admin/notifications/dispatch", { method: "POST" });
        showFeedback(t("msg_action_completed"));
        await loadAll();
      } catch (err) {
        showFeedback(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });
    document.addEventListener("krishisetu:languagechange", () => {
      if (latestSnapshot) {
        renderOverview(latestSnapshot.overview);
        renderDiscovery(latestSnapshot.sources, latestSnapshot.runs, latestSnapshot.candidates, loadAll);
        renderExtractionsAndDocs(latestSnapshot.extractions, latestSnapshot.docs, loadAll);
        renderApprovals(latestSnapshot.versions, latestSnapshot.rules, loadAll);
        renderMatching(latestSnapshot.matching);
        renderWhatsApp(
          latestSnapshot.waStatus,
          latestSnapshot.templates,
          latestSnapshot.dispatchData,
          latestSnapshot.pending,
          latestSnapshot.failed,
          latestSnapshot.deliveries,
          latestSnapshot.emailDeliveries,
          loadAll
        );
        renderAudit(latestSnapshot.audit);
      }
    });
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
});
