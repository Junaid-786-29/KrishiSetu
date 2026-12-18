const LANG_KEY = "krishisetu_lang";

export function getLanguage() {
  const lang = window.localStorage.getItem(LANG_KEY);
  return lang === "kn" ? "kn" : "en";
}

export function setLanguage(lang) {
  window.localStorage.setItem(LANG_KEY, lang === "kn" ? "kn" : "en");
}

export function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function getCookie(name) {
  const prefix = `${name}=`;
  for (const part of document.cookie.split(";")) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return null;
}

export async function apiRequest(url, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    const csrfToken = getCookie("krishisetu_csrf");
    if (csrfToken) {
      headers["X-CSRF-Token"] = csrfToken;
    }
  }
  const config = {
    credentials: "same-origin",
    ...options,
    headers,
  };
  const response = await fetch(url, config);
  let payload = null;
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    payload = await response.json();
  }
  if (!response.ok) {
    const detail = payload?.detail;
    let message = `Request failed (${response.status})`;
    if (typeof detail === "string") {
      message = detail;
    } else if (detail && typeof detail === "object" && typeof detail.message === "string") {
      message = detail.message;
    } else if (Array.isArray(detail)) {
      message = detail
        .map((err) => `${(err.loc || []).slice(-1)[0] || "field"}: ${err.msg}`)
        .join("; ");
    }
    const error = new Error(message);
    error.status = response.status;
    error.payload = payload;
    throw error;
  }
  return payload;
}

export async function fetchCurrentUser() {
  try {
    return await apiRequest("/api/auth/me");
  } catch (err) {
    if (err.status === 401) {
      return null;
    }
    throw err;
  }
}

export function statusBadgeClass(status) {
  if (
    status === "active" ||
    status === "likely_eligible" ||
    status === "potential_match" ||
    status === "approved" ||
    status === "disbursed"
  ) {
    return "badge badge-success";
  }
  if (
    status === "unconfirmed" ||
    status === "manual_verification" ||
    status === "manual_verification_required" ||
    status === "insufficient_information" ||
    status === "needs_more_info" ||
    status === "preparing" ||
    status === "submitted" ||
    status === "under_review"
  ) {
    return "badge badge-warning";
  }
  if (status === "expired" || status === "not_eligible" || status === "rejected") {
    return "badge badge-danger";
  }
  return "badge badge-info";
}

export function formatLabel(value) {
  if (!value) return "Not provided";
  return String(value).replace(/_/g, " ");
}
