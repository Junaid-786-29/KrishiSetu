import csv
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
CELL_REF_RE = re.compile(r"^([A-Z]+)\d+$")


class DatasetParseError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedDataset:
    filename: str
    file_format: str
    headers: list[str]
    rows: list[dict[str, Any]]


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _parse_csv_bytes(raw_bytes: bytes, filename: str) -> ParsedDataset:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DatasetParseError(f"CSV file must be UTF-8 encoded: {exc}") from exc

    reader = csv.reader(StringIO(text))
    all_rows = list(reader)
    if not all_rows:
        raise DatasetParseError("CSV file is empty.")

    headers = [str(h).strip() for h in all_rows[0]]
    if not any(headers):
        raise DatasetParseError("CSV header row is empty.")

    records: list[dict[str, Any]] = []
    for raw_row in all_rows[1:]:
        if not any(str(cell).strip() for cell in raw_row):
            continue
        padded = list(raw_row) + [""] * max(0, len(headers) - len(raw_row))
        row_dict = {
            headers[i]: (padded[i].strip() if isinstance(padded[i], str) else padded[i])
            for i in range(len(headers))
            if headers[i]
        }
        records.append(row_dict)

    return ParsedDataset(
        filename=filename,
        file_format="csv",
        headers=[h for h in headers if h],
        rows=records,
    )


def _read_xlsx_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    strings: list[str] = []
    for si in root.findall(f"{{{XLSX_NS}}}si"):
        parts = [node.text or "" for node in si.iter(f"{{{XLSX_NS}}}t")]
        strings.append("".join(parts))
    return strings


def _extract_xlsx_cell_value(cell: ET.Element, shared_strings: list[str]) -> str:
    cell_type = cell.attrib.get("t", "")
    if cell_type == "inlineStr":
        parts = [node.text or "" for node in cell.iter(f"{{{XLSX_NS}}}t")]
        return "".join(parts).strip()

    val_node = cell.find(f"{{{XLSX_NS}}}v")
    if val_node is None or val_node.text is None:
        return ""
    raw_val = val_node.text.strip()
    if cell_type == "s":
        idx = int(raw_val)
        return shared_strings[idx].strip() if 0 <= idx < len(shared_strings) else ""
    if cell_type == "b":
        return "True" if raw_val == "1" else "False"
    return raw_val


def _parse_xlsx_bytes(raw_bytes: bytes, filename: str) -> ParsedDataset:
    if not raw_bytes.startswith(b"PK\x03\x04"):
        raise DatasetParseError("Invalid XLSX file signature.")
    try:
        with zipfile.ZipFile(BytesIO(raw_bytes)) as zf:
            sheet_name = "xl/worksheets/sheet1.xml"
            if sheet_name not in zf.namelist():
                candidates = sorted(
                    n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
                )
                if not candidates:
                    raise DatasetParseError("XLSX archive contains no worksheet XML.")
                sheet_name = candidates[0]

            shared_strings = _read_xlsx_shared_strings(zf)
            sheet_root = ET.fromstring(zf.read(sheet_name))
            sheet_data = sheet_root.find(f"{{{XLSX_NS}}}sheetData")
            if sheet_data is None:
                raise DatasetParseError("XLSX worksheet has no sheetData.")

            matrix: list[list[str]] = []
            for row_el in sheet_data.findall(f"{{{XLSX_NS}}}row"):
                row_vals: dict[int, str] = {}
                max_col = -1
                for cell in row_el.findall(f"{{{XLSX_NS}}}c"):
                    ref = cell.attrib.get("r", "")
                    match = CELL_REF_RE.match(ref)
                    if match:
                        col_idx = _col_letters_to_index(match.group(1))
                    else:
                        col_idx = max_col + 1
                    max_col = max(max_col, col_idx)
                    row_vals[col_idx] = _extract_xlsx_cell_value(cell, shared_strings)
                if max_col >= 0:
                    matrix.append([row_vals.get(i, "") for i in range(max_col + 1)])
    except (zipfile.BadZipFile, ET.ParseError, KeyError, ValueError) as exc:
        if isinstance(exc, DatasetParseError):
            raise
        raise DatasetParseError(f"Failed to parse XLSX file: {exc}") from exc

    if not matrix:
        raise DatasetParseError("XLSX file is empty.")

    headers = [str(h).strip() for h in matrix[0]]
    if not any(headers):
        raise DatasetParseError("XLSX header row is empty.")

    records: list[dict[str, Any]] = []
    for raw_row in matrix[1:]:
        if not any(str(cell).strip() for cell in raw_row):
            continue
        padded = list(raw_row) + [""] * max(0, len(headers) - len(raw_row))
        records.append(
            {headers[i]: padded[i] for i in range(len(headers)) if headers[i]}
        )

    return ParsedDataset(
        filename=filename,
        file_format="xlsx",
        headers=[h for h in headers if h],
        rows=records,
    )


def parse_dataset_bytes(raw_bytes: bytes, filename: str) -> ParsedDataset:
    ext = Path(filename).suffix.lower()
    if ext == ".csv":
        return _parse_csv_bytes(raw_bytes, filename)
    if ext == ".xlsx":
        return _parse_xlsx_bytes(raw_bytes, filename)
    raise DatasetParseError(f"Unsupported dataset format {ext!r}. Only .csv and .xlsx are supported.")


def parse_dataset_file(file_path: str | Path) -> ParsedDataset:
    path = Path(file_path)
    if not path.is_file():
        raise DatasetParseError(f"Dataset file not found: {path}")
    return parse_dataset_bytes(path.read_bytes(), path.name)
