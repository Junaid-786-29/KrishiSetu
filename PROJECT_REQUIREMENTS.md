# Project Requirements — KrishiSetu

## Functional Scope
1. **Synthetic Demo Seeding:** Idempotent seeding of fictional Karnataka farmer profiles, illustrative demo schemes, assessments, and sample applications (`scripts/seed_db.py`, `data/synthetic_demo_data.py`).
2. **Deterministic Eligibility Engine:** Rule-based evaluation (`likely_eligible`, `not_eligible`, `insufficient_information`, `manual_verification`) with rule versioning and explanations (`app/rules/scheme_rules.py`, `app/services/eligibility_engine.py`). Missing fields are never treated as failed criteria.
3. **Official Scheme Database & Discovery:** Structured database of researched schemes (`PMFME`, `KCC`, `KA-KRISHI-BHAGYA`) with source URLs, verification dates, operational status warnings, and discovery filtering (`app/services/scheme_discovery.py`).
4. **Farmer Profile & Onboarding:** Personal, location, agricultural, business, and scheme-specific fields with Pydantic validation, profile completeness scoring, and assessment staleness tracking (`is_current=False` on profile update).
5. **Document Readiness & Action Plan:** Scheme-specific document checklists (`available`, `missing`, `unknown`, `not_applicable`), Aadhaar-number-in-notes rejection, readiness percentage, and 6-step preparation action plans.
6. **My Applications Tracking:** Self-reported application tracking (`draft`, `preparing`, `submitted`, `under_review`, `approved`, `rejected`, `disbursed`) with immutable chronological `ApplicationHistory`.
7. **Authentication & RBAC:** `farmer`, `department_officer`, and `admin` roles using `scrypt` password hashing, expiring HMAC-SHA256 tokens, `HttpOnly` cookies, CSRF protection, rate limiting, and server-side token revocation.
8. **Department Oversight Dashboard:** Role-restricted (`/department/dashboard`) aggregate statistics, 6 analytics charts, district/date-range filtering, and scheme monitoring without PII exposure.
9. **Bilingual Farmer UI:** Mobile-first Jinja2 + CSS3 + Vanilla JS interface with English and Kannada (`kn`) language switching.
