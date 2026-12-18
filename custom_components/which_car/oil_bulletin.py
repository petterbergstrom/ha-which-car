"""Reads the European Commission Weekly Oil Bulletin. No Home Assistant imports."""

from __future__ import annotations

from datetime import date, timedelta
import io
import re
from urllib.parse import urljoin
import xml.etree.ElementTree as ET
import zipfile

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
# The "Weekly prices with Taxes" file. Its link carries an old date in the file
# name but the content is replaced every week.
_LINK = re.compile(
    r'href="([^"]*prices(?:%20|\+|\s|_)with(?:%20|\+|\s|_)taxes[^"]*\.xlsx)"', re.IGNORECASE
)
_MAX_XML = 5_000_000


class BulletinError(ValueError):
    """The bulletin could not be read."""


def find_xlsx_link(html: str, base_url: str) -> str | None:
    """Absolute URL of the latest "prices with taxes" spreadsheet on the bulletin page."""
    match = _LINK.search(html)
    return urljoin(base_url, match.group(1).replace("&amp;", "&")) if match else None


def _col(ref: str) -> str:
    return "".join(ch for ch in ref if ch.isalpha())


def _rows(data: bytes) -> list[dict[str, str]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        names = zf.namelist()
        sheets = sorted(n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        if not sheets:
            raise BulletinError("no worksheet in the file")
        sheet = "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in sheets else sheets[0]
        for name in (sheet, "xl/sharedStrings.xml"):
            if name in names and zf.getinfo(name).file_size > _MAX_XML:
                raise BulletinError(f"{name} is unexpectedly large")
        strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).iter(f"{_NS}si"):
                strings.append("".join(t.text or "" for t in si.iter(f"{_NS}t")))
        root = ET.fromstring(zf.read(sheet))
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as err:
        raise BulletinError(f"not a readable spreadsheet: {err}") from err

    rows: list[dict[str, str]] = []
    for row in root.iter(f"{_NS}row"):
        cells: dict[str, str] = {}
        for cell in row.iter(f"{_NS}c"):
            kind = cell.get("t")
            if kind == "inlineStr":
                value = "".join(t.text or "" for t in cell.iter(f"{_NS}t"))
            else:
                v = cell.find(f"{_NS}v")
                if v is None or v.text is None:
                    continue
                value = strings[int(v.text)] if kind == "s" else v.text
            cells[_col(cell.get("r", ""))] = value.strip()
        rows.append(cells)
    return rows


def _as_date(value: str) -> date:
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        pass
    try:  # Excel serial day number
        return date(1899, 12, 30) + timedelta(days=int(float(value)))
    except ValueError as err:
        raise BulletinError(f"unrecognised bulletin date {value!r}") from err


def parse_diesel(data: bytes, country: str = "Sweden") -> tuple[date, float]:
    """Bulletin date and the country's diesel pump price incl. taxes, in EUR/L."""
    rows = _rows(data)
    if len(rows) < 3:
        raise BulletinError("the sheet is empty")
    diesel_col = next((c for c, v in rows[0].items() if "diesel" in v.lower()), None)
    if diesel_col is None:
        raise BulletinError("no diesel column")
    day = _as_date(rows[1].get("A", ""))
    unit = rows[1].get(diesel_col, "").replace(" ", "").lower()
    per = 1000.0 if unit.startswith("1000") else 1.0
    for row in rows[2:]:
        if row.get("A", "").lower() == country.lower():
            try:
                price = float(row[diesel_col]) / per
            except (KeyError, ValueError) as err:
                raise BulletinError(f"no diesel price for {country}") from err
            if not 0.3 < price < 5:
                raise BulletinError(f"implausible diesel price {price} EUR/L")
            return day, price
    raise BulletinError(f"{country} is not in the bulletin")
