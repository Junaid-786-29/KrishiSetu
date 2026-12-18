import {
  apiRequest,
  escapeHtml,
  fetchCurrentUser,
  statusBadgeClass,
} from "/static/js/api.js";
import { t, translateStatus } from "/static/js/i18n.js";

const STATUS_OPTIONS = [
  "draft",
  "preparing",
  "submitted",
  "under_review",
  "approved",
  "rejected",
  "disbursed",
];

let cachedApps = [];

function formatDate(isoStr) {
  if (!isoStr) return t("msg_not_provided");
  return new Date(isoStr).toLocaleDateString();
}

function renderHistory(history) {
  if (!history || !history.length) {
    return `<li class="muted">${escapeHtml(t("msg_no_history"))}</li>`;
  }
  return history
    .map((evt) => {
      const transition = evt.previous_status
        ? `${translateStatus(evt.previous_status)} → ${translateStatus(evt.new_status)}`
        : t("msg_created_as", { status: translateStatus(evt.new_status) });
      return `
        <li>
          <span>
            <strong>${escapeHtml(transition)}</strong>
            ${evt.note ? `— ${escapeHtml(evt.note)}` : ""}
            <span class="muted">(${escapeHtml(translateStatus(evt.status_source))})</span>
          </span>
          <span class="muted">${escapeHtml(new Date(evt.event_date).toLocaleString())}</span>
        </li>
      `;
    })
    .join("");
}

function renderApplicationCard(appItem) {
  const statusSelectOptions = STATUS_OPTIONS.map(
    (s) =>
      `<option value="${s}" ${appItem.status === s ? "selected" : ""}>${escapeHtml(
        translateStatus(s)
      )}</option>`
  ).join("");

  return `
    <article class="card" data-app-id="${appItem.id}">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;flex-wrap:wrap;">
        <div>
          <h3>${escapeHtml(appItem.scheme_name)}</h3>
          <p class="muted">
            ${escapeHtml(t("msg_tracking_label"))} ${escapeHtml(appItem.application_number)}
            ${
              appItem.reference_number
                ? ` · ${escapeHtml(t("msg_ref_label"))} ${escapeHtml(appItem.reference_number)}`
                : ""
            }
          </p>
        </div>
        <div style="display:flex;gap:0.4rem;flex-wrap:wrap;">
          <span class="${statusBadgeClass(appItem.status)}">${escapeHtml(
            translateStatus(appItem.status)
          )}</span>
          <span class="badge badge-info">${escapeHtml(translateStatus(appItem.status_source))}</span>
        </div>
      </div>

      <p>
        <strong>${escapeHtml(t("msg_app_date_label"))}</strong> ${escapeHtml(
          formatDate(appItem.application_date)
        )}
        &nbsp;·&nbsp;
        <strong>${escapeHtml(t("msg_last_updated_label"))}</strong> ${escapeHtml(
          formatDate(appItem.updated_at)
        )}
      </p>
      ${
        appItem.farmer_notes
          ? `<p><strong>${escapeHtml(t("msg_notes_label"))}</strong> ${escapeHtml(
              appItem.farmer_notes
            )}</p>`
          : ""
      }
      ${
        appItem.official_portal_url
          ? `<p><a class="btn btn-secondary" href="${escapeHtml(
              appItem.official_portal_url
            )}" target="_blank" rel="noopener noreferrer">${escapeHtml(
              t("msg_official_portal_btn")
            )}</a></p>`
          : ""
      }

      <form class="card card-muted app-status-form" data-app-id="${appItem.id}" style="margin-top:0.75rem;">
        <div class="grid-2">
          <div class="form-group" style="margin-bottom:0;">
            <label for="status-select-${appItem.id}">${escapeHtml(
              t("msg_update_status_label")
            )}</label>
            <select id="status-select-${appItem.id}" name="status" class="form-control">
              ${statusSelectOptions}
            </select>
          </div>
          <div class="form-group" style="margin-bottom:0;">
            <label for="status-note-${appItem.id}">${escapeHtml(t("msg_update_note_label"))}</label>
            <input id="status-note-${appItem.id}" name="note" class="form-control" type="text" placeholder="${escapeHtml(
              t("msg_optional_note_placeholder")
            )}">
          </div>
        </div>
        <div class="actions-row">
          <button type="submit" class="btn btn-primary">${escapeHtml(
            t("msg_update_status_btn")
          )}</button>
        </div>
      </form>

      <div style="margin-top:0.75rem;">
        <h3>${escapeHtml(t("msg_app_history_heading"))}</h3>
        <ul class="summary-list">${renderHistory(appItem.history)}</ul>
      </div>
    </article>
  `;
}

function renderApplicationsList(farmerId) {
  const emptyEl = document.getElementById("apps-empty");
  const listEl = document.getElementById("apps-list");
  if (!cachedApps.length) {
    emptyEl.classList.remove("hidden");
    listEl.innerHTML = "";
    return;
  }
  emptyEl.classList.add("hidden");
  listEl.innerHTML = cachedApps.map(renderApplicationCard).join("");

  document.querySelectorAll(".app-status-form").forEach((form) => {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const appId = form.getAttribute("data-app-id");
      const newStatus = form.status.value;
      const note = form.note.value.trim();
      try {
        await apiRequest(`/api/applications/${appId}/status`, {
          method: "PUT",
          body: JSON.stringify({ status: newStatus, note }),
        });
        await refreshApplications(farmerId);
      } catch (err) {
        const errorEl = document.getElementById("apps-error");
        errorEl.textContent = err.message;
        errorEl.classList.remove("hidden");
      }
    });
  });
}

async function refreshApplications(farmerId) {
  cachedApps = await apiRequest(`/api/farmers/${farmerId}/applications`);
  renderApplicationsList(farmerId);
}

document.addEventListener("DOMContentLoaded", async () => {
  const loadingEl = document.getElementById("apps-loading");
  const errorEl = document.getElementById("apps-error");
  const noFarmerEl = document.getElementById("apps-no-farmer");
  const contentEl = document.getElementById("apps-content");
  const createForm = document.getElementById("app-create-form");
  const createStatus = document.getElementById("app-create-status");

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
    noFarmerEl.classList.remove("hidden");
    return;
  }

  try {
    const schemes = await apiRequest("/api/schemes?include_synthetic=false");
    const schemeSelect = document.getElementById("app-scheme-id");
    schemes.forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = s.scheme_name;
      schemeSelect.appendChild(opt);
    });

    await refreshApplications(farmerId);
    document.addEventListener("krishisetu:languagechange", () =>
      renderApplicationsList(farmerId)
    );
    loadingEl.classList.add("hidden");
    contentEl.classList.remove("hidden");
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
    return;
  }

  createForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    createStatus.classList.add("hidden");
    const payload = {
      farmer_id: farmerId,
      scheme_id: Number(createForm.scheme_id.value),
      status: createForm.status.value,
      reference_number: createForm.reference_number.value.trim() || null,
      application_date: createForm.application_date.value || null,
      farmer_notes: createForm.farmer_notes.value.trim(),
    };
    if (!payload.scheme_id) {
      createStatus.textContent = t("msg_select_scheme_error");
      createStatus.className = "alert alert-danger";
      createStatus.classList.remove("hidden");
      return;
    }

    try {
      await apiRequest("/api/applications", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      createForm.reset();
      createStatus.textContent = t("msg_app_created");
      createStatus.className = "alert alert-success";
      createStatus.classList.remove("hidden");
      await refreshApplications(farmerId);
    } catch (err) {
      createStatus.textContent = err.message;
      createStatus.className = "alert alert-danger";
      createStatus.classList.remove("hidden");
    }
  });
});
