"""Rule-based extraction from layout-preserving text.

The rules read a page the way a person does: find a label, then look to its right or just
below it. They are fast, free and predictable, and every value comes straight from the page.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.extraction.normalize import (
    DATE_PATTERN,
    NumberStyle,
    find_amounts,
    find_currency,
    parse_amount,
    parse_date,
)
from app.extraction.schema import (
    MONEY_FIELDS,
    ExtractedInvoice,
    FieldValue,
    LineItem,
    Note,
)
from app.processing.types import PageContent, PageSource


def _label(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?:^|(?<=\s))(?:{pattern})(?![a-z])\s*[:#.\-]*\s*", re.IGNORECASE)


# Labels are listed from most to least specific, each with the confidence it earns.
NUMBER_LABELS = [
    (_label(r"(?:tax\s+)?invoice\s*(?:number|num|no|nr|id|\#)\b\.?"), 0.95),
    (_label(r"invoice\s*\#"), 0.95),
    (_label(r"inv\.?\s*(?:number|no|nr|\#)\.?"), 0.95),
    (_label(r"(?:bill|receipt|document|voucher)\s*(?:number|no|nr|id|\#)\.?"), 0.85),
    (_label(r"(?:our\s+)?(?:reference|ref)\.?(?:\s*(?:number|no))?\.?"), 0.6),
    (_label(r"(?:tax\s+)?invoice"), 0.6),
]
DATE_LABELS = [
    (_label(r"(?:invoice|bill|receipt|tax|document)\s*date"), 0.95),
    (_label(r"(?:date\s+of\s+issue|issue\s+date|date\s+issued|issued(?:\s+on)?)"), 0.95),
    (_label(r"tax\s+point(?:\s+date)?"), 0.9),
    (_label(r"dated?"), 0.85),
]
SUPPLIER_LABELS = [
    (_label(r"(?:supplier|vendor|seller)(?:\s+name)?"), 0.95),
    (_label(r"(?:sold|billed|issued|supplied)\s+by"), 0.95),
    (_label(r"from"), 0.9),
]
CUSTOMER_LABELS = [
    (_label(r"(?:bill(?:ed)?|invoiced?|sold|charge)\s*to"), 0.95),
    (_label(r"(?:customer|client|buyer)(?:\s+name)?"), 0.95),
]
MONEY_LABELS = {
    "subtotal": [
        (_label(r"sub[\s\-]*total(?:\s*\(.*?\))?"), 0.95),
        (_label(r"net\s+(?:amount|total|value)"), 0.9),
        (_label(r"(?:taxable\s+(?:amount|value)|total\s+(?:excl|before|ex)\b.*?(?:tax|vat|gst)?)"), 0.9),
    ],
    "discount": [(_label(r"(?:less\s+|trade\s+|total\s+)?(?:discount|rebate)"), 0.9)],
    "shipping": [(_label(r"(?:shipping|freight|delivery|carriage|postage)(?:\s+[a-z&]+){0,2}"), 0.9)],
    "tax": [
        (_label(r"total\s+(?:tax|vat|gst)"), 0.95),
        (_label(r"(?:[csi]gst|vat|gst|hst|sales\s+tax|tax(?:es)?(?:\s+amount)?|mwst|tva|iva|mva)"), 0.9),
    ],
    "total": [
        (_label(r"(?:grand|invoice)\s+total"), 0.95),
        (_label(r"total\s+(?:incl|due|payable|to\s+pay)\b\.?(?:\s+(?:tax|vat|gst))?"), 0.95),
        (_label(r"(?:total\s+amount|amount)(?:\s+(?:due|payable))"), 0.93),
        (_label(r"total(?:\s+amount)?"), 0.85),
        (_label(r"balance\s+due"), 0.8),
    ],
}  # fmt: skip

NOT_A_TOTAL = re.compile(
    r"total\s+(?:tax|vat|gst|discount|qty|quantity|items?|units?|excl|before|ex)\b|page\s+total"
    r"|carried\s+forward|brought\s+forward",
    re.IGNORECASE,
)
NOT_A_TAX = re.compile(
    r"tax\s+(?:invoice|date|point|id|no|reg)|(?:vat|gst|tax)\s*(?:reg|no\b|number|id|in\b|\#|code)",
    re.IGNORECASE,
)
OTHER_LABELS = re.compile(
    r"^(?:date|invoice|inv|bill|due|payment|terms|po\b|p\.o|order|purchase|phone|tel|fax|email|e-mail"
    r"|web|www|vat|gst|tax|total|sub|currency|page|account|ref|customer|client|ship|attn|attention"
    r"|qty|quantity|description|amount|bank|iban|swift|delivery|finance|accounts|billed|sold|from)\b",
    re.IGNORECASE,
)
TITLES = re.compile(
    r"^(?:tax\s+|commercial\s+|sales\s+|proforma\s+)?(?:invoice|receipt|bill|credit\s+note|statement)$"
    r"|^(?:original|copy|duplicate|paid)$|^page\s+\d+",
    re.IGNORECASE,
)
PAGE_MARKER = re.compile(r"\bpage\s*:?\s*(\d+)\s*(?:of|/)\s*(\d+)", re.IGNORECASE)
COMPANY = re.compile(
    r"\b(?:ltd|limited|inc|llc|llp|plc|gmbh|corp|company|co|as|ag|bv|group|services|trading|traders"
    r"|studio|works|mills|contractors|management|solutions|logistics|supplies)\b\.?",
    re.IGNORECASE,
)

COLUMNS = {
    "amount": re.compile(r"^(?:line\s+|net\s+|ext(?:ended)?\.?\s+)?(?:amount|total|value)\b", re.I),
    "unit_price": re.compile(r"^(?:unit\s*(?:price|cost|rate)|price|rate|cost)\b", re.I),
    "quantity": re.compile(r"^(?:qty|quantity|units|hours|hrs|pcs|nos)\b", re.I),
    "description": re.compile(
        r"^(?:item\s+)?(?:description|items?|products?|services?|particulars|details|goods|article)\b", re.I
    ),
    "code": re.compile(r"^(?:sku|code|item\s*(?:no|code|\#)|hsn|part|\#|no|sl|sr|line)(?:\s|$|\.)", re.I),
    "other": re.compile(r"^(?:tax|vat|gst|disc|uom|unit$)\b", re.I),
}  # fmt: skip
NUMERIC_COLUMNS = ("quantity", "unit_price", "amount")
TILL_ROW = re.compile(r"([\d.,]+)\s*(?:x|X|×|@)\s*([\d.,]+)")
MISREAD_LABEL = re.compile(r"\b[tl1|](?=nvoice\b)")
MISREAD_DIGITS = str.maketrans("§SOoIl|B", "55001118")


@dataclass(frozen=True, slots=True)
class Cell:
    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Line:
    page: int
    text: str
    cells: tuple[Cell, ...]


def to_lines(pages: Iterable[PageContent]) -> list[Line]:
    lines = []
    for page in pages:
        page_text = MISREAD_LABEL.sub("I", page.text) if page.source is PageSource.OCR else page.text
        for text in page_text.splitlines():
            cells = tuple(Cell(m.group(), m.start(), m.end()) for m in re.finditer(r"\S+(?: \S+)*", text))
            if cells:
                lines.append(Line(page.number, text, cells))
    return lines


def extract_with_rules(pages: list[PageContent]) -> ExtractedInvoice:
    """Read one invoice from the pages that belong to it."""
    lines = to_lines(pages)
    text = "\n".join(page.text for page in pages)
    style = NumberStyle.detect(text)
    result = ExtractedInvoice(pages[0].number, pages[-1].number)

    table = find_table(lines)
    result.line_items = _read_items(lines, table, style) if table else _items_by_arithmetic(lines, style)
    items_at = {id(line) for line in lines[table.index + 1 : table.end]} if table else set()
    outside = [line for line in lines if id(line) not in items_at]

    found: dict[str, FieldValue | None] = {
        "invoice_number": find_value(outside, NUMBER_LABELS, read_number),
        "currency": _read_currency(outside, text),
        "supplier_name": find_value(outside, SUPPLIER_LABELS, _read_name) or _name_from_header(lines),
        "customer_name": find_value(outside, CUSTOMER_LABELS, _read_name),
    }
    found.update(_read_money(outside, style))
    result.fields = {name: value for name, value in found.items() if value}
    _read_date(outside, result)

    _question_lookalikes(result, pages)
    quality = {page.number: page.confidence for page in pages}
    for value in result.fields.values():
        value.confidence *= 0.5 + 0.5 * quality.get(value.page or pages[0].number, 1.0)
    _reward_matching_totals(result)
    for value in result.fields.values():
        value.confidence = round(value.confidence, 3)
    return result


def _question_lookalikes(result: ExtractedInvoice, pages: list[PageContent]) -> None:
    """OCR confuses I with 1 and O with 0. "S1/26/88" may well be printed as "SI/26/88"."""
    number = result.fields.get("invoice_number")
    if number is None or not any(p.source is PageSource.OCR and p.number == number.page for p in pages):
        return
    for part in re.split(r"[^A-Za-z0-9]+", str(number.value)):
        mixed = not part.isdigit() and not part.isalpha()
        if mixed and (re.sub("[01]", "", part).isalpha() or re.sub("[OIlSB]", "", part).isdigit()):
            number.confidence = 0.5
            message = "Letters and digits that look alike, such as I and 1, may be mixed up in this scan."
            result.notes.append(Note("lookalike_characters", message, "invoice_number"))
            return


# --- Finding a value next to its label -------------------------------------------------------


def find_value(
    lines: list[Line],
    labels: list[tuple[re.Pattern[str], float]],
    read: Callable[[str], str | None],
) -> FieldValue | None:
    for pattern, confidence in labels:
        for index, line in enumerate(lines):
            for position, cell in enumerate(line.cells):
                # Weak labels such as "ref" must start the cell, or "Order ref." would match too.
                match = pattern.search(cell.text) if confidence > 0.8 else pattern.match(cell.text)
                if not match:
                    continue
                # Only a clear label may take its value from the line below.
                for text in _neighbours(lines, index, position, match, below=confidence > 0.8):
                    value = read(text)
                    if value:
                        evidence = f"{match.group().strip()} {text}".strip()[:200]
                        return FieldValue(value, confidence, "rules", line.page, evidence)
    return None


def _neighbours(
    lines: list[Line], index: int, position: int, match: re.Match[str], below: bool
) -> Iterable[str]:
    """Yield the places where a value usually sits: same cell, next cell, then below."""
    line = lines[index]
    cell = line.cells[position]
    yield cell.text[match.end() :]
    if position + 1 < len(line.cells):
        yield line.cells[position + 1].text
    for next_line in lines[index + 1 : index + 3] if below else ():
        if next_line.page != line.page:
            return
        for other in next_line.cells:
            if abs(other.start - cell.start) <= 5:
                yield other.text


def read_number(text: str) -> str | None:
    text = text.strip(" :#.")
    match = re.match(r"[A-Z0-9][A-Z0-9/\-_.]*", re.sub(r"^\$(?=[\dI])", "S", text), re.IGNORECASE)
    if not match or DATE_PATTERN.match(text):
        return None
    number = match.group().rstrip("._")
    if len(number) > 30 or not any(c.isdigit() for c in number) or number.endswith(("-", "/")):
        return None  # A trailing separator means that part of the number was not read.
    return number if len(number) >= 2 else None


def _read_name(text: str) -> str | None:
    name = text.strip(" :,-|")
    if len(re.findall(r"[^\W\d_]", name)) < 3 or len(name) > 100:
        return None
    if name.endswith(":") or OTHER_LABELS.match(name) or TITLES.match(name) or "@" in name:
        return None
    return name


def _name_from_header(lines: list[Line]) -> FieldValue | None:
    """Most invoices print the supplier at the top, often without a label."""
    first_page = [line for line in lines if line.page == lines[0].page][:8] if lines else []
    candidates = []
    for order, line in enumerate(first_page):
        if any(p.match(cell.text) for cell in line.cells for p, _ in CUSTOMER_LABELS):
            break
        for cell in line.cells:
            name = _read_name(cell.text)
            if name and sum(c.isdigit() for c in name) <= 2 and ":" not in name:
                candidates.append((not COMPANY.search(name), order, name, line.page))
    if not candidates:
        return None
    plain, _, name, page = min(candidates)
    return FieldValue(name, 0.65 if plain else 0.8, "rules", page, name)


def _read_date(lines: list[Line], result: ExtractedInvoice) -> None:
    month_first = result.get("currency") == "USD"
    found: dict[str, bool] = {}

    def read(text: str) -> str | None:
        parsed = parse_date(text[:40], month_first)
        if not parsed:
            return None
        found[parsed.value.isoformat()] = parsed.ambiguous
        return parsed.value.isoformat()

    skip = re.compile(r"\b(?:due|delivery|order|ship\w*|expiry|print\w*|period)\b", re.IGNORECASE)
    usable = [line for line in lines if not skip.search(line.text)]
    value = find_value(usable, DATE_LABELS, read) or find_value(lines, DATE_LABELS[:3], read)
    if value is None:
        everywhere = {p.value for line in usable if (p := parse_date(line.text, month_first))}
        if len(everywhere) != 1:
            return
        only = everywhere.pop()
        line = next(x for x in usable if (p := parse_date(x.text, month_first)) and p.value == only)
        parsed = parse_date(line.text, month_first)
        value = FieldValue(only.isoformat(), 0.6, "rules", line.page, parsed.text)
        found[only.isoformat()] = parsed.ambiguous

    iso = str(value.value)
    value.value = date.fromisoformat(iso)
    if found[iso]:
        value.confidence = 0.5
        order = "month first" if month_first else "day first"
        result.notes.append(
            Note(
                "ambiguous_date",
                f"The date can be read two ways. It was read {order}.",
                "invoice_date",
            )
        )
    result.fields["invoice_date"] = value


def _read_currency(lines: list[Line], text: str) -> FieldValue | None:
    label = _label(r"currency")
    labelled = find_value(lines, [(label, 0.98)], lambda t: (find_currency(t) or [None])[0])
    if labelled:
        return labelled
    found = find_currency(text)
    if not found:
        return None
    code, confidence, evidence = found
    return FieldValue(code, confidence, "rules", lines[0].page if lines else None, evidence)


# --- Totals ----------------------------------------------------------------------------------


def _read_money(lines: list[Line], style: NumberStyle) -> dict[str, FieldValue | None]:
    found = {}
    for name in MONEY_FIELDS:
        skip = {"total": NOT_A_TOTAL, "tax": NOT_A_TAX}.get(name)
        found[name] = find_amount(lines, MONEY_LABELS[name], style, skip, add_up=name == "tax")
    if found["discount"]:
        found["discount"].value = abs(found["discount"].value)
    return found


def find_amount(
    lines: list[Line],
    labels: list[tuple[re.Pattern[str], float]],
    style: NumberStyle,
    skip: re.Pattern[str] | None,
    add_up: bool,
) -> FieldValue | None:
    """Search from the bottom of the invoice, where the totals are."""
    for pattern, confidence in labels:
        matches: list[tuple[Decimal, Line, str]] = []
        for index in range(len(lines) - 1, -1, -1):
            line = lines[index]
            for position, cell in enumerate(line.cells):
                match = pattern.match(cell.text)
                if not match or (skip and skip.search(cell.text)):
                    continue
                amount = _amount_beside(lines, index, position, match.end(), style)
                if amount is not None:
                    matches.append((amount, line, cell.text[: match.end()].strip()))
        if not matches:
            continue
        amount, line, label = matches[0]
        if add_up and len(matches) > 1 and len({m[2].lower() for m in matches}) == len(matches):
            amount = sum((m[0] for m in matches), Decimal(0))  # For example CGST and SGST.
            label = " + ".join(m[2] for m in reversed(matches))
        return FieldValue(amount, confidence, "rules", line.page, f"{label} {amount}")
    return None


def _amount_beside(
    lines: list[Line], index: int, position: int, label_end: int, style: NumberStyle
) -> Decimal | None:
    line = lines[index]
    cell = line.cells[position]
    right = [cell.text[label_end:], *(c.text for c in line.cells[position + 1 :])]
    for text in right:
        if re.search(r"[A-Za-z]{4,}", text):  # Another label starts here.
            break
        amounts = find_amounts(text, style)
        if amounts:
            return amounts[-1]
    if len(line.cells) > 1 and index + 1 < len(lines):  # Labels in a row, values underneath.
        for below in lines[index + 1].cells:
            aligned = abs(below.end - cell.end) <= 4 or abs(below.start - cell.start) <= 4
            if aligned and (amount := parse_amount(below.text, style)) is not None:
                return amount
    return None


def _reward_matching_totals(result: ExtractedInvoice) -> None:
    """Amounts that add up confirm each other."""
    subtotal, tax, total = (result.get(name) for name in ("subtotal", "tax", "total"))
    if subtotal is None or tax is None or total is None:
        return
    expected = subtotal - (result.get("discount") or 0) + (result.get("shipping") or 0) + tax
    if abs(expected - total) <= Decimal("0.02"):
        for name in MONEY_FIELDS:
            if name in result.fields:
                result.fields[name].confidence = max(result.fields[name].confidence, 0.97)


# --- Line items ------------------------------------------------------------------------------


@dataclass(slots=True)
class Table:
    index: int
    end: int
    columns: dict[str, Cell]


def find_table(lines: list[Line]) -> Table | None:
    for index, line in enumerate(lines):
        columns = _match_columns(line)
        if columns:
            end = next((i for i in range(index + 1, len(lines)) if _is_summary(lines[i])), len(lines))
            return Table(index, end, columns)
    return None


def _match_columns(line: Line) -> dict[str, Cell] | None:
    columns: dict[str, Cell] = {}
    for cell in line.cells:
        for name, pattern in COLUMNS.items():
            if name not in columns and pattern.match(cell.text):
                columns[name] = cell
                break
    has_money = "amount" in columns or "unit_price" in columns
    has_text = "description" in columns or "quantity" in columns
    if len(columns) < 3 or not has_money or not has_text or re.search(r"\d", line.text):
        return None
    return columns


def _is_summary(line: Line) -> bool:
    groups = ("subtotal", "discount", "shipping", "tax", "total")
    first = line.cells[0].text
    if not any(p.match(first) for name in groups for p, _ in MONEY_LABELS[name]):
        return False
    numbers = [c for c in line.cells[1:] if re.search(r"\d", c.text)]
    return len(numbers) <= 1  # A product called "Freight charges" has quantity and price too.


def _read_items(lines: list[Line], table: Table, style: NumberStyle) -> list[LineItem]:
    items: list[LineItem] = []
    columns = table.columns
    last_row = -10
    for index in range(table.index + 1, table.end):
        line = lines[index]
        repeated = _match_columns(line)
        if repeated:
            columns = repeated
            continue
        item = _read_row(line, columns, style)
        if item.amount is None and item.unit_price is None:
            text = line.cells[0].text
            indented = abs(line.cells[0].start - columns.get("description", line.cells[0]).start) <= 6
            if items and index == last_row + 1 and indented and len(line.cells) == 1:
                items[-1].description = f"{items[-1].description or ''} {text}".strip()
                last_row = index
            continue
        items.append(item)
        last_row = index
    return items


def _read_row(line: Line, columns: dict[str, Cell], style: NumberStyle) -> LineItem:
    item = LineItem(page=line.page)
    words: list[str] = []
    unread: dict[str, str] = {}
    for cell in line.cells:
        name = min(columns, key=lambda n: _distance(cell, columns[n]))
        if name in NUMERIC_COLUMNS and getattr(item, name) is None:
            value = _read_column_value(cell.text, name, style)
            if value is not None:
                setattr(item, name, value)
                continue
            if " " not in cell.text and not re.fullmatch(r"[A-Za-z]{3,}", cell.text):
                unread[name] = cell.text  # Something is printed here, but it is not a number.
                continue
        if name not in ("code", "other") or not re.fullmatch(r"[\w%.\-/]+", cell.text):
            words.append(cell.text)
    item.description = " ".join(words) or None
    _repair_number(item, unread, style)
    _split_glued_quantity(item, style)
    return item


def _read_column_value(text: str, name: str, style: NumberStyle) -> Decimal | None:
    value = parse_amount(text.replace(" ", "") if style.space_groups else text, style)
    if value is None and name == "quantity" and re.match(r"\d", text):  # For example "12 hrs".
        amounts = find_amounts(text, style)
        value = amounts[0] if len(amounts) == 1 else None
    return value


def _repair_number(item: LineItem, unread: dict[str, str], style: NumberStyle) -> None:
    """Fix a misread digit, but only when quantity x price then equals the amount exactly."""
    if len(unread) != 1:
        return
    name, text = unread.popitem()
    value = parse_amount(text.translate(MISREAD_DIGITS), style)
    if value is None:
        return
    setattr(item, name, value)
    if not item.adds_up(Decimal("0.005")):
        setattr(item, name, None)


def _distance(cell: Cell, head: Cell) -> int:
    middle = abs((cell.start + cell.end) - (head.start + head.end)) // 2
    return min(abs(cell.start - head.start), abs(cell.end - head.end), middle)


def _split_glued_quantity(item: LineItem, style: NumberStyle) -> None:
    """OCR sometimes joins the quantity to the description. Accept it only if the sum works."""
    if item.quantity is not None or not item.description or None in (item.unit_price, item.amount):
        return
    match = re.search(r"\s(\S+)$", item.description)
    value = parse_amount(match.group(1), style) if match else None
    if value and abs(value * item.unit_price - item.amount) <= Decimal("0.02"):
        item.quantity = value
        item.description = item.description[: match.start()]


def _items_by_arithmetic(lines: list[Line], style: NumberStyle) -> list[LineItem]:
    """Without a table header, trust only rows where quantity x price equals the amount."""
    items = []
    for index, line in enumerate(lines):
        numbers = [parse_amount(cell.text, style) for cell in line.cells[1:]]
        if len(numbers) >= 3 and None not in numbers[-3:]:
            item = LineItem(line.cells[0].text, *numbers[-3:], line.page)
        elif len(numbers) == 1 and index and (match := TILL_ROW.fullmatch(line.cells[0].text)):
            # Till receipts print the product first and "3 x 12.50" on the next line.
            quantity, price = (parse_amount(text, style) for text in match.groups())
            item = LineItem(lines[index - 1].text.strip(), quantity, price, numbers[0], line.page)
        else:
            continue
        if item.adds_up():
            items.append(item)
    return items
