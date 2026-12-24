"""Convert printed text into dates, amounts, currencies and comparable names."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from dateutil import parser as date_parser

CURRENCY_CODES = frozenset(
    "AED AUD BDT BHD BRL CAD CHF CNY CZK DKK EGP EUR GBP HKD HUF IDR ILS INR JPY KRW KWD LKR MXN MYR "
    "NGN NOK NPR NZD OMR PHP PKR PLN QAR RON RUB SAR SEK SGD THB TRY TWD UAH USD VND ZAR".split()
)
# The second value is lower when several countries share the same symbol.
CURRENCY_SYMBOLS = {
    "€": ("EUR", 0.95),
    "£": ("GBP", 0.95),
    "₹": ("INR", 0.95),
    "৳": ("BDT", 0.95),
    "Tk": ("BDT", 0.9),
    "Rs": ("INR", 0.65),
    "¥": ("JPY", 0.65),
    "kr": ("NOK", 0.6),
    "$": ("USD", 0.7),
}
_SYMBOL = re.compile(r"[€£₹৳¥$]|\b(?:Tk|Rs|kr)\b", re.IGNORECASE)
_CODE = re.compile(rf"\b(?:{'|'.join(sorted(CURRENCY_CODES))})\b")

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DATE_PATTERN = re.compile(
    rf"""\b(?:
        \d{{4}}\s?[-/.]\s?\d{{1,2}}\s?[-/.]\s?\d{{1,2}}
      | \d{{1,2}}\s?[-/.]\s?\d{{1,2}}\s?[-/.]\s?(?:\d{{4}}|\d{{2}})
      | \d{{1,2}}(?:st|nd|rd|th)?[\s\-/.]*{_MONTH}[\s\-/.,']*(?:\d{{4}}|\d{{2}})
      | {_MONTH}[\s.\-]*\d{{1,2}}(?:st|nd|rd|th)?[\s,.\-]+\d{{4}}
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)
_NUMERIC_DATE = re.compile(r"(\d{1,2})\s?([-/.])\s?(\d{1,2})\s?[-/.]\s?(\d{4}|\d{2})")


@dataclass(frozen=True, slots=True)
class NumberStyle:
    """How a document writes numbers: 1,234.50 or 1.234,50 or 1 234,50."""

    decimal_comma: bool = False
    space_groups: bool = False

    @classmethod
    def detect(cls, text: str) -> "NumberStyle":
        space_groups = bool(re.search(r"(?<![\d.,])\d{1,3}(?: \d{3})+,\d{2}\b", text))
        comma = len(re.findall(r"\d,\d{2}(?![\d.,])", text))
        point = len(re.findall(r"\d\.\d{2}(?![\d.,])", text))
        return cls(decimal_comma=comma > point, space_groups=space_groups)

    @property
    def pattern(self) -> re.Pattern[str]:
        return _AMOUNT_WITH_SPACES if self.space_groups else _AMOUNT


def _amount_pattern(separators: str, group: str) -> re.Pattern[str]:
    """Match a whole number or nothing. The atomic groups stop "8.25%" from matching as "8"."""
    grouped = rf"\d{{1,3}}(?:[{separators}]{group}(?!\d))+"
    number = rf"(?>{grouped}|\d+)(?>(?:[.,]\d{{1,4}})?)"
    not_before = r"(?<![\w.,;:/])"
    not_after = r"(?![\w%])(?!\s?%|[;:]\d)"
    return re.compile(rf"{not_before}[-(]?\s?{number}\)?-?{not_after}")


_AMOUNT = _amount_pattern(",.'", r"\d{2,3}")
_AMOUNT_WITH_SPACES = _amount_pattern(" ,.'", r"\d{3}")


def parse_amount(text: str, style: NumberStyle | None = None) -> Decimal | None:
    """Parse a printed amount. Text that is not clearly a number returns None."""
    style = style or NumberStyle.detect(text)
    cleaned = _CODE.sub("", _SYMBOL.sub("", text)).strip(" .:")
    negative = cleaned.startswith(("-", "(", "−")) or cleaned.endswith(("-", ")"))
    cleaned = cleaned.strip("-−() ")
    if not re.fullmatch(r"\d[\d.,' ]*", cleaned):
        return None
    cleaned = cleaned.replace("'", "").replace(" ", "")

    last_comma, last_point = cleaned.rfind(","), cleaned.rfind(".")
    if last_comma >= 0 and last_point >= 0:
        decimal_mark = "," if last_comma > last_point else "."
    elif last_comma >= 0:
        decimal_mark = "," if _is_decimal_mark(cleaned, ",", style.decimal_comma) else ""
    elif last_point >= 0:
        decimal_mark = "." if _is_decimal_mark(cleaned, ".", not style.decimal_comma) else ""
    else:
        decimal_mark = ""

    if decimal_mark:
        whole, _, fraction = cleaned.rpartition(decimal_mark)
        cleaned = f"{re.sub(r'[.,]', '', whole)}.{fraction}"
    else:
        cleaned = re.sub(r"[.,]", "", cleaned)
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return -value if negative else value


def _is_decimal_mark(text: str, mark: str, usual: bool) -> bool:
    """Decide whether a lone separator marks decimals or thousands."""
    if text.count(mark) > 1:
        return False
    digits_after = len(text) - text.rfind(mark) - 1
    return usual if digits_after == 3 else True


def find_amounts(text: str, style: NumberStyle) -> list[Decimal]:
    amounts = (parse_amount(m.group(), style) for m in style.pattern.finditer(text))
    return [a for a in amounts if a is not None]


@dataclass(frozen=True, slots=True)
class ParsedDate:
    value: date
    ambiguous: bool
    text: str


def parse_date(text: str, month_first: bool = False) -> ParsedDate | None:
    """Find the first valid date. Dates such as 03/04/2026 are marked as ambiguous."""
    for match in DATE_PATTERN.finditer(text):
        printed = match.group()
        numeric = _NUMERIC_DATE.fullmatch(printed)
        ambiguous = False
        try:
            if numeric:
                first, separator, second, year = numeric.groups()
                a, b = int(first), int(second)
                year_number = int(year) + (2000 if len(year) == 2 else 0)
                ambiguous = a <= 12 and b <= 12 and a != b and separator != "."
                us_order = b > 12 or (ambiguous and month_first)
                day, month = (b, a) if us_order else (a, b)
                value = date(year_number, month, day)
            else:
                value = date_parser.parse(re.sub(r"\s*([-/.])\s*", r"\1", printed)).date()
        except (ValueError, OverflowError):
            continue
        if 1990 <= value.year <= 2100:
            return ParsedDate(value, ambiguous, printed)
    return None


def find_currency(text: str) -> tuple[str, float, str] | None:
    """Return the currency code, a confidence, and the text it was read from."""
    codes = _CODE.findall(text)
    if codes:
        code = max(set(codes), key=codes.count)
        return code, 0.95 if len(set(codes)) == 1 else 0.7, code
    symbols = _SYMBOL.findall(text)
    if symbols:
        symbol = max(set(symbols), key=symbols.count)
        known = {name.lower(): value for name, value in CURRENCY_SYMBOLS.items()}
        code, confidence = known[symbol.lower()]
        return code, confidence, symbol
    return None


def number_key(number: str | None) -> str:
    """Reduce an invoice number to a form that survives spacing and common OCR mix-ups."""
    key = re.sub(r"[^A-Z0-9]", "", (number or "").upper())
    return key.translate(str.maketrans("OIL", "011")).lstrip("0")


_SUFFIXES = re.compile(
    r"\b(ltd|limited|inc|incorporated|llc|llp|plc|gmbh|ag|as|sa|bv|co|corp|corporation|pvt|private)\b"
)


def name_key(name: str | None) -> str:
    """Reduce a company name to a form that ignores case, punctuation and legal suffixes."""
    words = re.sub(r"[^\w\s]", " ", (name or "").casefold())
    return " ".join(_SUFFIXES.sub(" ", words).split())
