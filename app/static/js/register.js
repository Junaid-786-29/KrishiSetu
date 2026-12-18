import { apiRequest } from "/static/js/api.js";

document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("register-form");
  const errorEl = document.getElementById("register-error");
  const submitBtn = document.getElementById("register-submit");

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorEl.classList.add("hidden");
    submitBtn.disabled = true;

    try {
      await apiRequest("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({
          full_name: form.full_name.value.trim(),
          state: form.state.value.trim() || "Karnataka",
          district: form.district.value.trim(),
          username: form.username.value.trim(),
          password: form.password.value,
        }),
      });
      window.location.href = "/onboarding?edit=1";
    } catch (err) {
      errorEl.textContent = err.message;
      errorEl.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
    }
  });
});
