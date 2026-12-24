from datetime import date
from decimal import Decimal

import pytest

from app.extraction.normalize import (
    NumberStyle,
    find_amounts,
    find_currency,
    name_key,
    number_key,
    parse_amount,
    parse_date,
)


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("1,234.50", "1234.50"),
        ("1.234,50", "1234.50"),
        ("1 234,50", "1234.50"),
        ("12,34,567.00", "1234567.00"),  # Indian grouping
        ("$99", "99"),
        ("BDT 1,500.00", "1500.00"),
        ("(45.00)", "-45.00"),
        ("45.00-", "-45.00"),
        ("0.0450", "0.0450"),
        ("1,234", "1234"),
    ],
)
def test_amounts_in_common_formats(printed: str, expected: str) -> None:
    assert parse_amount(printed) == Decimal(expected)


@pytest.mark.parametrize("printed", ["", "abc", "12 boxes", "--", "15%", "§57.28"])
def test_text_that_is_not_an_amount(printed: str) -> None:
    assert parse_amount(printed) is None


def test_three_digits_after_a_separator_depend_on_the_document() -> None:
    assert parse_amount("1.234", NumberStyle(decimal_comma=True)) == Decimal("1234")
    assert parse_amount("1.234", NumberStyle(decimal_comma=False)) == Decimal("1.234")


@pytest.mark.parametrize("line", ["VAT (8.25%)", "Tax 20 %", "VAT 7.5%"])
def test_a_tax_rate_is_never_read_as_an_amount(line: str) -> None:
    assert find_amounts(line, NumberStyle()) == []


def test_a_damaged_amount_is_not_cut_into_a_smaller_one() -> None:
    assert find_amounts("Net total £92;908.00", NumberStyle()) == []


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("2026-03-14", date(2026, 3, 14)),
        ("14.03.2026", date(2026, 3, 14)),
        ("14 March 2026", date(2026, 3, 14)),
        ("March 14, 2026", date(2026, 3, 14)),
        ("14th Mar 26", date(2026, 3, 14)),
        ("03/14/2026", date(2026, 3, 14)),
    ],
)
def test_dates_in_common_formats(printed: str, expected: date) -> None:
    parsed = parse_date(printed)
    assert parsed is not None
    assert parsed.value == expected
    assert not parsed.ambiguous


def test_a_date_with_two_readings_is_marked() -> None:
    day_first, month_first = parse_date("03/04/2026"), parse_date("03/04/2026", month_first=True)
    assert day_first.value == date(2026, 4, 3)
    assert month_first.value == date(2026, 3, 4)
    assert day_first.ambiguous and month_first.ambiguous


@pytest.mark.parametrize("printed", ["31.02.2026", "99/99/2026", "no date"])
def test_impossible_dates_are_not_guessed(printed: str) -> None:
    assert parse_date(printed) is None


def test_currency_code_is_preferred_over_a_shared_symbol() -> None:
    assert find_currency("Total $10.00 CAD")[0] == "CAD"
    code, confidence, _ = find_currency("Total $10.00")
    assert code == "USD" and confidence < 0.8  # Several countries use the dollar sign.
    assert find_currency("Total 10.00") is None


def test_keys_ignore_formatting() -> None:
    assert number_key("INV-0042") == number_key("inv 0042")
    assert number_key("SI/26/88") == number_key("S1/26/88")
    assert name_key("Acme Trading Ltd.") == name_key("ACME TRADING LIMITED")
