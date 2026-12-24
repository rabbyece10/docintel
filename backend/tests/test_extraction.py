"""Rules, page splitting, spreadsheets and the LLM step."""

import json
import random
import threading
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.config import Settings
from app.errors import TransientError
from app.extraction.llm import UnusableAnswer, create_client, ground
from app.extraction.rules import extract_with_rules
from app.extraction.schema import ExtractedInvoice, FieldValue
from app.extraction.segment import split_into_invoices
from app.extraction.service import combine, extract_from_pages, extract_from_sheets, extract_one
from app.processing.pdf import read_pdf
from app.processing.spreadsheets import Sheet
from app.processing.types import PageContent, PageSource
from evaluation.invoices import make_invoice
from evaluation.templates import DEVELOPMENT, HOLDOUT

LAYOUTS = {**DEVELOPMENT, **HOLDOUT}
RULES = Settings(extraction_mode="rules")
TEXT_FIELDS = ("invoice_number", "supplier_name", "customer_name", "currency", "subtotal", "tax", "total")


def page(text: str, number: int = 1, source: PageSource = PageSource.TEXT) -> PageContent:
    return PageContent(number, text, source)


# --- Rules -------------------------------------------------------------------------------------


@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_layout_is_read_correctly(make_pdf, layout: str) -> None:
    for seed in range(8):
        truth = make_invoice(random.Random(seed))
        found = extract_with_rules(list(read_pdf(make_pdf(truth, template=LAYOUTS[layout]), RULES)))
        for name in (
            "invoice_number",
            "supplier_name",
            "customer_name",
            "currency",
            "subtotal",
            "tax",
            "total",
        ):
            assert found.get(name) == getattr(truth, name), (layout, seed, name)
        assert [(i.description, i.amount) for i in found.line_items] == [
            (i.description, i.amount) for i in truth.line_items
        ]


@pytest.mark.parametrize(
    ("defect", "empty"),
    [
        ("missing_number", ["invoice_number"]),
        ("missing_date", ["invoice_date"]),
        ("missing_customer", ["customer_name"]),
        ("missing_tax_lines", ["subtotal", "tax"]),
    ],
)
@pytest.mark.parametrize("layout", LAYOUTS)
def test_missing_values_stay_empty(make_pdf, layout: str, defect: str, empty: list[str]) -> None:
    truth = make_invoice(random.Random(11), defect=defect)
    found = extract_with_rules(list(read_pdf(make_pdf(truth, template=LAYOUTS[layout]), RULES)))
    assert [name for name in empty if found.get(name) is not None] == []


def test_order_and_due_details_are_not_mistaken_for_invoice_details() -> None:
    found = extract_with_rules(
        [page("Acme Ltd\nOrder ref.  PO-55120\nDue date  14 March 2026\nCustomer No: 881\nTotal  10.00")]
    )
    assert found.get("invoice_number") is None
    assert found.get("invoice_date") is None
    assert found.get("customer_name") is None


def test_split_taxes_are_added_up() -> None:
    found = extract_with_rules([page("Subtotal   100.00\nCGST 9%   9.00\nSGST 9%   9.00\nTotal   118.00")])
    assert found.get("tax") == Decimal("18.00")


def test_wrapped_description_joins_its_row() -> None:
    text = (
        "Description                 Qty    Unit Price     Amount\n"
        "Cloud hosting               2      50.00          100.00\n"
        "including daily backups\n"
        "Total                                             100.00"
    )
    items = extract_with_rules([page(text)]).line_items
    assert [i.description for i in items] == ["Cloud hosting including daily backups"]


def test_misread_digit_is_fixed_only_when_the_sum_proves_it() -> None:
    header = "Description          Qty     Unit Price     Amount\n"
    proven = page(header + "Storage              3       185.76         §57.28", source=PageSource.OCR)
    unproven = page(header + "Storage              3       185.76         §99.28", source=PageSource.OCR)
    assert extract_with_rules([proven]).line_items[0].amount == Decimal("557.28")
    assert extract_with_rules([unproven]).line_items[0].amount is None


def test_lookalike_characters_in_a_scan_lower_the_confidence() -> None:
    text = "Invoice Number:  S1/26/8815\nTotal  10.00"
    scanned = extract_with_rules([page(text, source=PageSource.OCR)])
    digital = extract_with_rules([page(text)])
    assert scanned.confidence("invoice_number") <= 0.5
    assert digital.confidence("invoice_number") > 0.9


# --- Page splitting ----------------------------------------------------------------------------


def test_bundle_is_split_and_cover_page_left_out(make_pdf, rng) -> None:
    invoices = [make_invoice(rng) for _ in range(6)]
    path = make_pdf(*invoices, cover=True)
    found = extract_from_pages(list(read_pdf(path, RULES)), RULES, None)
    assert [i.get("invoice_number") for i in found] == [i.invoice_number for i in invoices]
    assert [i.page_start for i in found] == [2, 3, 4, 5, 6, 7]


def test_long_invoice_stays_together(make_pdf, rng) -> None:
    truth = make_invoice(rng, items=70)
    pages = list(read_pdf(make_pdf(truth), RULES))
    assert len(pages) > 1
    found = extract_from_pages(pages, RULES, None)
    assert len(found) == 1
    assert len(found[0].line_items) == 70
    assert (found[0].page_start, found[0].page_end) == (1, len(pages))


def test_second_copy_and_unnumbered_invoice_become_their_own_records() -> None:
    first = "Invoice No: A-1\nDate: 2026-01-05\nTotal  10.00"
    unnumbered = "Bill To: Someone Ltd\nDate: 2026-01-06\nTotal  20.00"
    groups = split_into_invoices([page(first, 1), page(first, 2), page(unnumbered, 3)])
    assert [[p.number for p in g] for g in groups] == [[1], [2], [3]]


def test_terms_page_is_not_a_new_invoice() -> None:
    pages = [page("Invoice No: A-1\nTotal  10.00", 1), page("General terms and conditions apply.", 2)]
    assert len(split_into_invoices(pages)) == 1


# --- Spreadsheets ------------------------------------------------------------------------------


def test_register_rows_become_invoices() -> None:
    rows = [
        ["Purchase register"],
        [],
        ["Invoice No", "Invoice Date", "Supplier", "Currency", "Subtotal", "Tax", "Total"],
        ["A-1", date(2026, 1, 5), "Acme Ltd", "USD", 100, 15, 115],
        ["A-2", "2026-01-06", "Acme Ltd", "USD", 10.1, 0, 10.1],
        ["Total", None, None, None, 110.1, 15, 125.1],
    ]
    found = extract_from_sheets([Sheet("Jan", rows)], RULES, None)
    assert [(i.get("invoice_number"), i.get("total")) for i in found] == [
        ("A-1", Decimal(115)),
        ("A-2", Decimal("10.1")),
    ]


def test_item_rows_are_grouped_and_contradictions_reported() -> None:
    rows = [
        ["Invoice Number", "Vendor", "Description", "Qty", "Unit Price", "Line Total", "Grand Total"],
        ["A-1", "Acme", "Desk", 1, 100, 100, 150],
        ["A-1", "Acme", "Lamp", 2, 25, 50, 999],
    ]
    found = extract_from_sheets([Sheet("Lines", rows)], RULES, None)
    assert len(found) == 1
    assert [i.description for i in found[0].line_items] == ["Desk", "Lamp"]
    assert [n.code for n in found[0].notes] == ["conflicting_rows"]


def test_month_order_is_taken_from_the_whole_column() -> None:
    rows = [["Invoice No", "Date", "Total"], ["A-1", "03/04/2026", 10], ["A-2", "12/25/2026", 10]]
    found = extract_from_sheets([Sheet("S", rows)], RULES, None)
    assert found[0].get("invoice_date") == date(2026, 3, 4)


# --- LLM ---------------------------------------------------------------------------------------

DOCUMENT = "Acme Ltd\nInvoice No: A-77\nDate: 14 March 2026\nChair  2  50.00  100.00\nTotal USD 115.00"


def answer(**values: object) -> dict:
    names = (
        "invoice_number", "invoice_date", "invoice_date_iso", "supplier_name", "customer_name",
        "currency", "subtotal", "discount", "shipping", "tax", "total",
    )  # fmt: skip
    return {**dict.fromkeys(names), "line_items": [], **values}


class FakeLlm:
    def __init__(self, reply: dict | Exception) -> None:
        self.reply, self.calls = reply, 0

    def complete(self, text: str) -> dict:
        self.calls += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def test_values_that_are_not_printed_are_dropped() -> None:
    reply = answer(
        invoice_number="A-78", supplier_name="Globex Corporation", tax="15.00", total="115.00", currency="USD"
    )
    found = ground(reply, [page(DOCUMENT)])
    assert set(found.fields) == {"total", "currency"}
    assert {n.field for n in found.notes if n.code == "ungrounded_value"} == {
        "invoice_number",
        "supplier_name",
        "tax",
    }


def test_printed_values_and_rows_are_kept() -> None:
    rows = [
        {"description": "Chair", "quantity": "2", "unit_price": "50.00", "amount": "100.00"},
        {"description": "Invented table", "quantity": "1", "unit_price": "1.00", "amount": "1.00"},
    ]
    found = ground(answer(invoice_date="14 March 2026", line_items=rows), [page(DOCUMENT)])
    assert found.get("invoice_date") == date(2026, 3, 14)
    assert [i.description for i in found.line_items] == ["Chair"]


def test_foreign_month_needs_matching_day_and_year() -> None:
    text = [page("Dato: 5. desember 2026")]
    good = answer(invoice_date="5. desember 2026", invoice_date_iso="2026-12-05")
    bad = answer(invoice_date="5. desember 2026", invoice_date_iso="2026-12-15")
    assert ground(good, text).get("invoice_date") == date(2026, 12, 5)
    assert ground(bad, text).get("invoice_date") in (None, date(2026, 12, 5))


def test_hybrid_mode_calls_the_llm_only_when_the_rules_are_unsure(make_pdf, rng) -> None:
    hybrid = Settings(extraction_mode="hybrid", llm_provider="anthropic", llm_api_key="test")
    llm = FakeLlm(answer())
    clear = list(read_pdf(make_pdf(make_invoice(rng)), hybrid))
    extract_one(clear, hybrid, llm)
    assert llm.calls == 0
    extract_one([page("Something is owed to Acme Ltd.\nTotal 10.00")], hybrid, llm)
    assert llm.calls == 1


def test_unusable_answer_falls_back_to_the_rules() -> None:
    settings = Settings(extraction_mode="llm", llm_provider="anthropic", llm_api_key="test")
    found = extract_one([page(DOCUMENT)], settings, FakeLlm(UnusableAnswer("cut off")))
    assert found.get("total") == Decimal("115.00")
    assert "llm_unavailable" in [n.code for n in found.notes]


def test_agreement_raises_confidence_and_conflict_lowers_it() -> None:
    def reading(number: str, total: str, source: str) -> ExtractedInvoice:
        fields = {
            "invoice_number": FieldValue(number, 0.85, source),
            "total": FieldValue(Decimal(total), 0.8, source),
        }
        return ExtractedInvoice(1, 1, fields)

    merged = combine(reading("A-1", "10", "rules"), reading("A 1", "12", "llm"))
    assert merged.confidence("invoice_number") > 0.95
    assert merged.fields["invoice_number"].source == "both"
    assert merged.confidence("total") < 0.6
    assert [n.field for n in merged.notes] == ["total"]


@pytest.fixture
def llm_server() -> Iterator[HTTPServer]:
    """A local HTTP server that speaks just enough of both provider APIs."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.requests.append((self.path, body))
            status, reply = self.server.reply
            payload = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def anthropic_reply(text: str, stop_reason: str = "end_turn") -> dict:
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "test",
        "content": [{"type": "text", "text": text}], "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }  # fmt: skip


def openai_reply(text: str) -> dict:
    message = {"role": "assistant", "content": text, "refusal": None}
    return {
        "id": "c1", "object": "chat.completion", "created": 0, "model": "test",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message, "logprobs": None}],
    }  # fmt: skip


def provider_settings(provider: str, server: HTTPServer) -> Settings:
    return Settings(
        extraction_mode="llm",
        llm_provider=provider,
        llm_api_key="test-key",
        llm_model="test-model",
        llm_base_url=f"http://127.0.0.1:{server.server_port}",
    )


@pytest.mark.parametrize(
    ("provider", "make_reply"), [("anthropic", anthropic_reply), ("openai", openai_reply)]
)
def test_providers_send_the_schema_and_read_the_answer(llm_server, provider: str, make_reply) -> None:
    llm_server.reply = (200, make_reply(json.dumps(answer(total="115.00"))))
    client = create_client(provider_settings(provider, llm_server))
    assert client.complete(DOCUMENT)["total"] == "115.00"
    _, body = llm_server.requests[0]
    sent = json.dumps(body)
    assert "json_schema" in sent and "additionalProperties" in sent
    assert "<document>" in sent and "A-77" in sent


def test_cut_off_answer_is_not_used(llm_server) -> None:
    llm_server.reply = (200, anthropic_reply('{"total": "1', stop_reason="max_tokens"))
    with pytest.raises(UnusableAnswer):
        create_client(provider_settings("anthropic", llm_server)).complete(DOCUMENT)


def test_provider_outage_is_a_temporary_error(llm_server) -> None:
    llm_server.reply = (503, {"error": {"message": "overloaded"}})
    with pytest.raises(TransientError):
        create_client(provider_settings("openai", llm_server)).complete(DOCUMENT)
    assert len(llm_server.requests) == 3  # The first call and two retries by the SDK.
