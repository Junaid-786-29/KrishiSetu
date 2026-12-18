import {
  apiRequest,
  escapeHtml,
  fetchCurrentUser,
  statusBadgeClass,
} from "/static/js/api.js";
import { t, translateStatus } from "/static/js/i18n.js";

let latestPayload = null;

function renderBarChart(containerId, items, emptyMessage) {
  const el = document.getElementById(containerId);
  if (!items || !items.length) {
    el.innerHTML = `<p class="muted">${escapeHtml(emptyMessage)}</p>`;
    return;
  }
  const maxVal = Math.max(...items.map((item) => item.value), 1);
  el.innerHTML = items
    .map((item) => {
      const pct = Math.round((item.value / maxVal) * 100);
      return `
        <div class="chart-row">
          <div class="chart-label-row">
            <span>${escapeHtml(item.label)}</span>
            <strong>${escapeHtml(item.value)}</strong>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${pct}%;"></div>
          </div>
        </div>
      `;
    })
    .join("");
}

function mapObjectToItems(obj) {
  return Object.entries(obj || {}).map(([key, val]) => ({
    label: translateStatus(key),
    value: val,
  }));
}

function buildQueryParams() {
  const qs = new URLSearchParams();
  const district = document.getElementById("dept-filter-district").value;
  const startDate = document.getElementById("dept-filter-start").value;
  const endDate = document.getElementById("dept-filter-end").value;
  if (district) qs.set("district", district);
  if (startDate) qs.set("start_date", startDate);
  if (endDate) qs.set("end_date", endDate);
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

function renderDashboardData(payload) {
  const { summary, schemes, districts, eligibility, documents, categories, appStats } = payload;

  document.getElementById("stat-total-farmers").textContent = summary.total_farmers;
  document.getElementById("stat-farmers-breakdown").textContent = t(
    "msg_stat_farmers_breakdown",
    { reg: summary.registered_farmers, syn: summary.synthetic_farmers }
  );

  document.getElementById("stat-total-schemes").textContent = summary.total_schemes;
  document.getElementById("stat-schemes-breakdown").textContent = t(
    "msg_stat_schemes_breakdown",
    { off: summary.official_schemes, syn: summary.synthetic_schemes }
  );

  document.getElementById("stat-total-assessments").textContent =
    summary.total_eligibility_assessments;
  document.getElementById("stat-assessments-breakdown").textContent = t(
    "msg_stat_assessments_breakdown",
    { elig: summary.likely_eligible_farmers, man: summary.manual_verification_farmers }
  );

  document.getElementById("stat-total-applications").textContent = summary.total_applications;
  document.getElementById("stat-applications-breakdown").textContent = t("msg_stat_apps_breakdown");

  renderBarChart(
    "chart-apps-by-scheme",
    schemes.map((s) => ({
      label: s.is_synthetic ? `${s.scheme_name} (${t("msg_demo_data")})` : s.scheme_name,
      value: s.applications_count,
    })),
    t("msg_empty_apps_scheme")
  );
  renderBarChart(
    "chart-apps-by-status",
    mapObjectToItems(appStats.counts_by_status),
    t("msg_empty_apps_status")
  );
  renderBarChart("chart-eligibility", mapObjectToItems(eligibility), t("msg_empty_elig"));
  renderBarChart(
    "chart-districts",
    districts.map((d) => ({
      label: d.district,
      value: d.farmer_count,
    })),
    t("msg_empty_districts")
  );
  renderBarChart("chart-documents", mapObjectToItems(documents), t("msg_empty_docs"));
  renderBarChart(
    "chart-categories",
    categories.map((c) => ({
      label: c.category,
      value: c.scheme_count,
    })),
    t("msg_empty_categories")
  );

  const tbody = document.getElementById("dept-scheme-table");
  tbody.innerHTML = schemes
    .map(
      (s) => `
      <tr>
        <td><strong>${escapeHtml(s.scheme_name)}</strong></td>
        <td>${escapeHtml(s.category)}</td>
        <td><span class="badge ${s.is_synthetic ? "badge-warning" : "badge-info"}">${escapeHtml(
          s.is_synthetic ? t("msg_demo_data") : t("msg_official_scheme_record")
        )}</span></td>
        <td><span class="${statusBadgeClass(s.operational_status)}">${escapeHtml(
          translateStatus(s.operational_status)
        )}</span></td>
        <td>${escapeHtml(translateStatus(s.verification_status))}</td>
        <td>${escapeHtml(
          s.last_verified_at ? new Date(s.last_verified_at).toLocaleDateString() : t("msg_na")
        )}</td>
        <td>${escapeHtml(s.eligibility_assessments_count)}</td>
        <td>${escapeHtml(s.applications_count)}</td>
      </tr>
    `
    )
    .join("");
}

async function loadDashboardData() {
  const loadingEl = document.getElementById("dept-loading");
  const errorEl = document.getElementById("dept-error");
  const emptyEl = document.getElementById("dept-empty-state");
  const contentEl = document.getElementById("dept-content");

  loadingEl.classList.remove("hidden");
  errorEl.classList.add("hidden");
  emptyEl.classList.add("hidden");

  const query = buildQueryParams();
  const district = document.getElementById("dept-filter-district").value;
  const districtQuery = district ? `?district=${encodeURIComponent(district)}` : "";

  try {
    const [summary, schemes, districts, eligibility, documents, categories, appStats] =
      await Promise.all([
        apiRequest(`/api/admin/reports/summary${query}`),
        apiRequest(`/api/admin/reports/schemes${query}`),
        apiRequest(`/api/admin/reports/districts${districtQuery}`),
        apiRequest(`/api/admin/reports/eligibility${query}`),
        apiRequest(`/api/admin/reports/documents${query}`),
        apiRequest("/api/admin/reports/categories"),
        apiRequest(`/api/admin/reports/applications${query}`),
      ]);

    const hasActivity =
      summary.total_farmers > 0 ||
      summary.total_eligibility_assessments > 0 ||
      summary.total_applications > 0;
    emptyEl.classList.toggle("hidden", hasActivity);

    latestPayload = { summary, schemes, districts, eligibility, documents, categories, appStats };
    renderDashboardData(latestPayload);

    loadingEl.classList.add("hidden");
    contentEl.classList.remove("hidden");
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  const loadingEl = document.getElementById("dept-loading");
  const errorEl = document.getElementById("dept-error");
  const filtersCard = document.getElementById("dept-filters-card");

  const user = await fetchCurrentUser();
  if (!user) {
    window.location.href = "/login";
    return;
  }
  if (user.role !== "department_officer" && user.role !== "admin") {
    loadingEl.classList.add("hidden");
    errorEl.textContent = t("msg_access_denied_dept");
    errorEl.classList.remove("hidden");
    return;
  }

  filtersCard.classList.remove("hidden");

  try {
    const districts = await apiRequest("/api/admin/reports/districts");
    const districtSelect = document.getElementById("dept-filter-district");
    districts.forEach((d) => {
      const opt = document.createElement("option");
      opt.value = d.district;
      opt.textContent = d.district;
      districtSelect.appendChild(opt);
    });
  } catch (_err) {
    // Keep default All Districts option.
  }

  const filterForm = document.getElementById("dept-filter-form");
  filterForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await loadDashboardData();
  });

  document.getElementById("dept-filter-reset").addEventListener("click", async () => {
    filterForm.reset();
    await loadDashboardData();
  });

  document.addEventListener("krishisetu:languagechange", () => {
    if (latestPayload) {
      renderDashboardData(latestPayload);
    }
  });

  await loadDashboardData();
});
