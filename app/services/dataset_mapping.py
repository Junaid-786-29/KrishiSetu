import hashlib
import json
import re
from typing import Any

from pydantic import BaseModel, Field

from app.services.dataset_parser import ParsedDataset

PIN_CODE_RE = re.compile(r"^[1-9][0-9]{5}$")

FRUITS_REQUIRED_COLUMNS: tuple[str, ...] = (
    "fruits_id",
    "farmer_name",
    "state",
    "district",
)

FRUITS_KNOWN_COLUMNS: frozenset[str] = frozenset(
    {
        "fruits_id",
        "farmer_name",
        "age_years",
        "gender",
        "social_category",
        "mobile_contact",
        "mobile_contactable",
        "state",
        "district",
        "taluk",
        "village",
        "pin_code",
        "landholding_acres",
        "cultivation_role",
        "land_ownership_status",
        "bank_account_available",
        "fruits_registration_status",
        "profile_last_updated",
        "record_source",
        "is_synthetic",
    }
)

KDCA_REQUIRED_COLUMNS: tuple[str, ...] = (
    "kdca_record_id",
    "fruits_id",
    "crop_year",
    "season",
    "crop_name",
)

KDCA_KNOWN_COLUMNS: frozenset[str] = frozenset(
    {
        "kdca_record_id",
        "fruits_id",
        "survey_number",
        "hissa_number",
        "crop_year",
        "season",
        "crop_name",
        "cultivated_area_acres",
        "irrigation_type",
        "sowing_month",
        "cultivation_status",
        "assessment_date",
        "record_source",
        "is_synthetic",
    }
)

GENDER_MAP: dict[str, str] = {
    "female": "female",
    "male": "male",
    "other": "other",
    "not disclosed": "prefer_not_to_say",
    "prefer_not_to_say": "prefer_not_to_say",
}

SOCIAL_CATEGORY_MAP: dict[str, str] = {
    "general": "General",
    "obc": "OBC",
    "sc": "SC",
    "st": "ST",
    "other": "Other",
}

CULTIVATION_ROLE_MAP: dict[str, str] = {
    "owner": "owner_cultivator",
    "owner-cultivator": "owner_cultivator",
    "owner_cultivator": "owner_cultivator",
    "tenant": "tenant_farmer",
    "tenant_farmer": "tenant_farmer",
    "sharecropper": "sharecropper",
    "allied_sector": "allied_sector",
}

LAND_OWNERSHIP_VERIFIED_MAP: dict[str, bool | None] = {
    "owned": True,
    "leased": False,
    "partially owned": None,
    "unknown": None,
}

KDCA_TO_FARMER_IRRIGATION_MAP: dict[str, str | None] = {
    "rainfed": "Rainfed",
    "borewell": "Borewell",
    "canal": "Canal",
    "tank": "Tank",
    "drip": "Drip",
    "sprinkler": "Sprinkler",
    "drip/sprinkler": "Drip",
    "mixed": None,
    "unknown": None,
}

VALID_KDCA_SEASONS = frozenset({"Kharif", "Rabi", "Summer"})


class DatasetValidationIssue(BaseModel):
    row_number: int
    source_identifier: str | None = None
    field: str | None = None
    error_code: str
    message: str


class MappedFruitsFarmer(BaseModel):
    row_number: int
    row_hash: str
    fruits_id: str
    farmer_fields: dict[str, Any]
    metadata: dict[str, Any] = Field(default_factory=dict)
    unresolved_fields: dict[str, Any] = Field(default_factory=dict)


class MappedKdcaCropRecord(BaseModel):
    row_number: int
    row_hash: str
    kdca_record_id: str
    fruits_id: str
    crop_record_fields: dict[str, Any]
    farmer_irrigation_hint: str | None = None
    unresolved_fields: dict[str, Any] = Field(default_factory=dict)


class DatasetValidationResult(BaseModel):
    dataset_type: str
    filename: str
    file_format: str
    total_rows: int
    valid_count: int
    invalid_count: int
    missing_required_columns: list[str] = Field(default_factory=list)
    unknown_columns: list[str] = Field(default_factory=list)
    issues: list[DatasetValidationIssue] = Field(default_factory=list)
    mapped_fruits_records: list[MappedFruitsFarmer] = Field(default_factory=list)
    mapped_kdca_records: list[MappedKdcaCropRecord] = Field(default_factory=list)


def _compute_row_hash(row: dict[str, Any]) -> str:
    canonical = json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _parse_bool(val: Any, default: bool | None = None) -> bool | None:
    if isinstance(val, bool):
        return val
    s = _clean_str(val).lower()
    if not s:
        return default
    if s in {"true", "1", "yes"}:
        return True
    if s in {"false", "0", "no"}:
        return False
    raise ValueError(f"Invalid boolean value: {val!r}")


def _parse_int(val: Any) -> int | None:
    s = _clean_str(val)
    if not s:
        return None
    if "." in s:
        f = float(s)
        if not f.is_integer():
            raise ValueError(f"Expected integer, got {val!r}")
        return int(f)
    return int(s)


def _parse_float(val: Any) -> float | None:
    s = _clean_str(val)
    if not s:
        return None
    return float(s)


def validate_and_map_fruits_rows(parsed: ParsedDataset) -> DatasetValidationResult:
    header_set = set(parsed.headers)
    missing_cols = [col for col in FRUITS_REQUIRED_COLUMNS if col not in header_set]
    unknown_cols = sorted(col for col in parsed.headers if col not in FRUITS_KNOWN_COLUMNS)

    if missing_cols:
        return DatasetValidationResult(
            dataset_type="fruits",
            filename=parsed.filename,
            file_format=parsed.file_format,
            total_rows=len(parsed.rows),
            valid_count=0,
            invalid_count=len(parsed.rows),
            missing_required_columns=missing_cols,
            unknown_columns=unknown_cols,
            issues=[
                DatasetValidationIssue(
                    row_number=0,
                    field=",".join(missing_cols),
                    error_code="missing_required_columns",
                    message=f"Missing required FRUITS columns: {', '.join(missing_cols)}",
                )
            ],
        )

    seen_fruits_ids: set[str] = set()
    issues: list[DatasetValidationIssue] = []
    mapped: list[MappedFruitsFarmer] = []

    for idx, row in enumerate(parsed.rows, start=1):
        fruits_id = _clean_str(row.get("fruits_id"))
        if not fruits_id:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    field="fruits_id",
                    error_code="missing_fruits_id",
                    message="fruits_id is required.",
                )
            )
            continue

        if fruits_id in seen_fruits_ids:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=fruits_id,
                    field="fruits_id",
                    error_code="duplicate_fruits_id",
                    message=f"Duplicate fruits_id {fruits_id!r} in dataset.",
                )
            )
            continue
        seen_fruits_ids.add(fruits_id)

        full_name = _clean_str(row.get("farmer_name"))
        state = _clean_str(row.get("state"))
        district = _clean_str(row.get("district"))
        if not full_name or not state or not district:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=fruits_id,
                    field="farmer_name/state/district",
                    error_code="missing_required_value",
                    message="farmer_name, state, and district must be non-empty.",
                )
            )
            continue

        unresolved: dict[str, Any] = {}
        try:
            age_years = _parse_int(row.get("age_years"))
            if age_years is not None and not (18 <= age_years <= 120):
                raise ValueError(f"age_years out of valid range [18, 120]: {age_years}")

            landholding_acres = _parse_float(row.get("landholding_acres"))
            if landholding_acres is not None and not (0.0 <= landholding_acres <= 10000.0):
                raise ValueError(f"landholding_acres out of valid range: {landholding_acres}")

            is_synthetic = _parse_bool(row.get("is_synthetic"), default=False)
            mobile_contactable = _parse_bool(row.get("mobile_contactable"), default=False)
            bank_available = _parse_bool(row.get("bank_account_available"), default=None)
        except ValueError as exc:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=fruits_id,
                    error_code="invalid_value",
                    message=str(exc),
                )
            )
            continue

        pin_code = _clean_str(row.get("pin_code")) or None
        if pin_code is not None and not PIN_CODE_RE.match(pin_code):
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=fruits_id,
                    field="pin_code",
                    error_code="invalid_pin_code",
                    message=f"Invalid 6-digit PIN code: {pin_code!r}",
                )
            )
            continue

        raw_gender = _clean_str(row.get("gender"))
        gender = None
        if raw_gender:
            gender = GENDER_MAP.get(raw_gender.lower())
            if gender is None:
                unresolved["gender"] = raw_gender

        raw_social = _clean_str(row.get("social_category"))
        social_category = None
        if raw_social:
            social_category = SOCIAL_CATEGORY_MAP.get(raw_social.lower())
            if social_category is None:
                unresolved["social_category"] = raw_social

        raw_role = _clean_str(row.get("cultivation_role"))
        cultivation_role = None
        if raw_role:
            cultivation_role = CULTIVATION_ROLE_MAP.get(raw_role.lower())
            if cultivation_role is None:
                unresolved["cultivation_role"] = raw_role

        raw_ownership = _clean_str(row.get("land_ownership_status"))
        land_ownership_verified = None
        if raw_ownership:
            key = raw_ownership.lower()
            if key in LAND_OWNERSHIP_VERIFIED_MAP:
                land_ownership_verified = LAND_OWNERSHIP_VERIFIED_MAP[key]
                if land_ownership_verified is None:
                    unresolved["land_ownership_status"] = raw_ownership
            else:
                unresolved["land_ownership_status"] = raw_ownership

        reg_status = _clean_str(row.get("fruits_registration_status"))
        fruits_id_registered: bool | None = None
        if reg_status.lower() == "active":
            fruits_id_registered = True
        elif reg_status.lower() == "inactive":
            fruits_id_registered = False
        elif reg_status:
            unresolved["fruits_registration_status"] = reg_status

        for col in unknown_cols:
            val = _clean_str(row.get(col))
            if val:
                unresolved[col] = val

        # Synthetic or non-contactable handles must never be mapped as contactable Farmer.phone
        raw_mobile = _clean_str(row.get("mobile_contact"))
        safe_phone = None
        if (
            raw_mobile
            and not is_synthetic
            and mobile_contactable is True
            and not raw_mobile.startswith("SYNTH-MOB-")
        ):
            safe_phone = raw_mobile

        record_source = _clean_str(row.get("record_source")) or "FRUITS_IMPORT"
        farmer_fields = {
            "fruits_id_number": fruits_id,
            "fruits_id_registered": fruits_id_registered,
            "full_name": full_name,
            "age_years": age_years,
            "gender": gender,
            "social_category": social_category,
            "phone": safe_phone,
            "state": state,
            "district": district,
            "taluk": _clean_str(row.get("taluk")) or None,
            "village": _clean_str(row.get("village")) or None,
            "pin_code": pin_code,
            "landholding_acres": landholding_acres,
            "cultivation_role": cultivation_role,
            "land_ownership_verified": land_ownership_verified,
            "verification_source": record_source.lower()[:40],
            "is_synthetic": bool(is_synthetic),
        }
        metadata = {
            "bank_account_available": bank_available,
            "fruits_registration_status": reg_status or None,
            "profile_last_updated": _clean_str(row.get("profile_last_updated")) or None,
            "mobile_contactable": bool(mobile_contactable),
            "record_source": record_source,
        }
        mapped.append(
            MappedFruitsFarmer(
                row_number=idx,
                row_hash=_compute_row_hash(row),
                fruits_id=fruits_id,
                farmer_fields=farmer_fields,
                metadata=metadata,
                unresolved_fields=unresolved,
            )
        )

    return DatasetValidationResult(
        dataset_type="fruits",
        filename=parsed.filename,
        file_format=parsed.file_format,
        total_rows=len(parsed.rows),
        valid_count=len(mapped),
        invalid_count=len(issues),
        unknown_columns=unknown_cols,
        issues=issues,
        mapped_fruits_records=mapped,
    )


def validate_and_map_kdca_rows(
    parsed: ParsedDataset,
    known_fruits_ids: set[str] | frozenset[str] | None = None,
) -> DatasetValidationResult:
    header_set = set(parsed.headers)
    missing_cols = [col for col in KDCA_REQUIRED_COLUMNS if col not in header_set]
    unknown_cols = sorted(col for col in parsed.headers if col not in KDCA_KNOWN_COLUMNS)

    if missing_cols:
        return DatasetValidationResult(
            dataset_type="kdca",
            filename=parsed.filename,
            file_format=parsed.file_format,
            total_rows=len(parsed.rows),
            valid_count=0,
            invalid_count=len(parsed.rows),
            missing_required_columns=missing_cols,
            unknown_columns=unknown_cols,
            issues=[
                DatasetValidationIssue(
                    row_number=0,
                    field=",".join(missing_cols),
                    error_code="missing_required_columns",
                    message=f"Missing required KDCA columns: {', '.join(missing_cols)}",
                )
            ],
        )

    seen_kdca_ids: set[str] = set()
    issues: list[DatasetValidationIssue] = []
    mapped: list[MappedKdcaCropRecord] = []

    for idx, row in enumerate(parsed.rows, start=1):
        kdca_record_id = _clean_str(row.get("kdca_record_id"))
        fruits_id = _clean_str(row.get("fruits_id"))
        if not kdca_record_id or not fruits_id:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=kdca_record_id or None,
                    field="kdca_record_id/fruits_id",
                    error_code="missing_identifier",
                    message="kdca_record_id and fruits_id are required.",
                )
            )
            continue

        if kdca_record_id in seen_kdca_ids:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=kdca_record_id,
                    field="kdca_record_id",
                    error_code="duplicate_kdca_record_id",
                    message=f"Duplicate kdca_record_id {kdca_record_id!r} in dataset.",
                )
            )
            continue
        seen_kdca_ids.add(kdca_record_id)

        if known_fruits_ids is not None and fruits_id not in known_fruits_ids:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=kdca_record_id,
                    field="fruits_id",
                    error_code="missing_fruits_reference",
                    message=f"Referenced fruits_id {fruits_id!r} was not found.",
                )
            )
            continue

        crop_year = _clean_str(row.get("crop_year"))
        season = _clean_str(row.get("season"))
        crop_name = _clean_str(row.get("crop_name"))
        if not crop_year or not season or not crop_name:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=kdca_record_id,
                    field="crop_year/season/crop_name",
                    error_code="missing_required_value",
                    message="crop_year, season, and crop_name are required.",
                )
            )
            continue

        if season not in VALID_KDCA_SEASONS:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=kdca_record_id,
                    field="season",
                    error_code="invalid_season",
                    message=f"Unsupported season: {season!r}",
                )
            )
            continue

        unresolved: dict[str, Any] = {}
        try:
            area_acres = _parse_float(row.get("cultivated_area_acres"))
            if area_acres is not None and not (0.0 <= area_acres <= 10000.0):
                raise ValueError(f"cultivated_area_acres out of range: {area_acres}")

            sowing_month = _parse_int(row.get("sowing_month"))
            if sowing_month is not None and not (1 <= sowing_month <= 12):
                raise ValueError(f"sowing_month must be 1-12, got {sowing_month}")

            is_synthetic = _parse_bool(row.get("is_synthetic"), default=False)
        except ValueError as exc:
            issues.append(
                DatasetValidationIssue(
                    row_number=idx,
                    source_identifier=kdca_record_id,
                    error_code="invalid_value",
                    message=str(exc),
                )
            )
            continue

        raw_irrigation = _clean_str(row.get("irrigation_type"))
        farmer_irrigation_hint = None
        if raw_irrigation:
            key = raw_irrigation.lower()
            if key in KDCA_TO_FARMER_IRRIGATION_MAP:
                farmer_irrigation_hint = KDCA_TO_FARMER_IRRIGATION_MAP[key]
                if farmer_irrigation_hint is None:
                    unresolved["irrigation_type"] = raw_irrigation
            else:
                unresolved["irrigation_type"] = raw_irrigation

        for col in unknown_cols:
            val = _clean_str(row.get(col))
            if val:
                unresolved[col] = val

        crop_record_fields = {
            "kdca_record_id": kdca_record_id,
            "fruits_id": fruits_id,
            "survey_number": _clean_str(row.get("survey_number")) or None,
            "hissa_number": _clean_str(row.get("hissa_number")) or None,
            "crop_year": crop_year,
            "season": season,
            "crop_name": crop_name,
            "cultivated_area_acres": area_acres,
            "irrigation_type": raw_irrigation or None,
            "sowing_month": sowing_month,
            "cultivation_status": _clean_str(row.get("cultivation_status")) or None,
            "assessment_date": _clean_str(row.get("assessment_date")) or None,
            "record_source": _clean_str(row.get("record_source")) or "KDCA_IMPORT",
            "is_synthetic": bool(is_synthetic),
        }
        mapped.append(
            MappedKdcaCropRecord(
                row_number=idx,
                row_hash=_compute_row_hash(row),
                kdca_record_id=kdca_record_id,
                fruits_id=fruits_id,
                crop_record_fields=crop_record_fields,
                farmer_irrigation_hint=farmer_irrigation_hint,
                unresolved_fields=unresolved,
            )
        )

    return DatasetValidationResult(
        dataset_type="kdca",
        filename=parsed.filename,
        file_format=parsed.file_format,
        total_rows=len(parsed.rows),
        valid_count=len(mapped),
        invalid_count=len(issues),
        unknown_columns=unknown_cols,
        issues=issues,
        mapped_kdca_records=mapped,
    )
