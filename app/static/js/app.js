import {
  apiRequest,
  escapeHtml,
  fetchCurrentUser,
  getLanguage,
  setLanguage,
} from "/static/js/api.js";
import { applyTranslations, translateStatus } from "/static/js/i18n.js";

function syncLanguageButtons(lang) {
  document.querySelectorAll("[data-lang-btn]").forEach((btn) => {
    const isCurrent = btn.getAttribute("data-lang-btn") === lang;
    btn.classList.toggle("active", isCurrent);
    btn.setAttribute("aria-pressed", String(isCurrent));
  });
}

let cachedAuthUser = null;

function renderAuthHeader(user) {
  const container = document.getElementById("auth-header-controls");
  if (!container) return;

  if (!user) {
    container.innerHTML = `
      <a href="/login" class="lang-btn" style="text-decoration:none;" data-i18n="login_btn">Sign In</a>
      <a href="/register" class="lang-btn" style="text-decoration:none;" data-i18n="register_btn">Create Account</a>
    `;
    applyTranslations(getLanguage());
    return;
  }

  container.innerHTML = `
    <span style="font-size:0.85rem;font-weight:600;">${escapeHtml(user.full_name)} (${escapeHtml(
      translateStatus(user.role)
    )})</span>
    <button id="logout-btn" type="button" class="lang-btn" data-i18n="logout_btn">Sign Out</button>
  `;
  if (user.role === "department_officer" || user.role === "admin") {
    const deptLink = document.createElement("a");
    deptLink.href = "/department/dashboard";
    deptLink.className = "lang-btn";
    deptLink.style.textDecoration = "none";
    deptLink.setAttribute("data-i18n", "dept_dashboard_nav");
    deptLink.textContent = "Dept Dashboard";
    container.prepend(deptLink);
  }
  if (user.role === "admin") {
    const adminLink = document.createElement("a");
    adminLink.href = "/admin/agent-dashboard";
    adminLink.className = "lang-btn";
    adminLink.style.textDecoration = "none";
    adminLink.setAttribute("data-i18n", "admin_agent_nav");
    adminLink.textContent = "Agent Console";
    container.prepend(adminLink);
  }
  applyTranslations(getLanguage());

  if (user.role !== "farmer") {
    document
      .querySelectorAll('a[href="/onboarding"], a[href="/dashboard"], a[href="/applications"], a[href="/assistant"]')
      .forEach((el) => {
        el.classList.add("hidden");
      });
  }

  document.getElementById("logout-btn").addEventListener("click", async () => {
    await apiRequest("/api/auth/logout", { method: "POST" });
    window.location.href = "/login";
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  const currentLang = getLanguage();
  applyTranslations(currentLang);
  syncLanguageButtons(currentLang);

  document.querySelectorAll("[data-lang-btn]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextLang = btn.getAttribute("data-lang-btn");
      setLanguage(nextLang);
      applyTranslations(nextLang);
      syncLanguageButtons(nextLang);
      if (cachedAuthUser) {
        renderAuthHeader(cachedAuthUser);
      }
      document.dispatchEvent(
        new CustomEvent("krishisetu:languagechange", { detail: { lang: nextLang } })
      );
    });
  });

  try {
    cachedAuthUser = await fetchCurrentUser();
    renderAuthHeader(cachedAuthUser);
  } catch (_err) {
    // Keep default Sign In link if auth check fails.
  }
});
