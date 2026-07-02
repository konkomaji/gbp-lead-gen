import csv

from openpyxl import load_workbook

from gbpleadgen.db.models import Business
from gbpleadgen.export.csv_export import EXPORT_COLUMNS, export_businesses_csv
from gbpleadgen.export.xlsx_export import COLUMNS, export_businesses_xlsx


def _sample_business(**overrides) -> Business:
    defaults = dict(
        workspace_id="ws1",
        place_id="cid1",
        name="Bhojohori Manna",
        category_raw="Bengali restaurant",
        business_size="large",
        is_chain=True,
        phone_raw="+91 98300 12345",
        website="https://example.com",
        rating=4.3,
        review_count=2847,
        claimed=None,
        verified=None,
        photo_count=12,
        address_raw="88, Rashbehari Avenue, Kolkata",
        address_pin_code="700029",
        address_district="Kolkata",
        address_city="Gariahat",
        address_state="West Bengal",
    )
    defaults.update(overrides)
    return Business(**defaults)


def test_export_businesses_csv(tmp_path):
    out = tmp_path / "leads.csv"
    export_businesses_csv([_sample_business()], out)

    assert out.exists()
    with out.open(encoding="utf-8") as f:
        rows = list(csv.reader(f))

    assert rows[0] == EXPORT_COLUMNS
    assert rows[1][0] == "Bhojohori Manna"
    assert rows[1][3] == "yes"  # is_chain


def test_export_businesses_csv_empty_list_still_writes_header(tmp_path):
    out = tmp_path / "empty.csv"
    export_businesses_csv([], out)
    with out.open(encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows == [EXPORT_COLUMNS]


def test_export_businesses_xlsx(tmp_path):
    out = tmp_path / "leads.xlsx"
    result_path = export_businesses_xlsx([_sample_business()], out)

    assert result_path == out
    assert out.exists()

    wb = load_workbook(out)
    assert "Leads" in wb.sheetnames
    assert "Summary" in wb.sheetnames

    ws = wb["Leads"]
    header = [ws.cell(row=1, column=i).value for i in range(1, len(COLUMNS) + 1)]
    assert header == [label for label, _attr, _width in COLUMNS]
    assert ws.cell(row=2, column=1).value == "Bhojohori Manna"

    summary_ws = wb["Summary"]
    assert summary_ws.cell(row=1, column=2).value == 1


def test_export_businesses_xlsx_creates_parent_dirs(tmp_path):
    out = tmp_path / "nested" / "dir" / "leads.xlsx"
    export_businesses_xlsx([_sample_business()], out)
    assert out.exists()
