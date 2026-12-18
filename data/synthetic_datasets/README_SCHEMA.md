# KrishiSetu Synthetic FRUITS and KDCA Dataset

Generated reproducibly with Python `random.Random` seed `20261217`.
All records, names, identifiers, locations below taluk/district level, and contact handles are synthetic.
These files are for development, integration testing, and demonstration only. They are NOT official FRUITS/KDCA data.

## Files
- `fruits_farmers.csv` / `.xlsx`: 5,000 farmer-level records.
- `kdca_crop_records.csv` / `.xlsx`: 10,000 crop-survey-level records.
- Join key: `fruits_id` in both datasets.
- KDCA records are one-to-many: each farmer has 1, 2, or 3 crop records (1,000 / 3,000 / 1,000 farmers respectively).

## FRUITS schema
| Column | Type | Meaning |
|---|---|---|
| fruits_id | string | Synthetic farmer key (`FRUITS-SYN-*`); join key |
| farmer_name | string | Synthetic display name |
| age_years | integer | Synthetic age, bounded 18–85 |
| gender | category | Female, Male, Other, Not disclosed |
| social_category | category | General, OBC, SC, ST |
| mobile_contact | string | Non-routable `SYNTH-MOB-*` handle or blank; never a phone number |
| mobile_contactable | boolean | Always false; prevents accidental messaging |
| state | string | Karnataka |
| district | category | Karnataka district |
| taluk | string | Synthetic taluk label, not an official taluk name |
| village | string | Synthetic village label, not an official village name |
| pin_code | string | Synthetic 6-digit value; not verified geography |
| landholding_acres | decimal/null | Synthetic landholding in acres |
| cultivation_role | category | Owner, Tenant, Owner-cultivator, Sharecropper |
| land_ownership_status | category | Owned, Leased, Partially owned, Unknown |
| bank_account_available | boolean | Synthetic availability indicator; no bank details |
| fruits_registration_status | category | Active, Pending update, Inactive |
| profile_last_updated | ISO date | Synthetic update date |
| record_source | string | `SYNTHETIC_FRUITS_DEMO` |
| is_synthetic | boolean | Always true |

## KDCA schema
| Column | Type | Meaning |
|---|---|---|
| kdca_record_id | string | Synthetic crop record key |
| fruits_id | string | FK-like join key to FRUITS dataset |
| survey_number | string | Synthetic parcel label; not a real survey number |
| hissa_number | string | Synthetic sub-parcel label |
| crop_year | category | 2024-25, 2025-26, 2026-27 |
| season | category | Kharif, Rabi, Summer |
| crop_name | category | Synthetic crop selection from the included crop list |
| cultivated_area_acres | decimal/null | Synthetic area in acres |
| irrigation_type | category | Rainfed, Borewell, Canal, Tank, Drip/Sprinkler, Mixed, Unknown |
| sowing_month | integer | Month number 1–12 |
| cultivation_status | category | Cultivated, Planned, Fallow, Harvested |
| assessment_date | ISO date | Synthetic assessment date |
| record_source | string | `SYNTHETIC_KDCA_DEMO` |
| is_synthetic | boolean | Always true |

## Illustrative generation distributions (not official statistics)
- District allocation: weighted across 31 Karnataka district labels.
- Gender: Female 47%, Male 51%, Other 1%, Not disclosed 1%.
- Social category: General 38%, OBC 38%, SC 17%, ST 7%.
- Cultivation role: Owner 55%, Tenant 12%, Owner-cultivator 28%, Sharecropper 5%.
- Land ownership: Owned 62%, Leased 12%, Partially owned 21%, Unknown 5%.
- FRUITS registration status: Active 86%, Pending update 10%, Inactive 4%.
- Mobile contact handle: 92% populated; all are non-routable synthetic labels and `mobile_contactable=false`.
- Landholding: log-normal-like synthetic distribution, capped at 40 acres; 4% missing.
- KDCA crops, seasons and irrigation: weighted illustrative distributions encoded in the generator.
- KDCA cultivated area: 2.5% missing.

## Safety and integration notes
1. Do not use these synthetic records to contact real people. Mobile handles are deliberately not valid phone numbers.
2. Do not describe these files as official or representative government statistics.
3. Keep synthetic data visibly labelled in the admin dashboard and demo.
4. Do not train an eligibility classifier from these labels. Eligibility must continue to use the existing deterministic, versioned scheme rules and verified scheme criteria.
5. The KDCA data is crop/parcel-level. A farmer can have multiple KDCA rows. Do not store one KDCA row ID as a unique farmer-level identifier. Use a one-to-many child-record design or a source-record mapping table when integrating.
6. District names are district labels; taluk and village values are generated placeholders and are not official administrative geography.
7. `mobile_contactable=false` is intentional to block WhatsApp/SMS dispatch from synthetic records.
