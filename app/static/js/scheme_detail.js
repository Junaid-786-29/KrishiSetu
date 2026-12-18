import {
  apiRequest,
  escapeHtml,
  fetchCurrentUser,
  formatLabel,
  statusBadgeClass,
} from "/static/js/api.js";
import { t, translateStatus } from "/static/js/i18n.js";

function renderCriteriaItems(items, emptyText) {
  if (!items || !items.length) {
    return `<li class="muted">${escapeHtml(emptyText)}</li>`;
  }
  return items.map((c) => `<li>${escapeHtml(c.label)}</li>`).join("");
}

function renderSchemeDetail(scheme, match) {
  document.getElementById("detail-name").textContent = scheme.scheme_name;
  document.getElementById("detail-dept").textContent = `${scheme.department} · ${scheme.state}`;
  const statusBadge = document.getElementById("detail-status-badge");
  statusBadge.textContent = translateStatus(scheme.operational_status);
  statusBadge.className = statusBadgeClass(scheme.operational_status);

  const warningEl = document.getElementById("detail-status-warning");
  if (scheme.status_warning) {
    warningEl.textContent = scheme.status_warning;
    warningEl.classList.remove("hidden");
  }

  document.getElementById("detail-description").textContent = scheme.description;
  document.getElementById("detail-eligibility-summary").textContent = scheme.eligibility_summary;

  const benefitsEl = document.getElementById("detail-benefits");
  const benefitEntries = Object.entries(scheme.benefits || {});
  benefitsEl.innerHTML = benefitEntries.length
    ? benefitEntries
        .map(([k, v]) => `<li><strong>${escapeHtml(formatLabel(k))}:</strong> ${escapeHtml(v)}</li>`)
        .join("")
    : `<li>${escapeHtml(scheme.benefit_type)}</li>`;

  const docsEl = document.getElementById("detail-documents");
  docsEl.innerHTML = (scheme.required_documents || []).length
    ? scheme.required_documents.map((doc) => `<li>${escapeHtml(doc)}</li>`).join("")
    : `<li class="muted">${escapeHtml(t("msg_refer_official_docs"))}</li>`;

  const assessmentSection = document.getElementById("detail-assessment-section");
  if (match) {
    const outcomeBadge = document.getElementById("detail-outcome-badge");
    outcomeBadge.textContent = translateStatus(match.eligibility_status);
    outcomeBadge.className = statusBadgeClass(match.eligibility_status);
    document.getElementById("detail-explanation").textContent = match.explanation;
    document.getElementById("detail-matched").innerHTML = renderCriteriaItems(
      match.matched_criteria,
      t("msg_no_criteria_matched")
    );
    document.getElementById("detail-unmet").innerHTML = renderCriteriaItems(
      match.unmet_criteria,
      t("msg_no_unmet_criteria")
    );
    document.getElementById("detail-unknown").innerHTML = renderCriteriaItems(
      match.unknown_criteria,
      t("msg_no_missing_info")
    );
    assessmentSection.classList.remove("hidden");
  }

  const sourceLink = document.getElementById("detail-official-source");
  if (scheme.official_source_url) {
    sourceLink.href = scheme.official_source_url;
    sourceLink.textContent = scheme.official_source_url;
  } else {
    sourceLink.classList.add("hidden");
  }

  const applyLink = document.getElementById("detail-apply-link");
  if (scheme.application_url) {
    applyLink.href = scheme.application_url;
  } else {
    applyLink.classList.add("hidden");
  }

  document.getElementById("detail-verified-at").textContent = scheme.last_verified_at
    ? new Date(scheme.last_verified_at).toLocaleDateString()
    : t("msg_unverified_date");
}

document.addEventListener("DOMContentLoaded", async () => {
  const container = document.getElementById("scheme-detail-root");
  const schemeId = Number(container.getAttribute("data-scheme-id"));
  const loadingEl = document.getElementById("detail-loading");
  const errorEl = document.getElementById("detail-error");
  const contentEl = document.getElementById("detail-content");

  try {
    const scheme = await apiRequest(`/api/schemes/${schemeId}`);
    const user = await fetchCurrentUser();
    const farmerId = user && user.role === "farmer" ? user.farmer_id : null;
    let match = null;

    if (farmerId) {
      try {
        const discovery = await apiRequest(
          `/api/schemes/discover/${farmerId}?include_synthetic=true`
        );
        match = discovery.schemes.find((entry) => entry.scheme.id === schemeId) || null;
      } catch (_err) {
        match = null;
      }
    }

    renderSchemeDetail(scheme, match);
    document.addEventListener("krishisetu:languagechange", () => renderSchemeDetail(scheme, match));

    loadingEl.classList.add("hidden");
    contentEl.classList.remove("hidden");
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
});
