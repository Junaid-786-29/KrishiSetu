from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import SchemeSource

GOVERNMENT_LEVELS = frozenset({"central", "karnataka"})
SOURCE_TYPES = frozenset({"rss", "sitemap", "html_announcement", "official_publication"})

DEFAULT_OFFICIAL_SOURCES: list[dict] = [
    {
        "source_key": "pib-agriculture",
        "name": "Press Information Bureau (Official English RSS Feed)",
        "government_level": "central",
        "department": "Ministry of Agriculture & Farmers Welfare / PIB",
        "source_url": "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Reg=3",
        "source_type": "rss",
        "is_enabled": True,
    },
    {
        "source_key": "dafw-portal",
        "name": "Department of Agriculture & Farmers Welfare (Circulars & Schemes)",
        "government_level": "central",
        "department": "Department of Agriculture & Farmers Welfare",
        "source_url": "https://agriwelfare.gov.in",
        "source_type": "html_announcement",
        "is_enabled": True,
    },
    {
        "source_key": "myscheme-portal",
        "name": "myScheme National Scheme Portal",
        "government_level": "central",
        "department": "National e-Governance Division / MeitY",
        "source_url": "https://www.myscheme.gov.in",
        "source_type": "official_publication",
        "is_enabled": True,
    },
    {
        "source_key": "india-gov-portal",
        "name": "National Portal of India (Agriculture)",
        "government_level": "central",
        "department": "Government of India",
        "source_url": "https://www.india.gov.in",
        "source_type": "official_publication",
        "is_enabled": False,
    },
    {
        "source_key": "karnataka-raitamitra",
        "name": "Raitha Mitra (Karnataka Department of Agriculture - Schemes)",
        "government_level": "karnataka",
        "department": "Department of Agriculture, Government of Karnataka",
        "source_url": "https://raitamitra.karnataka.gov.in/128/scheme--details/en",
        "source_type": "html_announcement",
        "is_enabled": True,
    },
    {
        "source_key": "karnataka-fruits",
        "name": "Karnataka FRUITS Farmer Registration Portal",
        "government_level": "karnataka",
        "department": "Government of Karnataka",
        "source_url": "https://fruits.karnataka.gov.in",
        "source_type": "official_publication",
        "is_enabled": False,
    },
]

_LEGACY_SOURCE_UPGRADES: dict[str, tuple[str, str, str]] = {
    "pib-agriculture": (
        "https://pib.gov.in",
        "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Reg=3",
        "rss",
    ),
    "karnataka-raitamitra": (
        "https://raitamitra.karnataka.gov.in",
        "https://raitamitra.karnataka.gov.in/128/scheme--details/en",
        "html_announcement",
    ),
}


def ensure_default_sources(db: Session) -> list[SchemeSource]:
    existing_by_key = {
        src.source_key: src
        for src in db.scalars(select(SchemeSource)).all()
    }
    changed = False
    for item in DEFAULT_OFFICIAL_SOURCES:
        key = item["source_key"]
        if key not in existing_by_key:
            db.add(SchemeSource(**item))
            changed = True
            continue
        legacy = _LEGACY_SOURCE_UPGRADES.get(key)
        if legacy and existing_by_key[key].source_url == legacy[0]:
            existing_by_key[key].source_url = legacy[1]
            existing_by_key[key].source_type = legacy[2]
            existing_by_key[key].name = item["name"]
            changed = True
    if changed:
        db.commit()
    return list(db.scalars(select(SchemeSource).order_by(SchemeSource.id.asc())).all())


def list_sources(db: Session, ensure_defaults: bool = True) -> list[SchemeSource]:
    if ensure_defaults:
        return ensure_default_sources(db)
    return list(db.scalars(select(SchemeSource).order_by(SchemeSource.id.asc())).all())


def set_source_enabled(db: Session, source_id: int, is_enabled: bool) -> SchemeSource:
    source = db.get(SchemeSource, source_id)
    if source is None:
        raise LookupError(f"SchemeSource with id={source_id} not found.")
    try:
        source.is_enabled = is_enabled
        source.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(source)
        return source
    except SQLAlchemyError:
        db.rollback()
        raise
