# API Documentation — KrishiSetu

## Authentication (`/api/auth`)
- `POST /api/auth/register` — Register a farmer account (rate-limited; sets `krishisetu_session` and `krishisetu_csrf` cookies).
- `POST /api/auth/login` — Authenticate and receive Bearer token + session cookies (rate-limited).
- `POST /api/auth/logout` — Revoke current token `jti` server-side and clear cookies.
- `GET /api/auth/me` — Return authenticated user profile (401 if unauthenticated/revoked).

## Farmers & Completeness (`/api/farmers`)
- `POST /api/farmers` — Create farmer profile (`farmer` without profile or `admin`).
- `GET /api/farmers` — List farmer summaries (`admin` only).
- `GET /api/farmers/{farmer_id}` — Retrieve profile + completeness (`farmer` own ID or `admin`).
- `PUT /api/farmers/{farmer_id}` — Update profile and mark stored assessments `is_current=False` (`farmer` own ID or `admin`).
- `DELETE /api/farmers/{farmer_id}` — Delete profile when no active applications exist (`farmer` own ID or `admin`).

## Schemes & Discovery (`/api/schemes`)
- `GET /api/schemes` — List schemes with `state`, `district`, `category`, `operational_status`, `include_expired`, `include_unconfirmed`, `include_synthetic` filters (public).
- `GET /api/schemes/categories` — List distinct scheme categories (public).
- `GET /api/schemes/{scheme_id}` — Scheme details and official metadata (public).
- `GET /api/schemes/discover/{farmer_id}` — Farmer-matched schemes with deterministic eligibility (`farmer` own ID or `admin`).

## Eligibility (`/api/eligibility`)
- `POST /api/eligibility/assess` — Run and persist versioned eligibility assessment (`farmer` own ID or `admin`).
- `GET /api/eligibility/farmers/{farmer_id}` — List stored assessments for a farmer (`farmer` own ID or `admin`).

## Document Readiness & Action Plan (`/api/farmers/{farmer_id}`)
- `GET /api/farmers/{farmer_id}/documents` — List farmer documents and categories (`farmer` own ID or `admin`).
- `PUT /api/farmers/{farmer_id}/documents` — Batch upsert document statuses (`farmer` own ID or `admin`).
- `GET /api/farmers/{farmer_id}/documents/readiness/{scheme_id}` — Calculate scheme-specific readiness (`farmer` own ID or `admin`).
- `GET /api/farmers/{farmer_id}/action-plan/{scheme_id}` — Generate 6-step application action plan (`farmer` own ID or `admin`).

## Applications (`/api/applications`)
- `POST /api/applications` — Create self-reported tracking record (`farmer` own ID or `admin`).
- `GET /api/farmers/{farmer_id}/applications` — List farmer applications (`farmer` own ID or `admin`).
- `GET /api/applications/{application_id}` — Get application details + chronological history (`farmer` own record or `admin`).
- `PUT /api/applications/{application_id}` — Update permitted metadata (`farmer` own record or `admin`).
- `PUT /api/applications/{application_id}/status` — Update status and append `ApplicationHistory` event (`farmer` own record or `admin`).

## Admin & Department Reporting (`/api/admin`)
- `GET /api/admin/users`, `POST /api/admin/users`, `PUT /api/admin/users/{user_id}/role` — User & role management (`admin` only).
- `GET /api/admin/reports/summary`, `/schemes`, `/districts`, `/eligibility`, `/documents`, `/categories`, `/applications` — Aggregate non-PII reports with optional `district`, `start_date`, and `end_date` filters (`department_officer` or `admin`).
