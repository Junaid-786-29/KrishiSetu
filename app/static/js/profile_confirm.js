import { apiRequest, escapeHtml, fetchCurrentUser, formatLabel } from "/static/js/api.js";
import { t } from "/static/js/i18n.js";

function renderRow(label, value) {
  return `<li><span class="muted">${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></li>`;
}

function renderConfirm(farmer) {
  const comp = farmer.completeness;
  document.getElementById("confirm-pct-text").textContent = t("msg_overall_core", {
    pct: comp.completeness_percentage,
    core: comp.required_completeness_percentage,
  });
  document.getElementById("confirm-pct-bar").style.width = `${comp.completeness_percentage}%`;

  const missingList = document.getElementById("confirm-missing-list");
  const missingItems = [
    ...comp.missing_required_fields.map((f) => `${t("msg_required_prefix")} ${formatLabel(f)}`),
    ...comp.missing_optional_fields.map((f) => `${t("msg_optional_prefix")} ${formatLabel(f)}`),
  ];
  missingList.innerHTML = missingItems.length
    ? missingItems.map((m) => `<li>${escapeHtml(m)}</li>`).join("")
    : `<li>${escapeHtml(t("msg_all_fields_filled"))}</li>`;

  const fruitsText =
    farmer.fruits_id_registered === null
      ? t("msg_not_provided")
      : farmer.fruits_id_registered
      ? t("msg_yes")
      : t("msg_no");

  document.getElementById("confirm-summary-list").innerHTML = [
    renderRow(t("row_full_name"), farmer.full_name),
    renderRow(t("row_farmer_code"), farmer.farmer_code),
    renderRow(t("row_age"), farmer.age_years ?? t("msg_not_provided")),
    renderRow(
      t("row_location"),
      [farmer.village, farmer.taluk, farmer.district, farmer.state].filter(Boolean).join(", ")
    ),
    renderRow(t("row_pin_code"), farmer.pin_code || t("msg_not_provided")),
    renderRow(
      t("row_landholding"),
      farmer.landholding_acres !== null
        ? t("row_acres_unit", { acres: farmer.landholding_acres })
        : t("msg_not_provided")
    ),
    renderRow(
      t("row_tenure"),
      farmer.cultivation_role ? formatLabel(farmer.cultivation_role) : t("msg_not_provided")
    ),
    renderRow(t("row_primary_crop"), farmer.primary_crop || t("msg_not_provided")),
    renderRow(t("row_secondary_crops"), (farmer.secondary_crops || []).join(", ") || t("msg_none")),
    renderRow(t("row_irrigation"), farmer.irrigation_type || t("msg_not_provided")),
    renderRow(t("row_fruits_registered"), fruitsText),
  ].join("");
}

document.addEventListener("DOMContentLoaded", async () => {
  const loadingEl = document.getElementById("confirm-loading");
  const errorEl = document.getElementById("confirm-error");
  const emptyEl = document.getElementById("confirm-empty");
  const contentEl = document.getElementById("confirm-content");

  const user = await fetchCurrentUser();
  if (!user) {
    window.location.href = "/login";
    return;
  }
  if (user.role !== "farmer") {
    loadingEl.classList.add("hidden");
    errorEl.textContent = t("msg_access_denied_farmer");
    errorEl.classList.remove("hidden");
    return;
  }

  const farmerId = user.farmer_id;
  if (!farmerId) {
    loadingEl.classList.add("hidden");
    emptyEl.classList.remove("hidden");
    return;
  }

  try {
    const farmer = await apiRequest(`/api/farmers/${farmerId}`);
    renderConfirm(farmer);
    document.addEventListener("krishisetu:languagechange", () => renderConfirm(farmer));
    loadingEl.classList.add("hidden");
    contentEl.classList.remove("hidden");
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
});
