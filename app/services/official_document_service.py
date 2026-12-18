from datetime import datetime, timezone
import hashlib
from io import BytesIO
import ipaddress
import logging
import os
from pathlib import Path
import re
import socket
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4
import xml.etree.ElementTree as ET
import zipfile
import zlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import OfficialDocument, SchemeDiscovery, SchemeSource

logger = logging.getLogger("krishisetu.documents")

DOCS_STORAGE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "official_documents"
USER_AGENT = "KrishiSetu-DocumentProcessor/1.0 (+official-scheme-monitor)"

OFFICIAL_DOMAIN_SUFFIXES = (".gov.in", ".nic.in")
WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


class UnsafeDocumentURLError(ValueError):
    pass


class DocumentValidationError(ValueError):
    pass


def _max_download_bytes() -> int:
    return int(os.getenv("KRISHISETU_DOC_MAX_BYTES", str(10 * 1024 * 1024)))


def _download_timeout_seconds() -> float:
    return float(os.getenv("KRISHISETU_DOC_TIMEOUT_SECONDS", "15"))


def _is_disallowed_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_official_document_url(
    url: str,
    allowed_hosts: set[str] | None = None,
    resolve_dns: bool = True,
) -> str:
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeDocumentURLError("Only HTTP and HTTPS URLs are allowed.")
    if not parsed.hostname:
        raise UnsafeDocumentURLError("URL must include a valid hostname.")

    host = parsed.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        raise UnsafeDocumentURLError(f"Localhost or internal hostname rejected: {host}")

    if _is_disallowed_ip(host):
        raise UnsafeDocumentURLError(f"Private or reserved IP address rejected: {host}")

    if ".." in parsed.path:
        raise UnsafeDocumentURLError("Path traversal sequences are not allowed in URL.")

    is_official = host.endswith(OFFICIAL_DOMAIN_SUFFIXES) or (
        allowed_hosts is not None and host in allowed_hosts
    )
    if not is_official:
        raise UnsafeDocumentURLError(f"Domain {host!r} is not an approved official domain.")

    if resolve_dns:
        try:
            addr_info = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
            for entry in addr_info:
                resolved_ip = entry[4][0]
                if _is_disallowed_ip(resolved_ip):
                    raise UnsafeDocumentURLError(
                        f"Hostname {host!r} resolved to disallowed IP {resolved_ip}."
                    )
        except socket.gaierror:
            pass

    return cleaned


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def default_document_fetcher(
    url: str,
    timeout: float,
    max_bytes: int,
    allowed_hosts: set[str] | None = None,
) -> tuple[bytes, str, str]:
    opener = build_opener(_NoRedirectHandler)
    current_url = validate_official_document_url(url, allowed_hosts=allowed_hosts)
    max_redirects = 3

    for _ in range(max_redirects + 1):
        req = Request(current_url, headers={"User-Agent": USER_AGENT})
        try:
            with opener.open(req, timeout=timeout) as resp:
                content_type = resp.headers.get("Content-Type", "")
                content_length = resp.headers.get("Content-Length")
                if content_length and int(content_length) > max_bytes:
                    raise DocumentValidationError(
                        f"Document exceeds maximum allowed size ({max_bytes} bytes)."
                    )
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise DocumentValidationError(
                            f"Document stream exceeded maximum allowed size ({max_bytes} bytes)."
                        )
                    chunks.append(chunk)
                return b"".join(chunks), content_type, current_url
        except HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if not location:
                    raise DocumentValidationError("Redirect response missing Location header.") from exc
                next_url = urljoin(current_url, location)
                current_url = validate_official_document_url(next_url, allowed_hosts=allowed_hosts)
                continue
            raise DocumentValidationError(f"HTTP error {exc.code} downloading document.") from exc
        except URLError as exc:
            raise DocumentValidationError(f"Network error downloading document: {exc}") from exc

    raise DocumentValidationError("Too many redirects while downloading document.")


def detect_document_format(data: bytes) -> str:
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(data)) as zf:
                if "word/document.xml" in zf.namelist():
                    return "docx"
        except zipfile.BadZipFile:
            return "unknown"
    return "unknown"


def extract_docx_segments(data: bytes) -> tuple[str, list[dict[str, Any]], str]:
    try:
        with zipfile.ZipFile(BytesIO(data)) as zf:
            if "word/document.xml" not in zf.namelist():
                return "", [], "failed"
            xml_bytes = zf.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError, RuntimeError) as exc:
        raise DocumentValidationError(f"Malformed DOCX archive: {exc}") from exc

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise DocumentValidationError(f"Malformed DOCX XML: {exc}") from exc

    body = root.find("w:body", WORD_NS)
    if body is None:
        return "", [], "failed"

    segments: list[dict[str, Any]] = []
    para_idx = 0
    table_idx = 0

    for child in body:
        tag_name = child.tag.split("}")[-1]
        if tag_name == "p":
            texts = [t.text for t in child.findall(".//w:t", WORD_NS) if t.text]
            joined = re.sub(r"\s+", " ", "".join(texts)).strip()
            if joined:
                para_idx += 1
                segments.append({"ref": f"Paragraph {para_idx}", "type": "paragraph", "text": joined})
        elif tag_name == "tbl":
            table_idx += 1
            for row_idx, tr in enumerate(child.findall("w:tr", WORD_NS), start=1):
                cells: list[str] = []
                for tc in tr.findall("w:tc", WORD_NS):
                    cell_texts = [t.text for t in tc.findall(".//w:t", WORD_NS) if t.text]
                    cell_str = re.sub(r"\s+", " ", "".join(cell_texts)).strip()
                    if cell_str:
                        cells.append(cell_str)
                if cells:
                    segments.append(
                        {
                            "ref": f"Table {table_idx}, Row {row_idx}",
                            "type": "table_row",
                            "text": " | ".join(cells),
                        }
                    )

    full_text = "\n".join(f"[{seg['ref']}] {seg['text']}" for seg in segments)
    status = "processed" if segments else "failed"
    return full_text, segments, status


def _unescape_pdf_literal(raw: str) -> str:
    return (
        raw.replace(r"\(", "(")
        .replace(r"\)", ")")
        .replace(r"\\", "\\")
        .replace(r"\n", " ")
        .replace(r"\r", " ")
        .replace(r"\t", " ")
    )


def _extract_text_from_pdf_stream(stream_bytes: bytes) -> str:
    text_source = stream_bytes.decode("latin-1", errors="replace")
    parts: list[str] = []

    for match in re.finditer(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", text_source):
        parts.append(_unescape_pdf_literal(match.group(1)))

    for arr_match in re.finditer(r"\[(.*?)\]\s*TJ", text_source, flags=re.DOTALL):
        inner = arr_match.group(1)
        tokens = re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)", inner)
        if tokens:
            parts.append("".join(_unescape_pdf_literal(t) for t in tokens))

    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def extract_pdf_segments(data: bytes) -> tuple[str, list[dict[str, Any]], str, bool]:
    if not data.startswith(b"%PDF-"):
        raise DocumentValidationError("Invalid PDF signature.")
    if b"%%EOF" not in data[-2048:] and b"endobj" not in data:
        raise DocumentValidationError("Malformed or truncated PDF file.")
    if re.search(rb"/Encrypt\b", data):
        return "", [], "encrypted", False

    segments: list[dict[str, Any]] = []
    page_idx = 0

    for stream_match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, flags=re.DOTALL):
        raw_stream = stream_match.group(1)
        header_window = data[max(0, stream_match.start() - 250) : stream_match.start()]
        decoded = raw_stream
        if b"/FlateDecode" in header_window:
            try:
                decoded = zlib.decompress(raw_stream)
            except zlib.error:
                continue

        extracted = _extract_text_from_pdf_stream(decoded)
        if extracted:
            page_idx += 1
            segments.append({"ref": f"Page {page_idx}", "type": "page", "text": extracted})

    if not segments:
        # Valid PDF structure with no extractable text streams (e.g., scanned image PDF).
        return "", [], "ocr_required", True

    full_text = "\n".join(f"[{seg['ref']}] {seg['text']}" for seg in segments)
    return full_text, segments, "processed", False


def _process_document_bytes(
    data: bytes,
) -> tuple[str, str, list[dict[str, Any]], str, bool, str]:
    detected = detect_document_format(data)
    if detected == "unknown":
        return "unknown", "", [], "rejected", False, "Unsupported or invalid file signature."

    try:
        if detected == "docx":
            text, segments, status = extract_docx_segments(data)
            return detected, text, segments, status, False, ""
        text, segments, status, ocr_required = extract_pdf_segments(data)
        err = (
            "PDF is encrypted and cannot be processed automatically."
            if status == "encrypted"
            else ("Scanned PDF requires OCR or manual review." if ocr_required else "")
        )
        return detected, text, segments, status, ocr_required, err
    except DocumentValidationError as exc:
        return detected, "", [], "failed", False, str(exc)


def _allowed_source_hosts(db: Session) -> set[str]:
    hosts: set[str] = set()
    for url in db.scalars(select(SchemeSource.source_url)).all():
        host = urlparse(url).hostname
        if host:
            hosts.add(host.lower().rstrip("."))
    return hosts


def download_and_process_document(
    db: Session,
    discovery_id: int,
    document_url: str | None = None,
    fetcher: Callable[[str, float, int, set[str] | None], tuple[bytes, str, str]] | None = None,
    storage_dir: Path | None = None,
) -> OfficialDocument:
    discovery = db.get(SchemeDiscovery, discovery_id)
    if discovery is None:
        raise LookupError(f"SchemeDiscovery with id={discovery_id} not found.")

    target_url = (document_url or discovery.source_url).strip()
    allowed_hosts = _allowed_source_hosts(db)
    validated_url = validate_official_document_url(target_url, allowed_hosts=allowed_hosts)

    http_fetcher = fetcher or default_document_fetcher
    raw_bytes, content_type, final_url = http_fetcher(
        validated_url,
        _download_timeout_seconds(),
        _max_download_bytes(),
        allowed_hosts,
    )
    if len(raw_bytes) > _max_download_bytes():
        raise DocumentValidationError("Downloaded document exceeds configured size limit.")

    checksum = hashlib.sha256(raw_bytes).hexdigest()
    now = datetime.now(timezone.utc)

    existing_same_hash = db.scalar(
        select(OfficialDocument).where(OfficialDocument.sha256_checksum == checksum)
    )
    if existing_same_hash is not None and existing_same_hash.discovery_id == discovery.id:
        return existing_same_hash

    if existing_same_hash is not None:
        detected = existing_same_hash.detected_format
        extracted_text = existing_same_hash.extracted_text
        segments = existing_same_hash.structured_segments
        proc_status = existing_same_hash.processing_status
        ocr_required = existing_same_hash.ocr_required
        err_msg = existing_same_hash.error_message
        stored_filename = existing_same_hash.stored_filename
        storage_path_str = existing_same_hash.storage_path
    else:
        detected, extracted_text, segments, proc_status, ocr_required, err_msg = (
            _process_document_bytes(raw_bytes)
        )
        if detected == "unknown":
            raise DocumentValidationError("Rejected file: unsupported content signature (only PDF/DOCX allowed).")

        target_dir = storage_dir or DOCS_STORAGE_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        stored_filename = f"{uuid4().hex}.{detected}"
        file_path = target_dir / stored_filename
        file_path.write_bytes(raw_bytes)
        storage_path_str = str(file_path)

    doc = OfficialDocument(
        discovery_id=discovery.id,
        source_url=final_url[:500],
        stored_filename=stored_filename,
        storage_path=storage_path_str,
        detected_format=detected,
        content_type=content_type[:120],
        file_size_bytes=len(raw_bytes),
        sha256_checksum=checksum,
        processing_status=proc_status,
        ocr_required=ocr_required,
        extracted_text=extracted_text,
        structured_segments=segments,
        error_message=err_msg,
        downloaded_at=now,
        processed_at=now,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def list_candidate_documents(db: Session, discovery_id: int) -> list[OfficialDocument]:
    discovery = db.get(SchemeDiscovery, discovery_id)
    if discovery is None:
        raise LookupError(f"SchemeDiscovery with id={discovery_id} not found.")
    stmt = (
        select(OfficialDocument)
        .where(OfficialDocument.discovery_id == discovery_id)
        .order_by(OfficialDocument.downloaded_at.desc(), OfficialDocument.id.desc())
    )
    return list(db.scalars(stmt).all())


def get_official_document(db: Session, document_id: int) -> OfficialDocument:
    doc = db.get(OfficialDocument, document_id)
    if doc is None:
        raise LookupError(f"OfficialDocument with id={document_id} not found.")
    return doc


def retry_document_processing(db: Session, document_id: int) -> OfficialDocument:
    doc = get_official_document(db, document_id)
    file_path = Path(doc.storage_path)
    if not file_path.is_file():
        raise LookupError(f"Stored document file not found for document_id={document_id}.")

    raw_bytes = file_path.read_bytes()
    detected, extracted_text, segments, proc_status, ocr_required, err_msg = (
        _process_document_bytes(raw_bytes)
    )
    now = datetime.now(timezone.utc)
    doc.detected_format = detected
    doc.extracted_text = extracted_text
    doc.structured_segments = segments
    doc.processing_status = proc_status
    doc.ocr_required = ocr_required
    doc.error_message = err_msg
    doc.processed_at = now
    doc.updated_at = now
    db.commit()
    db.refresh(doc)
    return doc
