# System Architecture — KrishiSetu

## Layered Architecture
- **Models (`app/models/`):** SQLAlchemy 2.x ORM models (`Farmer`, `Scheme`, `EligibilityAssessment`, `Application`, `ApplicationHistory`, `FarmerDocument`, `User`, `RevokedToken`).
- **Rules (`app/rules/`):** Declarative, versioned `SchemeRuleSet` and `CriterionRule` definitions (`OFFICIAL_SCHEME_RULES` and `ILLUSTRATIVE_SCHEME_RULES`) with `validate_rule_set()`.
- **Services (`app/services/`):**
  - `eligibility_engine.py`: Pure deterministic evaluation logic.
  - `eligibility_persistence.py`: Assessment persistence and versioning.
  - `scheme_discovery.py`: State/district/category/status filtering and farmer discovery.
  - `farmer_service.py` & `profile_completeness.py`: Farmer CRUD and completeness calculation.
  - `document_readiness.py` & `action_plan.py`: Scheme-specific document readiness and 6-step preparation plan.
  - `application_service.py`: Self-reported application tracking and history events.
  - `security.py`, `auth_service.py`, `department_reporting.py`: `scrypt` hashing, HMAC tokens, rate limiting, CSRF, RBAC, and SQL aggregate reporting.
- **Dependencies (`app/dependencies/auth.py`):** `get_optional_current_user`, `get_current_user`, `require_roles`, `assert_farmer_access`.
- **Routers (`app/routers/`):** `auth.py`, `admin.py`, `farmers.py`, `schemes.py`, `eligibility.py`, `documents.py`, `applications.py`, `pages.py`.
- **Frontend (`app/templates/`, `app/static/`):** Server-rendered Jinja2 templates, modular ES6 Vanilla JS (`api.js`, `i18n.js`, `app.js`, and per-screen controllers), and responsive CSS3 (`style.css`).
