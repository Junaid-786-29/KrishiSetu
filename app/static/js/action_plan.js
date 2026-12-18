import {
  apiRequest,
  escapeHtml,
  fetchCurrentUser,
  statusBadgeClass,
} from "/static/js/api.js";
import { t, translateStatus } from "/static/js/i18n.js";

function stepBadgeClass(status) {
  if (status === "completed") return "badge badge-success";
  if (status === "attention_needed") return "badge badge-danger";
  return "badge badge-warning";
}

function renderActionPlan(plan) {
  document.getElementById("plan-scheme-name").textContent = plan.scheme_name;

  const eligBadge = document.getElementById("plan-eligibility-badge");
  eligBadge.textContent = translateStatus(plan.eligibility_status);
  eligBadge.className = statusBadgeClass(plan.eligibility_status);

  const warnEl = document.getElementById("plan-status-warning");
  if (plan.status_warning) {
    warnEl.textContent = plan.status_warning;
    warnEl.classList.remove("hidden");
  }

  document.getElementById("plan-submission-notice").textContent = plan.submission_notice;
  document.getElementById("plan-readiness-pct").textContent = `${plan.readiness_percentage}%`;

  document.getElementById("plan-steps").innerHTML = plan.steps
    .map(
      (step) => `
      <article class="card">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;flex-wrap:wrap;">
          <h3>${escapeHtml(t("msg_step_prefix", { num: step.step_number }))} ${escapeHtml(
        step.title
      )}</h3>
          <span class="${stepBadgeClass(step.completion_status)}">${escapeHtml(
        translateStatus(step.completion_status)
      )}</span>
        </div>
        <p>${escapeHtml(step.description)}</p>
        ${
          step.official_reference_url
            ? `<p><a class="btn btn-secondary" href="${escapeHtml(
                step.official_reference_url
              )}" target="_blank" rel="noopener noreferrer">${escapeHtml(
                t("msg_open_official_ref")
              )}</a></p>`
            : ""
        }
      </article>
    `
    )
    .join("");
}

document.addEventListener("DOMContentLoaded", async () => {
  const root = document.getElementById("action-plan-root");
  const schemeId = Number(root.getAttribute("data-scheme-id"));
  const loadingEl = document.getElementById("plan-loading");
  const errorEl = document.getElementById("plan-error");
  const emptyEl = document.getElementById("plan-empty");
  const contentEl = document.getElementById("plan-content");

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
    const plan = await apiRequest(`/api/farmers/${farmerId}/action-plan/${schemeId}`);
    renderActionPlan(plan);
    document.addEventListener("krishisetu:languagechange", () => renderActionPlan(plan));

    loadingEl.classList.add("hidden");
    contentEl.classList.remove("hidden");

    const trackBtn = document.getElementById("plan-track-btn");
    const trackStatus = document.getElementById("plan-track-status");
    trackBtn.addEventListener("click", async () => {
      trackBtn.disabled = true;
      trackStatus.classList.add("hidden");
      try {
        await apiRequest("/api/applications", {
          method: "POST",
          body: JSON.stringify({
            farmer_id: farmerId,
            scheme_id: schemeId,
            status: "preparing",
            farmer_notes: "Tracking started from Application Action Plan.",
          }),
        });
        window.location.href = "/applications";
      } catch (err) {
        if (err.status === 409) {
          window.location.href = "/applications";
          return;
        }
        trackStatus.textContent = err.message;
        trackStatus.className = "alert alert-danger";
        trackStatus.classList.remove("hidden");
      } finally {
        trackBtn.disabled = false;
      }
    });
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
});
