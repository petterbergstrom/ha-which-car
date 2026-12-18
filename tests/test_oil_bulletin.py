"""Weekly Oil Bulletin parsing, without Home Assistant."""

from datetime import date
from pathlib import Path

import pytest

from custom_components.which_car.oil_bulletin import BulletinError, find_xlsx_link, parse_diesel

from .bulletin import PAGE_HTML, XLSX_URL, bulletin_xlsx

FIXTURE = Path(__file__).parent / "fixtures" / "oil_bulletin_2026-12-14.xlsx"


def test_parse_real_bulletin() -> None:
    day, eur = parse_diesel(FIXTURE.read_bytes())
    assert day == date(2026, 12, 14)
    assert eur == pytest.approx(1.9585, abs=1e-4)


def test_parse_other_country() -> None:
    _, eur = parse_diesel(FIXTURE.read_bytes(), "Germany")
    assert eur == pytest.approx(2.080)


def test_parse_generated_bulletin_with_excel_date() -> None:
    data = bulletin_xlsx(date(2026, 12, 14), 1800)
    assert parse_diesel(data) == (date(2026, 12, 14), 1.8)
    # Dates may also come as Excel serial day numbers.
    assert parse_diesel(bulletin_xlsx(46370))[0] == date(2026, 12, 14)


def test_find_link_skips_prices_without_taxes() -> None:
    assert find_xlsx_link(PAGE_HTML, "https://energy.ec.europa.eu/data-and-analysis/x") == XLSX_URL
    assert find_xlsx_link("<html>nothing here</html>", "https://example.com/") is None


@pytest.mark.parametrize(
    "data",
    [
        b"<html>not a spreadsheet</html>",
        bulletin_xlsx(date(2026, 12, 14), 99999),  # implausible price
        bulletin_xlsx(date(2026, 12, 14), country="Norway"),
    ],
)
def test_parse_errors(data: bytes) -> None:
    with pytest.raises(BulletinError):
        parse_diesel(data)
