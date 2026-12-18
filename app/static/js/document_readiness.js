import { apiRequest, escapeHtml, fetchCurrentUser } from "/static/js/api.js";
import { t, translateStatus } from "/static/js/i18n.js";

function renderBucket(items, emptyText) {
  if (!items || !items.length) {
    return `<li class="muted">${escapeHtml(emptyText)}</li>`;
  }
  return items.map((d) => `<li>${escapeHtml(d.label)}</li>`).join("");
}

function renderStatusInputs(requiredDocs, currentSelections = null) {
  if (!requiredDocs.length) {
    return `<p class="muted">${escapeHtml(t("msg_no_doc_reqs"))}</p>`;
  }
  return requiredDocs
    .map((doc, idx) => {
      const selectedVal =
        (currentSelections && currentSelections[doc.document_type]) || doc.status;
      return `
      <div class="card card-muted" style="margin-bottom:0.75rem;">
        <div class="form-group" style="margin-bottom:0;">
          <label for="doc-status-${idx}">${escapeHtml(doc.label)}</label>
          <select
            id="doc-status-${idx}"
            class="form-control doc-status-select"
            data-doc-type="${escapeHtml(doc.document_type)}"
          >
            <option value="available" ${selectedVal === "available" ? "selected" : ""}>${escapeHtml(
        translateStatus("available")
      )}</option>
            <option value="missing" ${selectedVal === "missing" ? "selected" : ""}>${escapeHtml(
        translateStatus("missing")
      )}</option>
            <option value="unknown" ${selectedVal === "unknown" ? "selected" : ""}>${escapeHtml(
        translateStatus("unknown")
      )}</option>
            <option value="not_applicable" ${
              selectedVal === "not_applicable" ? "selected" : ""
            }>${escapeHtml(translateStatus("not_applicable"))}</option>
          </select>
        </div>
      </div>
    `;
    })
    .join("");
}

function getCurrentSelections() {
  const map = {};
  document.querySelectorAll(".doc-status-select").forEach((sel) => {
    map[sel.getAttribute("data-doc-type")] = sel.value;
  });
  return map;
}

function populateReadiness(data, preserveSelections = false) {
  const currentSelections = preserveSelections ? getCurrentSelections() : null;
  document.getElementById("readiness-scheme-name").textContent = data.scheme_name;
  document.getElementById("readiness-pct-text").textContent = t("msg_ready_pct", {
    pct: data.readiness_percentage,
  });
  document.getElementById("readiness-pct-bar").style.width = `${data.readiness_percentage}%`;
  document.getElementById("readiness-explanation").textContent = data.explanation;

  const warningEl = document.getElementById("readiness-unverified-warning");
  if (data.unverified_warning) {
    warningEl.textContent = data.unverified_warning;
    warningEl.classList.remove("hidden");
  } else {
    warningEl.classList.add("hidden");
  }

  document.getElementById("readiness-available").innerHTML = renderBucket(
    data.available_documents,
    t("msg_no_docs_available")
  );
  document.getElementById("readiness-missing").innerHTML = renderBucket(
    data.missing_documents,
    t("msg_no_missing_docs")
  );
  document.getElementById("readiness-unknown").innerHTML = renderBucket(
    data.unknown_documents,
    t("msg_no_unknown_docs")
  );
  document.getElementById("readiness-inputs").innerHTML = renderStatusInputs(
    data.required_documents,
    currentSelections
  );
}

document.addEventListener("DOMContentLoaded", async () => {
  const root = document.getElementById("readiness-root");
  const schemeId = Number(root.getAttribute("data-scheme-id"));
  const loadingEl = document.getElementById("readiness-loading");
  const errorEl = document.getElementById("readiness-error");
  const emptyEl = document.getElementById("readiness-empty");
  const contentEl = document.getElementById("readiness-content");
  const saveStatusEl = document.getElementById("readiness-save-status");
  const form = document.getElementById("readiness-form");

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

  let latestData = null;
  try {
    latestData = await apiRequest(`/api/farmers/${farmerId}/documents/readiness/${schemeId}`);
    populateReadiness(latestData);
    document.addEventListener("krishisetu:languagechange", () => {
      if (latestData) {
        populateReadiness(latestData, true);
      }
    });
    loadingEl.classList.add("hidden");
    contentEl.classList.remove("hidden");
  } catch (err) {
    loadingEl.classList.add("hidden");
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
    return;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    saveStatusEl.classList.add("hidden");

    const selects = Array.from(document.querySelectorAll(".doc-status-select"));
    if (!selects.length) return;

    const documents = selects.map((sel) => ({
      document_type: sel.getAttribute("data-doc-type"),
      document_status: sel.value,
      scheme_id: schemeId,
    }));

    try {
      await apiRequest(`/api/farmers/${farmerId}/documents`, {
        method: "PUT",
        body: JSON.stringify({ documents }),
      });
      latestData = await apiRequest(`/api/farmers/${farmerId}/documents/readiness/${schemeId}`);
      populateReadiness(latestData);
      saveStatusEl.textContent = t("msg_docs_updated");
      saveStatusEl.className = "alert alert-success";
      saveStatusEl.classList.remove("hidden");
    } catch (err) {
      saveStatusEl.textContent = err.message;
      saveStatusEl.className = "alert alert-danger";
      saveStatusEl.classList.remove("hidden");
    }
  });
});
