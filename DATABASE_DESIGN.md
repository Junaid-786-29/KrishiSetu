# Database Design — KrishiSetu

Database engine: SQLite (`data/krishisetu.db` by default, configurable via `DATABASE_URL`) with `PRAGMA foreign_keys=ON`.

## Tables
- **`farmers`**: Farmer profiles (`farmer_code` unique, personal/location/agricultural/business fields, `fruits_id_registered`, `land_ownership_verified`, `verification_source="self_reported"`, `is_synthetic`).
- **`schemes`**: Official and illustrative schemes (`scheme_code` unique, `name`, `department`, `category`, `benefits` JSON, `required_documents` JSON, `application_url`, `official_source_url`, `operational_status`, `state`, `applicable_districts` JSON, `last_verified_at`, `is_synthetic`).
- **`eligibility_assessments`**: Versioned eligibility evaluations (`farmer_id` FK, `scheme_id` FK, `rule_version`, `assessment_status`, `matched_criteria` JSON, `unmet_criteria` JSON, `unknown_criteria` JSON, `explanation`, `is_current`, `assessed_at`; unique on `(farmer_id, scheme_id, rule_version)`).
- **`farmer_documents`**: Self-reported document statuses (`farmer_id` FK, `document_type`, `document_status`, `scheme_id` nullable FK, `notes`, `updated_at`; unique on `(farmer_id, document_type, scheme_id)`).
- **`applications`**: Self-reported application tracking (`application_number` unique, `reference_number`, `farmer_id` FK, `scheme_id` FK, `status`, `farmer_notes`, `official_portal_url`, `status_source="self_reported"`, `application_date`, `submitted_at`, `created_at`, `updated_at`).
- **`application_history`**: Chronological immutable status transition log (`application_id` FK, `previous_status`, `new_status`, `event_date`, `note`, `status_source="self_reported"`).
- **`users`**: Authentication accounts (`username` unique, `full_name`, `password_hash` scrypt, `role`, `farmer_id` nullable unique FK, `is_active`).
- **`revoked_tokens`**: Server-side logout revocation list (`jti` unique, `expires_at`, `revoked_at`).
