"""Builds a minimal Weekly Oil Bulletin spreadsheet for tests."""

from datetime import date
import io
from xml.sax.saxutils import escape
import zipfile

PAGE_HTML = """<html><body>
<a href="/document/download/aaa_en?filename=Weekly%20Oil%20Bulletin%20Weekly%20prices%20without%20taxes%20-%202024-02-19.xlsx">without taxes</a>
<a href="/document/download/test_en?filename=Weekly%20Oil%20Bulletin%20Weekly%20prices%20with%20Taxes%20-%202026-09-21.xlsx">with taxes</a>
</body></html>"""
XLSX_URL = (
    "https://energy.ec.europa.eu/document/download/test_en"
    "?filename=Weekly%20Oil%20Bulletin%20Weekly%20prices%20with%20Taxes%20-%202026-09-21.xlsx"
)


def _cell(ref: str, value: object) -> str:
    if isinstance(value, str):
        return f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
    return f'<c r="{ref}"><v>{value}</v></c>'


def bulletin_xlsx(day: date | int, diesel: float = 1958.4643, country: str = "Sweden") -> bytes:
    """A sheet laid out like the real one: headers, a date/unit row, one row per country."""
    rows = [
        ["in EUR", "Euro-super 95  (I)", "Gas oil automobile Automotive gas oil Dieselkraftstoff (I)"],
        [day.isoformat() if isinstance(day, date) else str(day), "1000 l", "1000 l"],
        ["Austria", 1635, 1910],
        [country, 1613.16, diesel],
    ]
    xml_rows = "".join(
        f'<row r="{i}">' + "".join(_cell(f"{'ABC'[j]}{i}", v) for j, v in enumerate(row)) + "</row>"
        for i, row in enumerate(rows, start=1)
    )
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{xml_rows}</sheetData></worksheet>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()
