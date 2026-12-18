import { apiRequest, fetchCurrentUser } from "/static/js/api.js";
import { t } from "/static/js/i18n.js";

function toggleBusinessFields(selectEl, containerEl) {
  const show = selectEl.value === "true";
  containerEl.classList.toggle("hidden", !show);
}

function parseOptionalInt(value) {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isNaN(parsed) ? trimmed : parsed;
}

function parseOptionalFloat(value) {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isNaN(parsed) ? trimmed : parsed;
}

function parseOptionalBool(value) {
  if (value === "true") return true;
  if (value === "false") return false;
  return null;
}

function collectPayload(form) {
  const secondaryRaw = form.secondary_crops.value.trim();
  const secondaryCrops = secondaryRaw
    ? secondaryRaw
        .split(",")
        .map((c) => c.trim())
        .filter(Boolean)
    : [];

  const foodProcessing = parseOptionalBool(form.food_processing_activity.value);
  const payload = {
    full_name: form.full_name.value.trim(),
    age_years: parseOptionalInt(form.age_years.value),
    gender: form.gender.value || null,
    social_category: form.social_category.value || null,
    state: form.state.value.trim() || "Karnataka",
    district: form.district.value.trim(),
    taluk: form.taluk.value.trim() || null,
    village: form.village.value.trim() || null,
    pin_code: form.pin_code.value.trim() || null,
    landholding_acres: parseOptionalFloat(form.landholding_acres.value),
    cultivation_role: form.cultivation_role.value || null,
    primary_crop: form.primary_crop.value.trim() || null,
    secondary_crops: secondaryCrops,
    irrigation_type: form.irrigation_type.value || null,
    farming_activity: form.farming_activity.value || null,
    annual_income_range: form.annual_income_range.value || null,
    food_processing_activity: foodProcessing,
    business_intent: foodProcessing ? form.business_intent.value.trim() || null : null,
    plant_machinery_investment_inr: foodProcessing
      ? parseOptionalInt(form.plant_machinery_investment_inr.value)
      : null,
    annual_turnover_inr: foodProcessing ? parseOptionalInt(form.annual_turnover_inr.value) : null,
    odop_aligned: foodProcessing ? parseOptionalBool(form.odop_aligned.value) : null,
    fruits_id_registered: parseOptionalBool(form.fruits_id_registered.value),
    land_ownership_verified: parseOptionalBool(form.land_ownership_verified.value),
  };

  Object.keys(payload).forEach((key) => {
    if (payload[key] === null) delete payload[key];
  });
  return payload;
}

function prefillForm(form, farmer, businessSection) {
  form.full_name.value = farmer.full_name || "";
  form.age_years.value = farmer.age_years ?? "";
  form.gender.value = farmer.gender || "";
  form.social_category.value = farmer.social_category || "";
  form.state.value = farmer.state || "Karnataka";
  form.district.value = farmer.district || "";
  form.taluk.value = farmer.taluk || "";
  form.village.value = farmer.village || "";
  form.pin_code.value = farmer.pin_code || "";
  form.landholding_acres.value = farmer.landholding_acres ?? "";
  form.cultivation_role.value = farmer.cultivation_role || "";
  form.primary_crop.value = farmer.primary_crop || "";
  form.secondary_crops.value = (farmer.secondary_crops || []).join(", ");
  form.irrigation_type.value = farmer.irrigation_type || "";
  form.farming_activity.value = farmer.farming_activity || "";
  form.annual_income_range.value = farmer.annual_income_range || "";
  form.food_processing_activity.value =
    farmer.food_processing_activity === null || farmer.food_processing_activity === undefined
      ? ""
      : String(farmer.food_processing_activity);
  form.business_intent.value = farmer.business_intent || "";
  form.plant_machinery_investment_inr.value = farmer.plant_machinery_investment_inr ?? "";
  form.annual_turnover_inr.value = farmer.annual_turnover_inr ?? "";
  form.odop_aligned.value =
    farmer.odop_aligned === null || farmer.odop_aligned === undefined
      ? ""
      : String(farmer.odop_aligned);
  form.fruits_id_registered.value =
    farmer.fruits_id_registered === null || farmer.fruits_id_registered === undefined
      ? ""
      : String(farmer.fruits_id_registered);
  form.land_ownership_verified.value =
    farmer.land_ownership_verified === null || farmer.land_ownership_verified === undefined
      ? ""
      : String(farmer.land_ownership_verified);
  toggleBusinessFields(form.food_processing_activity, businessSection);
}

document.addEventListener("DOMContentLoaded", async () => {
  const form = document.getElementById("farmer-onboarding-form");
  const businessSelect = document.getElementById("food_processing_activity");
  const businessSection = document.getElementById("business-conditional-fields");
  const statusBanner = document.getElementById("onboarding-status");
  const submitBtn = document.getElementById("onboarding-submit");

  toggleBusinessFields(businessSelect, businessSection);
  businessSelect.addEventListener("change", () => toggleBusinessFields(businessSelect, businessSection));

  const user = await fetchCurrentUser();
  if (!user) {
    window.location.href = "/login";
    return;
  }
  if (user.role !== "farmer") {
    statusBanner.textContent = t("msg_access_denied_farmer_profile");
    statusBanner.className = "alert alert-danger";
    statusBanner.classList.remove("hidden");
    form.classList.add("hidden");
    return;
  }

  const farmerId = user.farmer_id;
  const isEditMode = farmerId !== null;

  if (isEditMode) {
    try {
      const existing = await apiRequest(`/api/farmers/${farmerId}`);
      prefillForm(form, existing, businessSection);
      submitBtn.setAttribute("data-i18n", "btn_save_profile_changes");
      submitBtn.textContent = t("btn_save_profile_changes");
    } catch (err) {
      statusBanner.textContent = err.message;
      statusBanner.className = "alert alert-danger";
      statusBanner.classList.remove("hidden");
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    statusBanner.classList.add("hidden");
    submitBtn.disabled = true;

    try {
      const payload = collectPayload(form);
      if (isEditMode) {
        await apiRequest(`/api/farmers/${farmerId}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
      } else {
        await apiRequest("/api/farmers", {
          method: "POST",
          body: JSON.stringify(payload),
        });
      }
      window.location.href = "/profile/confirm";
    } catch (err) {
      statusBanner.textContent = err.message;
      statusBanner.className = "alert alert-danger";
      statusBanner.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
    }
  });
});
