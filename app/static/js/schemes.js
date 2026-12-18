import {
  apiRequest,
  escapeHtml,
  fetchCurrentUser,
  statusBadgeClass,
} from "/static/js/api.js";
import { t, translateStatus } from "/static/js/i18n.js";

let lastItems = [];
let lastHasDiscovery = false;

function renderSchemeCard(entry, hasDiscovery) {
  const s = hasDiscovery ? entry.scheme : entry;
  const statusWarning = entry.status_warning;
  const benefitSummary =
    s.benefits && Object.keys(s.benefits).length
      ? Object.values(s.benefits)[0]
      : s.benefit_type;

  return `
    <article class="card">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;flex-wrap:wrap;">
        <div>
          <h3>${escapeHtml(s.scheme_name)}</h3>
          <p class="muted">${escapeHtml(s.department)} · ${escapeHtml(s.state)}</p>
        </div>
        <div style="display:flex;gap:0.4rem;flex-wrap:wrap;">
          <span class="${statusBadgeClass(s.operational_status)}">${escapeHtml(
            translateStatus(s.operational_status)
          )}</span>
          ${
            hasDiscovery
              ? `<span class="${statusBadgeClass(entry.eligibility_status)}">${escapeHtml(
                  translateStatus(entry.eligibility_status)
                )}</span>`
              : ""
          }
        </div>
      </div>
      <p>${escapeHtml(s.description)}</p>
      <p><strong>${escapeHtml(t("msg_benefits_label"))}</strong> ${escapeHtml(benefitSummary)}</p>
      ${
        hasDiscovery
          ? `<p><strong>${escapeHtml(t("msg_match_category_label"))}</strong> ${escapeHtml(
              translateStatus(entry.match_category)
            )}</p>`
          : ""
      }
      ${
        statusWarning
          ? `<div class="alert alert-warning">${escapeHtml(statusWarning)}</div>`
          : ""
      }
      <div class="actions-row">
        <a class="btn btn-primary" href="/schemes/${s.id}">${escapeHtml(t("msg_view_details"))}</a>
      </div>
    </article>
  `;
}

async function loadSchemes() {
  const loadingEl = document.getElementById("schemes-loading");
  const errorEl = document.getElementById("schemes-error");
  const emptyEl = document.getElementById("schemes-empty");
  const listEl = document.getElementById("schemes-list");

  const scope = document.getElementById("filter-scope").value;
  const category = document.getElementById("filter-category").value;
  const opStatus = document.getElementById("filter-status").value;
  const includeSynthetic = document.getElementById("filter-synthetic").checked;
  const user = await fetchCurrentUser();
  const farmerId = user && user.role === "farmer" ? user.farmer_id : null;

  loadingEl.classList.remove("hidden");
  errorEl.classList.add("hidden");
  emptyEl.classList.add("hidden");
  listEl.innerHTML = "";

  try {
    let items = [];
    let hasDiscovery = false;

    if (farmerId && !scope) {
      const qs = new URLSearchParams();
      if (category) qs.set("category", category);
      qs.set("include_synthetic", String(includeSynthetic));
      qs.set("include_unconfirmed", opStatus === "active" ? "false" : "true");
      const discovery = await apiRequest(`/api/schemes/discover/${farmerId}?${qs.toString()}`);
      items = discovery.schemes.filter(
        (entry) => !opStatus || entry.scheme.operational_status === opStatus
      );
      hasDiscovery = true;
    } else {
      const qs = new URLSearchParams();
      if (scope) qs.set("state", scope);
      if (category) qs.set("category", category);
      if (opStatus) qs.set("operational_status", opStatus);
      qs.set("include_synthetic", String(includeSynthetic));
      items = await apiRequest(`/api/schemes?${qs.toString()}`);
    }

    lastItems = items;
    lastHasDiscovery = hasDiscovery;
    loadingEl.classList.add("hidden");
    if (!items.length) {
      emptyEl.classList.remove("hidden");
      return;
    }
    listEl.innerHTML = items.map((item) => renderSchemeCard(item, hasDiscovery)).join("");
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  const categorySelect = document.getElementById("filter-category");
  try {
    const categories = await apiRequest("/api/schemes/categories?include_synthetic=true");
    categories.forEach((cat) => {
      const opt = document.createElement("option");
      opt.value = cat;
      opt.textContent = cat;
      categorySelect.appendChild(opt);
    });
  } catch (_err) {
    // Keep default All Categories option if category fetch fails.
  }

  ["filter-scope", "filter-category", "filter-status", "filter-synthetic"].forEach((id) => {
    document.getElementById(id).addEventListener("change", loadSchemes);
  });

  document.addEventListener("krishisetu:languagechange", () => {
    if (lastItems.length) {
      document.getElementById("schemes-list").innerHTML = lastItems
        .map((item) => renderSchemeCard(item, lastHasDiscovery))
        .join("");
    }
  });

  await loadSchemes();
});
