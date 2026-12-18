from io import BytesIO
from pathlib import Path
import unittest
import zipfile

from app.services.dataset_mapping import (
    validate_and_map_fruits_rows,
    validate_and_map_kdca_rows,
)
from app.services.dataset_parser import (
    DatasetParseError,
    parse_dataset_bytes,
    parse_dataset_file,
)


def _build_minimal_xlsx(rows: list[list[str]]) -> bytes:
    shared_strings: list[str] = []
    ss_index: dict[str, int] = {}

    def _get_ss_idx(val: str) -> int:
        if val not in ss_index:
            ss_index[val] = len(shared_strings)
            shared_strings.append(val)
        return ss_index[val]

    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    row_xml_parts: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml: list[str] = []
        for c_idx, cell_val in enumerate(row):
            col_letter = chr(ord("A") + c_idx)
            idx = _get_ss_idx(str(cell_val))
            cells_xml.append(f'<c r="{col_letter}{r_idx}" t="s"><v>{idx}</v></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    ss_items = "".join(f"<si><t>{s}</t></si>" for s in shared_strings)
    shared_xml = f'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="{ns}">{ss_items}</sst>'
    sheet_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<worksheet xmlns="{ns}"><sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", shared_xml.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml.encode("utf-8"))
    return buf.getvalue()


class TestDatasetParserAndMapping(unittest.TestCase):
    def test_valid_fruits_csv_and_xlsx_mapping(self) -> None:
        headers = [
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
        ]
        row1 = [
            "FRUITS-SYN-000001",
            "Synthetic Farmer One",
            "35",
            "Female",
            "SC",
            "SYNTH-MOB-000001",
            "False",
            "Karnataka",
            "Ballari",
            "Ballari-Taluk-01",
            "Ballari-Village-01",
            "583101",
            "3.25",
            "Owner-cultivator",
            "Partially owned",
            "True",
            "Active",
            "2025-01-10",
            "SYNTHETIC_FRUITS_DEMO",
            "True",
        ]
        csv_bytes = (",".join(headers) + "\n" + ",".join(row1) + "\n").encode("utf-8")
        parsed_csv = parse_dataset_bytes(csv_bytes, "fruits_sample.csv")
        res_csv = validate_and_map_fruits_rows(parsed_csv)

        self.assertEqual(res_csv.valid_count, 1)
        self.assertEqual(res_csv.invalid_count, 0)
        rec = res_csv.mapped_fruits_records[0]
        self.assertEqual(rec.farmer_fields["fruits_id_number"], "FRUITS-SYN-000001")
        self.assertEqual(rec.farmer_fields["gender"], "female")
        self.assertEqual(rec.farmer_fields["cultivation_role"], "owner_cultivator")
        self.assertIsNone(rec.farmer_fields["phone"])
        self.assertIsNone(rec.farmer_fields["land_ownership_verified"])
        self.assertEqual(rec.unresolved_fields["land_ownership_status"], "Partially owned")
        self.assertTrue(rec.farmer_fields["is_synthetic"])

        xlsx_bytes = _build_minimal_xlsx([headers, row1])
        parsed_xlsx = parse_dataset_bytes(xlsx_bytes, "fruits_sample.xlsx")
        res_xlsx = validate_and_map_fruits_rows(parsed_xlsx)
        self.assertEqual(res_xlsx.valid_count, 1)
        self.assertEqual(res_xlsx.mapped_fruits_records[0].fruits_id, "FRUITS-SYN-000001")

    def test_missing_columns_invalid_values_and_duplicate_fruits_ids(self) -> None:
        bad_csv = b"fruits_id,farmer_name\nFRUITS-1,Test\n"
        parsed_missing = parse_dataset_bytes(bad_csv, "missing.csv")
        res_missing = validate_and_map_fruits_rows(parsed_missing)
        self.assertEqual(res_missing.valid_count, 0)
        self.assertEqual(set(res_missing.missing_required_columns), {"state", "district"})

        csv_rows = (
            "fruits_id,farmer_name,age_years,pin_code,state,district\n"
            "FRUITS-1,Valid Farmer,30,560001,Karnataka,Mandya\n"
            "FRUITS-1,Duplicate Farmer,31,560002,Karnataka,Mandya\n"
            "FRUITS-2,Underage Farmer,12,560003,Karnataka,Mandya\n"
            "FRUITS-3,Bad Pin Farmer,40,012345,Karnataka,Mandya\n"
        ).encode("utf-8")
        res = validate_and_map_fruits_rows(parse_dataset_bytes(csv_rows, "validation.csv"))
        self.assertEqual(res.valid_count, 1)
        self.assertEqual(res.invalid_count, 3)
        codes = [issue.error_code for issue in res.issues]
        self.assertEqual(codes, ["duplicate_fruits_id", "invalid_value", "invalid_pin_code"])

    def test_kdca_multiple_records_missing_fruits_ref_and_duplicates(self) -> None:
        kdca_csv = (
            "kdca_record_id,fruits_id,crop_year,season,crop_name,cultivated_area_acres,irrigation_type,sowing_month,is_synthetic\n"
            "KDCA-1,FRUITS-SYN-1,2025-26,Kharif,Paddy,2.5,Rainfed,6,True\n"
            "KDCA-2,FRUITS-SYN-1,2025-26,Rabi,Ragi,1.5,Mixed,11,True\n"
            "KDCA-2,FRUITS-SYN-1,2025-26,Rabi,Ragi,1.5,Mixed,11,True\n"
            "KDCA-3,FRUITS-MISSING,2025-26,Summer,Maize,1.0,Borewell,3,True\n"
            "KDCA-4,FRUITS-SYN-1,2025-26,InvalidSeason,Maize,1.0,Borewell,13,True\n"
        ).encode("utf-8")
        parsed = parse_dataset_bytes(kdca_csv, "kdca.csv")
        res = validate_and_map_kdca_rows(parsed, known_fruits_ids={"FRUITS-SYN-1"})
        self.assertEqual(res.valid_count, 2)
        self.assertEqual(res.invalid_count, 3)
        self.assertEqual(
            [r.kdca_record_id for r in res.mapped_kdca_records],
            ["KDCA-1", "KDCA-2"],
        )
        self.assertEqual(res.mapped_kdca_records[0].farmer_irrigation_hint, "Rainfed")
        self.assertIsNone(res.mapped_kdca_records[1].farmer_irrigation_hint)
        self.assertEqual(res.mapped_kdca_records[1].unresolved_fields["irrigation_type"], "Mixed")
        self.assertEqual(
            [i.error_code for i in res.issues],
            ["duplicate_kdca_record_id", "missing_fruits_reference", "invalid_season"],
        )

    def test_unsupported_format_raises(self) -> None:
        with self.assertRaises(DatasetParseError):
            parse_dataset_bytes(b"{}", "bad.json")

    def test_real_synthetic_dataset_headers_if_present(self) -> None:
        fruits_path = Path("data/synthetic_datasets/fruits_farmers.csv")
        kdca_path = Path("data/synthetic_datasets/kdca_crop_records.csv")
        if fruits_path.is_file() and kdca_path.is_file():
            parsed_f = parse_dataset_file(fruits_path)
            parsed_k = parse_dataset_file(kdca_path)
            self.assertEqual(len(parsed_f.rows), 5000)
            self.assertEqual(len(parsed_k.rows), 10000)


if __name__ == "__main__":
    unittest.main()
