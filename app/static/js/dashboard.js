import {
  apiRequest,
  escapeHtml,
  fetchCurrentUser,
  formatLabel,
  statusBadgeClass,
} from "/static/js/api.js";
import { t, translateStatus } from "/static/js/i18n.js";

function renderSchemeMatchCard(item) {
  const readiness = item.document_readiness || {};
  const missingDocs = (readiness.missing_documents || []).map((d) => d.label || d.document_type);
  const unknownDocs = (readiness.unknown_documents || []).map((d) => d.label || d.document_type);
  const missingCombined = [...missingDocs, ...unknownDocs];
  const pct = readiness.readiness_percentage ?? 0;

  return `
    <article class="card">
      <div style="display:flex;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;">
        <h3>${escapeHtml(item.scheme_name)}</h3>
        <span class="${statusBadgeClass(item.eligibility_outcome)}">${escapeHtml(
          translateStatus(item.eligibility_outcome)
        )}</span>
      </div>
      <p class="muted">${escapeHtml(item.department)} · ${escapeHtml(item.government_level.toUpperCase())} · v${escapeHtml(
        String(item.scheme_version)
      )}${item.rule_version ? ` / ${escapeHtml(t("label_rule_version") || "Rule")} v${escapeHtml(item.rule_version)}` : ""}</p>
      <p>${escapeHtml(item.explanation)}</p>
      <p class="muted"><strong>${escapeHtml(t("label_doc_readiness"))}:</strong> ${escapeHtml(String(pct))}%${
        missingCombined.length
          ? ` — <strong>${escapeHtml(t("label_missing_docs"))}:</strong> ${escapeHtml(missingCombined.join(", "))}`
          : ""
      }</p>
      <div class="actions-row">
        <a class="btn btn-secondary" href="/schemes/${item.scheme_id}">${escapeHtml(
          t("msg_view_scheme_details")
        )}</a>
        <a class="btn btn-secondary" href="/documents?scheme_id=${item.scheme_id}">${escapeHtml(
          t("btn_prepare_documents")
        )}</a>
        <a class="btn btn-secondary" href="/action-plan?scheme_id=${item.scheme_id}">${escapeHtml(
          t("btn_view_action_plan")
        )}</a>
        ${
          item.application_url
            ? `<a class="btn btn-secondary" href="${escapeHtml(item.application_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(
                t("btn_official_portal")
              )}</a>`
            : ""
        }
      </div>
    </article>
  `;
}

function renderWhatsAppSection(waStatus) {
  const bannerEl = document.getElementById("dash-wa-pref-banner");
  const listEl = document.getElementById("dash-wa-deliveries");
  if (!bannerEl || !listEl) return;

  if (!waStatus) {
    bannerEl.textContent = t("msg_wa_disabled");
    listEl.innerHTML = "";
    return;
  }

  if (waStatus.opt_out) {
    bannerEl.textContent = t("msg_wa_opted_out");
  } else if (!waStatus.whatsapp_opt_in || !waStatus.notifications_enabled) {
    bannerEl.textContent = t("msg_wa_disabled");
  } else if (!waStatus.whatsapp_number_verified) {
    bannerEl.textContent = t("msg_wa_enabled_unverified");
  } else {
    bannerEl.textContent = t("msg_wa_enabled_verified");
  }

  const items = waStatus.items || [];
  if (!items.length) {
    listEl.innerHTML = `<p class="muted">${escapeHtml(t("msg_no_wa_deliveries"))}</p>`;
    return;
  }

  listEl.innerHTML = `<ul class="criteria-list">${items
    .map((item) => {
      const effectiveStatus = item.delivery_status || item.event_status;
      const statusLabel =
        effectiveStatus === "sent"
          ? t("status_wa_sent_awaiting")
          : translateStatus(effectiveStatus);
      return `<li><strong>${escapeHtml(item.scheme_name)}</strong> (${escapeHtml(
        item.event_type.replace(/_/g, " ")
      )}) — <span class="${statusBadgeClass(effectiveStatus)}">${escapeHtml(statusLabel)}</span></li>`;
    })
    .join("")}</ul>`;
}

function renderDashboard(farmer, matching, notifications, waStatus) {
  document.getElementById("dash-farmer-name").textContent = farmer.full_name;
  document.getElementById("dash-farmer-location").textContent = `${farmer.district}, ${farmer.state}`;

  const comp = farmer.completeness;
  document.getElementById("dash-pct-text").textContent = `${comp.completeness_percentage}%`;
  document.getElementById("dash-pct-bar").style.width = `${comp.completeness_percentage}%`;

  const pendingEl = document.getElementById("dash-pending-fields");
  const schemeMissingEntries = Object.entries(comp.scheme_missing_fields || {});
  if (schemeMissingEntries.length) {
    pendingEl.innerHTML = schemeMissingEntries
      .map(
        ([code, fields]) =>
          `<li><strong>${escapeHtml(code)}:</strong> ${escapeHtml(
            fields.map((f) => formatLabel(f.field)).join(", ")
          )}</li>`
      )
      .join("");
  } else {
    pendingEl.innerHTML = `<li>${escapeHtml(t("msg_no_pending_scheme_fields"))}</li>`;
  }

  const results = matching.results || [];
  const newlyMatchedEl = document.getElementById("dash-newly-matched");
  const newlyMatchedItems = results.filter((r) => r.is_newly_matched);
  const recentAlerts = (notifications || []).slice(0, 3);
  if (newlyMatchedItems.length) {
    newlyMatchedEl.innerHTML = newlyMatchedItems.map(renderSchemeMatchCard).join("");
  } else if (recentAlerts.length) {
    newlyMatchedEl.innerHTML = `<ul class="criteria-list">${recentAlerts
      .map(
        (ev) =>
          `<li><strong>${escapeHtml(ev.payload?.scheme_name || ev.event_type)}</strong> — ${escapeHtml(
            ev.payload?.message || ev.event_type.replace(/_/g, " ")
          )}</li>`
      )
      .join("")}</ul>`;
  } else {
    newlyMatchedEl.innerHTML = `<p class="muted">${escapeHtml(t("msg_no_newly_matched"))}</p>`;
  }

  const missingDocsEl = document.getElementById("dash-missing-docs");
  const docsWithGaps = results.filter((r) => {
    const rd = r.document_readiness || {};
    return (rd.missing_documents || []).length > 0 || (rd.unknown_documents || []).length > 0;
  });
  if (docsWithGaps.length) {
    missingDocsEl.innerHTML = `<ul class="criteria-list">${docsWithGaps
      .map((r) => {
        const rd = r.document_readiness || {};
        const gaps = [...(rd.missing_documents || []), ...(rd.unknown_documents || [])].map(
          (d) => d.label || d.document_type
        );
        return `<li><strong>${escapeHtml(r.scheme_name)}:</strong> ${escapeHtml(
          gaps.join(", ")
        )} <a href="/documents?scheme_id=${r.scheme_id}">${escapeHtml(
          t("btn_prepare_documents")
        )}</a> · <a href="/action-plan?scheme_id=${r.scheme_id}">${escapeHtml(
          t("btn_view_action_plan")
        )}</a></li>`;
      })
      .join("")}</ul>`;
  } else {
    missingDocsEl.innerHTML = `<p class="muted">${escapeHtml(t("msg_no_missing_docs"))}</p>`;
  }

  const likely = results.filter((r) => r.eligibility_outcome === "likely_eligible");
  const needsInfo = results.filter(
    (r) =>
      r.eligibility_outcome === "insufficient_information" ||
      r.eligibility_outcome === "manual_verification" ||
      r.eligibility_outcome === "unassessed"
  );
  const notEligible = results.filter((r) => r.eligibility_outcome === "not_eligible");

  document.getElementById("dash-likely-eligible").innerHTML = likely.length
    ? likely.map(renderSchemeMatchCard).join("")
    : `<p class="muted">${escapeHtml(t("msg_no_likely_eligible"))}</p>`;

  document.getElementById("dash-needs-info").innerHTML = needsInfo.length
    ? needsInfo.map(renderSchemeMatchCard).join("")
    : `<p class="muted">${escapeHtml(t("msg_no_needs_more_info"))}</p>`;

  document.getElementById("dash-not-eligible").innerHTML = notEligible.length
    ? notEligible.map(renderSchemeMatchCard).join("")
    : `<p class="muted">${escapeHtml(t("msg_no_not_eligible"))}</p>`;

  renderWhatsAppSection(waStatus);
}

document.addEventListener("DOMContentLoaded", async () => {
  const loadingEl = document.getElementById("dashboard-loading");
  const errorEl = document.getElementById("dashboard-error");
  const emptyEl = document.getElementById("dashboard-empty");
  const contentEl = document.getElementById("dashboard-content");
  const refreshBtn = document.getElementById("btn-refresh-matches");

  const user = await fetchCurrentUser();
  if (!user) {
    window.location.href = "/login";
    return;
  }
  if (user.role !== "farmer") {
    loadingEl.classList.add("hidden");
    errorEl.textContent = t("msg_access_denied_farmer_dashboard");
    errorEl.classList.remove("hidden");
    return;
  }

  const farmerId = user.farmer_id;
  if (!farmerId) {
    loadingEl.classList.add("hidden");
    emptyEl.classList.remove("hidden");
    return;
  }

  let currentFarmer = null;
  let currentMatching = null;
  let currentNotifications = [];
  let currentWaStatus = null;

  async function loadDashboard(runRefresh = false) {
    const matchEndpoint = runRefresh
      ? apiRequest(`/api/matching/farmers/${farmerId}/refresh`, { method: "POST" })
      : apiRequest(`/api/matching/farmers/${farmerId}/run`, { method: "POST" });
    const [farmer, matching, notifications, waStatus, waPref] = await Promise.all([
      apiRequest(`/api/farmers/${farmerId}`),
      matchEndpoint,
      apiRequest(`/api/matching/farmers/${farmerId}/notifications`),
      apiRequest(`/api/whatsapp/farmers/${farmerId}/notifications`),
      apiRequest(`/api/whatsapp/farmers/${farmerId}/preferences`),
    ]);
    currentFarmer = farmer;
    currentMatching = matching;
    currentNotifications = notifications;
    currentWaStatus = waStatus;
    const numInput = document.getElementById("wa-number-input");
    const langSelect = document.getElementById("wa-lang-select");
    if (numInput && waPref.whatsapp_number) numInput.value = waPref.whatsapp_number;
    if (langSelect && waPref.preferred_language) langSelect.value = waPref.preferred_language;
    renderDashboard(currentFarmer, currentMatching, currentNotifications, currentWaStatus);
  }

  try {
    await loadDashboard(false);
    document.addEventListener("krishisetu:languagechange", () => {
      if (currentFarmer && currentMatching) {
        renderDashboard(currentFarmer, currentMatching, currentNotifications, currentWaStatus);
      }
    });
    const toggleWaBtn = document.getElementById("btn-toggle-wa-prefs");
    const waPanel = document.getElementById("dash-wa-prefs-panel");
    const waFeedback = document.getElementById("dash-wa-pref-feedback");
    if (toggleWaBtn && waPanel) {
      toggleWaBtn.addEventListener("click", () => waPanel.classList.toggle("hidden"));
    }
    const optInBtn = document.getElementById("btn-wa-opt-in");
    if (optInBtn) {
      optInBtn.addEventListener("click", async () => {
        const numVal = document.getElementById("wa-number-input")?.value.trim() || null;
        const langVal = document.getElementById("wa-lang-select")?.value || "en";
        try {
          await apiRequest(`/api/whatsapp/farmers/${farmerId}/preferences`, {
            method: "PUT",
            body: JSON.stringify({
              whatsapp_number: numVal,
              whatsapp_opt_in: true,
              notifications_enabled: true,
              preferred_language: langVal,
            }),
          });
          if (waFeedback) waFeedback.textContent = t("msg_wa_prefs_saved");
          await loadDashboard(false);
        } catch (err) {
          if (waFeedback) waFeedback.textContent = err.message;
        }
      });
    }
    const optOutBtn = document.getElementById("btn-wa-opt-out");
    if (optOutBtn) {
      optOutBtn.addEventListener("click", async () => {
        try {
          await apiRequest(`/api/whatsapp/farmers/${farmerId}/preferences`, {
            method: "PUT",
            body: JSON.stringify({ opt_out: true }),
          });
          if (waFeedback) waFeedback.textContent = t("msg_wa_prefs_saved");
          await loadDashboard(false);
        } catch (err) {
          if (waFeedback) waFeedback.textContent = err.message;
        }
      });
    }
    if (refreshBtn) {
      refreshBtn.addEventListener("click", async () => {
        refreshBtn.disabled = true;
        refreshBtn.textContent = t("msg_refreshing_matches");
        try {
          await loadDashboard(true);
        } catch (err) {
          errorEl.textContent = err.message;
          errorEl.classList.remove("hidden");
        } finally {
          refreshBtn.disabled = false;
          refreshBtn.textContent = t("btn_refresh_matches");
        }
      });
    }
    loadingEl.classList.add("hidden");
    contentEl.classList.remove("hidden");
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
});
