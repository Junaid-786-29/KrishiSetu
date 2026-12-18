from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import logging
import os
import re
from threading import Lock
from typing import Callable
from urllib.error import URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser
import xml.etree.ElementTree as ET

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import DiscoveryRun, Scheme, SchemeDiscovery, SchemeSource
from app.services.source_registry import ensure_default_sources

logger = logging.getLogger("krishisetu.discovery")

DISCOVERY_TYPES = frozenset({"new_scheme", "scheme_update", "extension", "deadline_update", "other"})
REVIEW_STATUSES = frozenset({"pending", "reviewed", "rejected", "duplicate"})

SCHEME_INTENT_KEYWORDS = (
    "scheme",
    "yojana",
    "subsidy",
    "farmer assistance",
    "agriculture support",
    "financial assistance",
    "crop insurance",
    "loan assistance",
    "grant",
    "beneficiary",
    "programme",
    "program",
    "krishi bhagya",
    "raitha siri",
    "raitha vidya",
    "pmfme",
    "kcc",
    "kisan credit card",
    "pm-kisan",
    "pmfby",
    "ಯೋಜನೆ",
    "ಸಹಾಯಧನ",
    "ಸಬ್ಸಿಡಿ",
    "ಬೆಳೆ ವಿಮೆ",
    "ಸಾಲ ಸಹಾಯ",
    "ಅನುದಾನ",
    "ಕೃಷಿ ಭಾಗ್ಯ",
    "ರೈತ ಸಿರಿ",
)

AGRI_CONTEXT_KEYWORDS = (
    "agriculture",
    "agricultural",
    "farmer",
    "farmers",
    "krishi",
    "raitha",
    "kisan",
    "crop",
    "irrigation",
    "horticulture",
    "seed",
    "millet",
    "dairy",
    "fisheries",
    "food processing",
    "pmfme",
    "kcc",
    "ರೈತ",
    "ಕೃಷಿ",
    "ಬೆಳೆ",
    "ನೀರಾವರಿ",
)

REJECTED_URL_PATTERNS = (
    "login",
    "signin",
    "sign-in",
    "signup",
    "sign-up",
    "register",
    "registration",
    "logout",
    "auth/",
    "/auth",
    "forgotpassword",
    "resetpassword",
    "/rti",
    "rti/",
    "rti_",
    "right-to-information",
    "contact-us",
    "contactus",
    "about-us",
    "aboutus",
    "privacy-policy",
    "privacypolicy",
    "terms-of-use",
    "terms-and-conditions",
    "disclaimer",
    "accessibility",
    "feedback",
    "sitemap",
    "gallery",
    "tender",
    "recruitment",
    "career",
    "/search",
    "?search=",
    "mailto:",
    "tel:",
)

REJECTED_TITLE_EXACT = frozenset(
    {
        "home",
        "login",
        "sign in",
        "sign up",
        "register",
        "rti",
        "right to information",
        "about",
        "about us",
        "contact",
        "contact us",
        "privacy policy",
        "terms of use",
        "terms and conditions",
        "disclaimer",
        "feedback",
        "search",
        "read more",
        "click here",
        "view all",
        "skip to main content",
        "ಮಾಹಿತಿ ಹಕ್ಕು",
        "ಮುಖಪುಟ",
        "ಲಾಗಿನ್",
        "ನೋಂದಣಿ",
        "ಸಂಪರ್ಕಿಸಿ",
        "ನಮ್ಮ ಬಗ್ಗೆ",
    }
)

REJECTED_TITLE_PHRASES = (
    "login",
    "sign in",
    "sign up",
    "privacy policy",
    "terms & conditions",
    "terms and conditions",
    "contact us",
    "about us",
    "right to information",
    "ಮಾಹಿತಿ ಹಕ್ಕು",
    "ಲಾಗಿನ್",
)
REJECTED_TITLE_WORD_RE = re.compile(r"\b(rti|login|logout)\b", flags=re.IGNORECASE)

USER_AGENT = "KrishiSetu-DiscoveryAgent/1.0 (+official-scheme-monitor)"
STALE_RUN_TIMEOUT_SECONDS = int(os.getenv("KRISHISETU_DISCOVERY_STALE_SECONDS", "1800"))
_run_lock = Lock()


@dataclass(frozen=True)
class ParsedAnnouncement:
    title: str
    summary: str
    source_url: str
    published_at: datetime | None
    source_excerpt: str


class _HtmlLinkParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.links: list[tuple[str, str, str]] = []
        self.next_pages: list[str] = []
        self._skip_depth = 0
        self._in_a = False
        self._current_href = ""
        self._current_text: list[str] = []
        self._in_row = False
        self._row_text: list[str] = []
        self._row_links: list[tuple[str, str]] = []

    def _is_ignored_container(self, tag: str, attr_map: dict[str, str | None]) -> bool:
        tag_lower = tag.lower()
        if tag_lower in {"nav", "footer", "script", "style", "noscript"}:
            return True
        role = (attr_map.get("role") or "").lower()
        if role in {"navigation", "contentinfo"}:
            return True
        classes = (attr_map.get("class") or "").lower()
        elem_id = (attr_map.get("id") or "").lower()
        combined = f"{classes} {elem_id}"
        return any(
            token in combined
            for token in ("navbar", "nav-menu", "footer", "breadcrumb", "sidebar-menu", "top-menu")
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if self._skip_depth > 0 or self._is_ignored_container(tag, attr_map):
            self._skip_depth += 1
            return

        tag_lower = tag.lower()
        if tag_lower in {"tr", "li"} and not self._in_row:
            self._in_row = True
            self._row_text = []
            self._row_links = []

        if tag_lower == "a":
            href = (attr_map.get("href") or "").strip()
            if href and not href.startswith("#") and not href.lower().startswith("javascript:"):
                resolved = urljoin(self.base_url, href)
                self._in_a = True
                self._current_href = resolved
                self._current_text = []
                rel = (attr_map.get("rel") or "").lower()
                if "next" in rel and not _is_rejected_url(resolved):
                    self.next_pages.append(resolved)

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_row:
            self._row_text.append(data)
        if self._in_a:
            self._current_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth > 0:
            self._skip_depth -= 1
            return
        tag_lower = tag.lower()
        if tag_lower == "a" and self._in_a:
            text = re.sub(r"\s+", " ", "".join(self._current_text)).strip()
            if text:
                if self._in_row:
                    self._row_links.append((text, self._current_href))
                else:
                    self.links.append((text, self._current_href, ""))
                if text.lower() in {"next", "next >", "older"} and not _is_rejected_url(
                    self._current_href
                ):
                    self.next_pages.append(self._current_href)
            self._in_a = False
            self._current_href = ""
            self._current_text = []
        elif tag_lower in {"tr", "li"} and self._in_row:
            row_ctx = re.sub(r"\s+", " ", "".join(self._row_text)).strip()
            for link_text, href in self._row_links:
                self.links.append((link_text, href, row_ctx))
            self._in_row = False
            self._row_text = []
            self._row_links = []


def _get_timeout_seconds() -> float:
    return float(os.getenv("KRISHISETU_DISCOVERY_TIMEOUT_SECONDS", "10"))


def _should_respect_robots() -> bool:
    return os.getenv("KRISHISETU_RESPECT_ROBOTS_TXT", "true").lower() == "true"


def _normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", title.strip().lower())


def _compute_content_hash(normalized_title: str, source_url: str, summary: str, excerpt: str) -> str:
    raw = f"{normalized_title}|{source_url.strip()}|{summary.strip()}|{excerpt.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_datetime(raw: str | None) -> datetime | None:
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _is_rejected_url(url: str) -> bool:
    lowered = (url or "").strip().lower()
    if not lowered or not lowered.startswith(("http://", "https://")):
        return True
    if any(pattern in lowered for pattern in REJECTED_URL_PATTERNS):
        return True
    parsed = urlparse(lowered)
    path = parsed.path.rstrip("/")
    if path in {"", "/index", "/index.html", "/index.aspx", "/home", "/default.aspx"} and not parsed.query:
        return True
    if "page=" in parsed.query and "scheme" not in path:
        return True
    return False


def _is_relevant_announcement(title: str, summary: str, url: str = "") -> bool:
    if url and _is_rejected_url(url):
        return False

    norm_title = _normalize_title(title)
    if not norm_title or len(norm_title) < 8:
        return False
    if norm_title in REJECTED_TITLE_EXACT:
        return False
    if any(phrase in norm_title for phrase in REJECTED_TITLE_PHRASES):
        return False
    if REJECTED_TITLE_WORD_RE.search(norm_title):
        return False

    # Evaluate title and summary text (never the URL domain name alone).
    text_body = f"{norm_title} {summary.strip().lower()}"
    has_scheme_intent = any(term in text_body for term in SCHEME_INTENT_KEYWORDS)
    has_agri_context = any(term in text_body for term in AGRI_CONTEXT_KEYWORDS)

    if has_scheme_intent and has_agri_context:
        return True
    if has_scheme_intent and any(
        term in text_body
        for term in ("krishi", "raitha", "kisan", "crop", "farmer", "pmfme", "kcc", "ರೈತ", "ಕೃಷಿ")
    ):
        return True
    return False


def _classify_discovery_type(
    title: str,
    summary: str,
    existing_schemes: list[Scheme],
) -> tuple[str, int | None]:
    text = f"{title} {summary}".lower()
    linked_scheme_id: int | None = None
    for scheme in existing_schemes:
        if scheme.is_synthetic:
            continue
        if scheme.scheme_code.lower() in text or scheme.name.lower() in text:
            linked_scheme_id = scheme.id
            break

    if "extend" in text or "extension" in text or "ವಿಸ್ತರಣೆ" in text:
        return "extension", linked_scheme_id
    if "deadline" in text or "last date" in text or "ಕೊನೆಯ ದಿನಾಂಕ" in text:
        return "deadline_update", linked_scheme_id
    if linked_scheme_id is not None or "update" in text or "revise" in text or "amend" in text:
        return "scheme_update", linked_scheme_id
    if "launch" in text or "new scheme" in text or "scheme" in text or "yojana" in text or "ಯೋಜನೆ" in text:
        return "new_scheme", linked_scheme_id
    return "other", linked_scheme_id


def default_http_fetcher(url: str, timeout: float) -> str:
    if _should_respect_robots():
        parsed = urlparse(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        rp = RobotFileParser()
        rp.set_url(robots_url)
        try:
            rp.read()
            if not rp.can_fetch(USER_AGENT, url):
                raise PermissionError(f"Blocked by robots.txt for {url}")
        except (URLError, OSError):
            pass

    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_rss_content(body: str, base_url: str) -> list[ParsedAnnouncement]:
    root = ET.fromstring(body)
    items: list[ParsedAnnouncement] = []

    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = urljoin(base_url, (item.findtext("link") or base_url).strip())
        summary = re.sub(r"<[^>]+>", " ", (item.findtext("description") or "")).strip()
        pub_dt = _parse_datetime(item.findtext("pubDate"))
        if title and _is_relevant_announcement(title, summary, link):
            items.append(
                ParsedAnnouncement(
                    title=title[:300],
                    summary=summary[:1000],
                    source_url=link[:500],
                    published_at=pub_dt,
                    source_excerpt=summary[:500],
                )
            )

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for entry in root.findall(".//atom:entry", ns):
        title = (entry.findtext("atom:title", namespaces=ns) or "").strip()
        link_el = entry.find("atom:link", ns)
        href = link_el.attrib.get("href", base_url) if link_el is not None else base_url
        resolved_link = urljoin(base_url, href)
        summary = (entry.findtext("atom:summary", namespaces=ns) or "").strip()
        pub_dt = _parse_datetime(entry.findtext("atom:updated", namespaces=ns))
        if title and _is_relevant_announcement(title, summary, resolved_link):
            items.append(
                ParsedAnnouncement(
                    title=title[:300],
                    summary=summary[:1000],
                    source_url=resolved_link[:500],
                    published_at=pub_dt,
                    source_excerpt=summary[:500],
                )
            )
    return items


def parse_sitemap_content(
    body: str,
    base_url: str,
) -> tuple[list[ParsedAnnouncement], list[str]]:
    root = ET.fromstring(body)
    items: list[ParsedAnnouncement] = []
    child_sitemaps: list[str] = []

    for sm_el in root.iter():
        if sm_el.tag.endswith("sitemap"):
            for child in sm_el:
                if child.tag.endswith("loc") and child.text:
                    child_sitemaps.append(urljoin(base_url, child.text.strip()))

    for url_el in root.iter():
        if not url_el.tag.endswith("url"):
            continue
        loc = ""
        lastmod = None
        for child in url_el:
            if child.tag.endswith("loc") and child.text:
                loc = child.text.strip()
            elif child.tag.endswith("lastmod") and child.text:
                lastmod = _parse_datetime(child.text)
        if not loc:
            continue
        resolved = urljoin(base_url, loc)
        path_slug = urlparse(resolved).path.rstrip("/").split("/")[-1]
        slug_title = path_slug.replace("-", " ").replace("_", " ").strip().title()
        if slug_title and _is_relevant_announcement(slug_title, f"Scheme page {slug_title}", resolved):
            items.append(
                ParsedAnnouncement(
                    title=slug_title[:300],
                    summary=f"Sitemap entry discovered at {resolved}",
                    source_url=resolved[:500],
                    published_at=lastmod,
                    source_excerpt=resolved[:500],
                )
            )
    return items, child_sitemaps


GENERIC_DOWNLOAD_LINK_RE = re.compile(
    r"^(download|view|click here|pdf|docx?|open)\b.*$", flags=re.IGNORECASE
)


def _derive_link_title_and_summary(link_text: str, row_ctx: str) -> tuple[str, str]:
    if GENERIC_DOWNLOAD_LINK_RE.match(link_text) and row_ctx:
        cleaned_ctx = row_ctx.replace(link_text, "").strip(" -:|,")
        if len(cleaned_ctx) >= 8:
            return cleaned_ctx[:300], row_ctx[:1000]
    return link_text[:300], (row_ctx or link_text)[:1000]


def parse_html_content(
    body: str,
    base_url: str,
) -> tuple[list[ParsedAnnouncement], list[str]]:
    parser = _HtmlLinkParser(base_url)
    parser.feed(body)
    items: list[ParsedAnnouncement] = []
    seen_page_pairs: set[tuple[str, str]] = set()
    for text, href, row_ctx in parser.links:
        title, summary = _derive_link_title_and_summary(text, row_ctx)
        if not _is_relevant_announcement(title, summary, href):
            continue
        pair = (_normalize_title(title), href[:500])
        if pair in seen_page_pairs:
            continue
        seen_page_pairs.add(pair)
        items.append(
            ParsedAnnouncement(
                title=title,
                summary=summary,
                source_url=href[:500],
                published_at=None,
                source_excerpt=summary[:500],
            )
        )
    return items, parser.next_pages


def _fetch_and_parse_source(
    source: SchemeSource,
    fetcher: Callable[[str, float], str],
    timeout: float,
    max_pages: int = 2,
) -> list[ParsedAnnouncement]:
    announcements: list[ParsedAnnouncement] = []
    visited: set[str] = set()
    queue = [source.source_url]

    while queue and len(visited) < max_pages:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        body = fetcher(url, timeout)

        if source.source_type == "rss":
            announcements.extend(parse_rss_content(body, url))
        elif source.source_type == "sitemap":
            sm_items, child_sitemaps = parse_sitemap_content(body, url)
            announcements.extend(sm_items)
            for child_url in child_sitemaps:
                if child_url not in visited and len(queue) + len(visited) < max_pages:
                    queue.append(child_url)
        else:
            page_items, next_pages = parse_html_content(body, url)
            announcements.extend(page_items)
            for next_url in next_pages:
                if next_url not in visited and len(queue) + len(visited) < max_pages:
                    queue.append(next_url)

    return announcements


def _upsert_candidate(
    db: Session,
    source: SchemeSource,
    item: ParsedAnnouncement,
    existing_schemes: list[Scheme],
    now: datetime,
    seen_by_key: dict[tuple[str, str], SchemeDiscovery],
    seen_by_hash: dict[str, SchemeDiscovery],
) -> str:
    if not item.title or not item.title.strip() or not item.source_url or not item.source_url.strip():
        raise ValueError("Candidate missing required title or source_url.")

    norm_title = _normalize_title(item.title)
    source_url = item.source_url.strip()[:500]
    content_hash = _compute_content_hash(
        norm_title, source_url, item.summary, item.source_excerpt
    )
    key = (norm_title, source_url)

    by_hash = seen_by_hash.get(content_hash) or db.scalar(
        select(SchemeDiscovery).where(SchemeDiscovery.content_hash == content_hash)
    )
    if by_hash is not None:
        by_hash.last_seen_at = now
        by_hash.updated_at = now
        seen_by_hash[content_hash] = by_hash
        seen_by_key[(by_hash.normalized_title, by_hash.source_url)] = by_hash
        logger.info("discovery.duplicate_detected source=%s title=%r", source.source_key, item.title)
        return "duplicate"

    by_key = seen_by_key.get(key) or db.scalar(
        select(SchemeDiscovery).where(
            SchemeDiscovery.normalized_title == norm_title,
            SchemeDiscovery.source_url == source_url,
        )
    )
    discovery_type, linked_scheme_id = _classify_discovery_type(
        item.title, item.summary, existing_schemes
    )

    if by_key is not None:
        by_key.summary = item.summary
        by_key.source_excerpt = item.source_excerpt
        by_key.content_hash = content_hash
        by_key.discovery_type = discovery_type
        by_key.linked_scheme_id = linked_scheme_id
        by_key.published_at = item.published_at or by_key.published_at
        by_key.last_seen_at = now
        by_key.updated_at = now
        seen_by_key[key] = by_key
        seen_by_hash[content_hash] = by_key
        logger.info("discovery.candidate_updated source=%s title=%r", source.source_key, item.title)
        return "updated"

    candidate = SchemeDiscovery(
        source_id=source.id,
        title=item.title,
        normalized_title=norm_title,
        summary=item.summary,
        government_level=source.government_level,
        department=source.department,
        source_url=source_url,
        published_at=item.published_at,
        discovered_at=now,
        source_excerpt=item.source_excerpt,
        content_hash=content_hash,
        discovery_type=discovery_type,
        review_status="pending",
        linked_scheme_id=linked_scheme_id,
        last_seen_at=now,
        created_at=now,
        updated_at=now,
    )
    try:
        with db.begin_nested():
            db.add(candidate)
            db.flush()
    except IntegrityError:
        existing = db.scalar(
            select(SchemeDiscovery).where(
                SchemeDiscovery.normalized_title == norm_title,
                SchemeDiscovery.source_url == source_url,
            )
        )
        if existing is not None:
            existing.last_seen_at = now
            existing.updated_at = now
            seen_by_key[key] = existing
            seen_by_hash[existing.content_hash] = existing
        logger.warning(
            "discovery.duplicate_integrity_recovered source=%s title=%r url=%s",
            source.source_key,
            item.title,
            source_url,
        )
        return "duplicate"

    seen_by_key[key] = candidate
    seen_by_hash[content_hash] = candidate
    logger.info("discovery.candidate_found source=%s title=%r", source.source_key, item.title)
    return "created"


def run_discovery_cycle(
    db: Session,
    trigger_type: str = "manual",
    fetcher: Callable[[str, float], str] | None = None,
) -> DiscoveryRun:
    if not _run_lock.acquire(blocking=False):
        raise RuntimeError("A discovery run is already in progress.")

    run: DiscoveryRun | None = None
    try:
        now_utc = datetime.now(timezone.utc)
        active_runs = list(
            db.scalars(select(DiscoveryRun).where(DiscoveryRun.status == "running")).all()
        )
        for active in active_runs:
            started = (
                active.started_at
                if active.started_at.tzinfo
                else active.started_at.replace(tzinfo=timezone.utc)
            )
            if (now_utc - started) > timedelta(seconds=STALE_RUN_TIMEOUT_SECONDS):
                active.status = "failed"
                active.completed_at = now_utc
                active.error_summary = "Marked failed after stale/interrupted run."
                logger.warning("discovery.stale_run_recovered run_id=%s", active.id)
            else:
                raise RuntimeError("A discovery run is already in progress.")
        if active_runs:
            db.commit()

        ensure_default_sources(db)
        started_at = datetime.now(timezone.utc)
        run = DiscoveryRun(
            trigger_type=trigger_type,
            status="running",
            started_at=started_at,
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        logger.info("discovery.run_started run_id=%s trigger=%s", run.id, trigger_type)

        http_fetcher = fetcher or default_http_fetcher
        timeout = _get_timeout_seconds()
        enabled_sources = list(
            db.scalars(
                select(SchemeSource)
                .where(SchemeSource.is_enabled.is_(True))
                .order_by(SchemeSource.id.asc())
            ).all()
        )
        existing_schemes = list(db.scalars(select(Scheme)).all())
        seen_by_key: dict[tuple[str, str], SchemeDiscovery] = {}
        seen_by_hash: dict[str, SchemeDiscovery] = {}

        errors: list[str] = []
        for source in enabled_sources:
            now = datetime.now(timezone.utc)
            source.last_checked_at = now
            run.sources_checked += 1
            try:
                announcements = _fetch_and_parse_source(source, http_fetcher, timeout)
                for item in announcements:
                    try:
                        outcome = _upsert_candidate(
                            db, source, item, existing_schemes, now, seen_by_key, seen_by_hash
                        )
                        if outcome == "created":
                            run.candidates_created += 1
                        elif outcome == "updated":
                            run.candidates_updated += 1
                        else:
                            run.duplicates_skipped += 1
                    except Exception as cand_exc:
                        logger.warning(
                            "discovery.candidate_error source=%s url=%s error=%s",
                            source.source_key,
                            item.source_url,
                            cand_exc,
                        )

                source.last_successful_check_at = now
                source.last_error = None
                logger.info(
                    "discovery.source_checked source=%s items=%s",
                    source.source_key,
                    len(announcements),
                )
            except ET.ParseError as exc:
                err_msg = f"{source.source_key}: XML parse error: {exc}"
                source.last_error = err_msg
                run.sources_failed += 1
                errors.append(err_msg)
                logger.warning("discovery.parsing_failure %s", err_msg)
            except Exception as exc:
                err_msg = f"{source.source_key}: {exc}"
                source.last_error = err_msg
                run.sources_failed += 1
                errors.append(err_msg)
                logger.warning("discovery.source_unavailable %s", err_msg)

        run.completed_at = datetime.now(timezone.utc)
        run.error_summary = "; ".join(errors)
        if run.sources_failed == 0:
            run.status = "completed"
        elif run.sources_failed < run.sources_checked:
            run.status = "completed_with_errors"
        else:
            run.status = "failed" if run.sources_checked > 0 else "completed"

        db.commit()
        db.refresh(run)
        logger.info(
            "discovery.run_completed run_id=%s status=%s created=%s updated=%s duplicates=%s failed=%s",
            run.id,
            run.status,
            run.candidates_created,
            run.candidates_updated,
            run.duplicates_skipped,
            run.sources_failed,
        )
        return run
    except Exception as exc:
        db.rollback()
        if run is not None and run.id is not None:
            persisted = db.get(DiscoveryRun, run.id)
            if persisted is not None and persisted.status == "running":
                persisted.status = "failed"
                persisted.completed_at = datetime.now(timezone.utc)
                persisted.error_summary = str(exc)
                db.commit()
        raise
    finally:
        _run_lock.release()


def list_discovery_candidates(
    db: Session,
    review_status: str | None = None,
    discovery_type: str | None = None,
    government_level: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[SchemeDiscovery]:
    stmt = select(SchemeDiscovery).order_by(
        SchemeDiscovery.discovered_at.desc(), SchemeDiscovery.id.desc()
    )
    if review_status:
        stmt = stmt.where(SchemeDiscovery.review_status == review_status)
    if discovery_type:
        stmt = stmt.where(SchemeDiscovery.discovery_type == discovery_type)
    if government_level:
        stmt = stmt.where(SchemeDiscovery.government_level == government_level)
    return list(db.scalars(stmt.limit(limit).offset(offset)).all())


def get_discovery_candidate(db: Session, candidate_id: int) -> SchemeDiscovery:
    candidate = db.get(SchemeDiscovery, candidate_id)
    if candidate is None:
        raise LookupError(f"SchemeDiscovery with id={candidate_id} not found.")
    return candidate


def update_candidate_review_status(
    db: Session,
    candidate_id: int,
    review_status: str,
) -> SchemeDiscovery:
    if review_status not in REVIEW_STATUSES:
        raise ValueError(f"Unsupported review_status: {review_status!r}")
    candidate = get_discovery_candidate(db, candidate_id)
    try:
        candidate.review_status = review_status
        candidate.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(candidate)
        return candidate
    except Exception as exc:
        db.rollback()
        if run is not None and run.id is not None:
            persisted = db.get(DiscoveryRun, run.id)
            if persisted is not None and persisted.status == "running":
                persisted.status = "failed"
                persisted.completed_at = datetime.now(timezone.utc)
                persisted.error_summary = str(exc)
                db.commit()
        raise


def list_discovery_runs(db: Session, limit: int = 20, offset: int = 0) -> list[DiscoveryRun]:
    stmt = (
        select(DiscoveryRun)
        .order_by(DiscoveryRun.started_at.desc(), DiscoveryRun.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(stmt).all())
