"""The REST API from upload to export."""

import uuid
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app import db
from app.config import get_settings
from app.models import Document
from evaluation.invoices import make_invoice
from evaluation.sheets import write_items, write_register

API = "/api/v1"


def only_invoice(client, result: dict) -> dict:
    document = client.get(f"{API}/documents/{result['document_id']}").json()
    return client.get(f"{API}/invoices/{document['invoices'][0]['id']}").json()


# --- Uploads -----------------------------------------------------------------------------------


def test_upload_extract_and_read_back(client, upload, make_pdf, invoice) -> None:
    result = upload(make_pdf(invoice))[0]
    assert result["outcome"] == "accepted"

    document = client.get(f"{API}/documents/{result['document_id']}").json()
    assert document["status"] == "completed"
    assert (document["pages_done"], document["page_count"]) == (1, 1)
    assert [e["stage"] for e in document["events"]] == ["reading", "extracting", "validating"]

    found = only_invoice(client, result)
    assert found["invoice_number"] == invoice.invoice_number
    assert found["invoice_date"] == invoice.invoice_date.isoformat()
    assert found["supplier_name"] == invoice.supplier_name
    assert found["total"] == f"{invoice.total:.2f}"  # Text, so that no cents are lost.
    assert len(found["line_items"]) == 3
    assert found["field_meta"]["total"]["page"] == 1
    assert found["issues"] == []


def test_one_bad_file_does_not_block_the_others(client, upload, make_pdf, invoice, tmp_path: Path) -> None:
    bad = tmp_path / "virus.pdf"
    bad.write_bytes(b"MZ this is a program")
    results = upload(bad, make_pdf(invoice))
    assert [r["outcome"] for r in results] == ["rejected", "accepted"]
    assert results[0]["error_code"] == "unsupported_type"


def test_same_file_twice_is_processed_once(client, upload, make_pdf, invoice) -> None:
    path = make_pdf(invoice)
    first, second = upload(path)[0], upload(path)[0]
    assert second["outcome"] == "duplicate"
    assert second["document_id"] == first["document_id"]
    assert client.get(f"{API}/documents").json()["total"] == 1


def test_file_size_limit_and_cleanup(client, upload, tmp_path: Path) -> None:
    large = tmp_path / "large.pdf"
    large.write_bytes(b"%PDF-1.7" + b"0" * 6 * 1024 * 1024)
    assert upload(large)[0]["error_code"] == "file_too_large"
    assert [p for p in get_settings().storage_dir.rglob("*") if p.is_file()] == []


def test_filename_cannot_escape_the_storage_folder(client, make_pdf, invoice) -> None:
    content = make_pdf(invoice).read_bytes()
    response = client.post(f"{API}/documents", files=[("files", ("../../etc/passwd.pdf", content))])
    assert response.json()[0]["filename"] == "passwd.pdf"
    root = get_settings().storage_dir.resolve()
    assert all(root in p.resolve().parents for p in root.rglob("*"))


def test_damaged_document_fails_with_a_reason_and_can_be_reprocessed(client, upload, tmp_path) -> None:
    damaged = tmp_path / "damaged.pdf"
    damaged.write_bytes(b"%PDF-1.7\n" + b"garbage" * 100)
    document_id = upload(damaged)[0]["document_id"]
    status = client.get(f"{API}/documents/{document_id}/status").json()
    assert (status["status"], status["error_code"]) == ("failed", "corrupted_file")
    assert client.get(f"{API}/documents", params={"status": "failed"}).json()["total"] == 1

    again = client.post(f"{API}/documents/{document_id}/reprocess")
    assert again.status_code == 202
    assert client.get(f"{API}/documents/{document_id}").json()["attempts"] == 1


def test_running_document_cannot_be_started_twice(client, upload, queue, make_pdf, invoice) -> None:
    queue.paused = True
    document_id = upload(make_pdf(invoice))[0]["document_id"]
    assert client.post(f"{API}/documents/{document_id}/reprocess").status_code == 409


def test_page_text_picture_and_file(client, upload, make_pdf, invoice) -> None:
    path = make_pdf(invoice)
    url = f"{API}/documents/{upload(path)[0]['document_id']}"
    assert invoice.supplier_name in client.get(f"{url}/pages").json()["items"][0]["text"]
    picture = client.get(f"{url}/pages/1/image")
    assert picture.headers["content-type"] == "image/png"
    assert client.get(f"{url}/pages/9/image").status_code == 404
    download = client.get(f"{url}/file")
    assert download.content == path.read_bytes()
    assert "attachment" in download.headers["content-disposition"]


def test_delete_removes_the_file_too(client, upload, make_pdf, invoice) -> None:
    url = f"{API}/documents/{upload(make_pdf(invoice))[0]['document_id']}"
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404
    assert client.get(f"{API}/invoices").json()["total"] == 0
    assert [p for p in get_settings().storage_dir.rglob("*") if p.is_file()] == []


# --- Duplicates and corrections ----------------------------------------------------------------


def test_same_invoice_in_another_file_is_a_duplicate(client, upload, make_pdf, invoice) -> None:
    upload(make_pdf(invoice, name="first.pdf"))
    invoice.line_items[0].description += " (copy)"
    second = only_invoice(client, upload(make_pdf(invoice, name="second.pdf"))[0])
    issue = next(i for i in second["issues"] if i["code"] == "duplicate_invoice")
    assert "first.pdf" in issue["message"]
    assert second["status"] == "needs_review"


def test_register_and_its_invoices_are_not_duplicates(client, upload, make_pdf, invoice, tmp_path) -> None:
    register, second = tmp_path / "register.xlsx", tmp_path / "again.xlsx"
    write_register(register, [invoice])
    invoice.customer_name = "Changed Ltd"
    write_register(second, [invoice])
    results = upload(register, make_pdf(invoice), second)
    codes = [[i["code"] for i in only_invoice(client, r)["issues"]] for r in results]
    assert "duplicate_invoice" not in codes[0] + codes[1]
    assert "duplicate_invoice" in codes[2]  # The same row in another register is one.


def test_same_number_from_another_supplier_is_fine(client, upload, make_pdf, rng) -> None:
    one, two = make_invoice(rng), make_invoice(rng)
    two.invoice_number = one.invoice_number
    one.supplier_name, two.supplier_name = "Delta Agro Traders", "Harbour Electrical Contractors"
    upload(make_pdf(one, name="one.pdf"))
    assert only_invoice(client, upload(make_pdf(two, name="two.pdf"))[0])["issues"] == []


def test_likely_duplicate_with_another_number(client, upload, make_pdf, invoice) -> None:
    upload(make_pdf(invoice, name="first.pdf"))
    invoice.invoice_number = "RE-ISSUED-1"
    second = only_invoice(client, upload(make_pdf(invoice, name="second.pdf"))[0])
    assert [i["code"] for i in second["issues"]] == ["possible_duplicate"]


def test_correction_is_validated_and_recorded(client, upload, make_pdf, rng) -> None:
    broken = make_invoice(rng, defect="wrong_total")
    result = upload(make_pdf(broken))[0]
    found = only_invoice(client, result)
    assert [i["code"] for i in found["issues"]] == ["total_mismatch"]

    right_total = found["issues"][0]["expected"]
    body = {"version": found["version"], "total": right_total}
    fixed = client.patch(f"{API}/invoices/{found['id']}", json=body).json()
    assert (fixed["status"], fixed["total"], fixed["issues"]) == ("valid", right_total, [])
    assert fixed["field_meta"]["total"]["source"] == "manual"
    change = fixed["corrections"][0]
    assert (change["field"], change["corrected_by"]) == ("total", "local")
    assert Decimal(change["old_value"]) == broken.total
    assert client.get(f"{API}/documents/{result['document_id']}").json()["status"] == "completed"


def test_line_items_can_be_corrected(client, upload, make_pdf, invoice) -> None:
    found = only_invoice(client, upload(make_pdf(invoice))[0])
    items = [
        {k: i[k] for k in ("description", "quantity", "unit_price", "amount")} for i in found["line_items"]
    ]
    items[0]["description"] = "Corrected"
    url = f"{API}/invoices/{found['id']}"
    fixed = client.patch(url, json={"version": found["version"], "line_items": items}).json()
    assert fixed["line_items"][0]["description"] == "Corrected"
    assert fixed["corrections"][0]["field"] == "line_items"
    unchanged = client.patch(url, json={"version": fixed["version"], "line_items": items}).json()
    assert len(unchanged["corrections"]) == 1


def test_outdated_correction_is_refused(client, upload, make_pdf, invoice) -> None:
    found = only_invoice(client, upload(make_pdf(invoice))[0])
    url, version = f"{API}/invoices/{found['id']}", found["version"]
    assert client.patch(url, json={"version": version, "customer_name": "First Ltd"}).status_code == 200
    late = client.patch(url, json={"version": version, "customer_name": "Second Ltd"})
    assert late.status_code == 409
    assert client.get(url).json()["customer_name"] == "First Ltd"


@pytest.mark.parametrize(
    "change",
    [
        {"total": "abc"},
        {"currency": "dollars"},
        {"invoice_date": "31/31/2026"},
        {"status": "valid"},
        {"tax": "NaN"},
    ],
)
def test_invalid_corrections_are_refused(client, upload, make_pdf, invoice, change: dict) -> None:
    found = only_invoice(client, upload(make_pdf(invoice))[0])
    response = client.patch(f"{API}/invoices/{found['id']}", json={"version": found["version"], **change})
    assert response.status_code == 422


def test_approval_closes_the_review(client, upload, make_pdf, rng) -> None:
    result = upload(make_pdf(make_invoice(rng, defect="missing_customer")))[0]
    found = only_invoice(client, result)
    approved = client.post(f"{API}/invoices/{found['id']}/approve", json={"version": found["version"]}).json()
    assert approved["status"] == "approved"
    assert approved["issues"] != []  # The reason for the review stays visible.
    assert client.get(f"{API}/documents/{result['document_id']}").json()["status"] == "completed"


def test_reprocessing_does_not_silently_discard_corrections(client, upload, make_pdf, invoice) -> None:
    result = upload(make_pdf(invoice))[0]
    found = only_invoice(client, result)
    body = {"version": found["version"], "customer_name": "Corrected Ltd"}
    client.patch(f"{API}/invoices/{found['id']}", json=body)
    url = f"{API}/documents/{result['document_id']}/reprocess"
    assert client.post(url).status_code == 409
    assert client.post(url, params={"discard_corrections": True, "read_again": True}).status_code == 202
    assert only_invoice(client, result)["customer_name"] == invoice.customer_name


# --- Lists, search and export ------------------------------------------------------------------


@pytest.fixture
def archive(upload, make_pdf, rng):
    """Three suppliers from very different trades."""
    invoices = []
    for supplier, item in (
        ("Blue River Logistics Ltd", "Ocean freight 40ft container"),
        ("Greenleaf Catering Services", "Buffet lunch per person"),
        ("ByteForge Software GmbH", "Cloud hosting, monthly"),
    ):
        inv = make_invoice(rng, items=1)
        inv.supplier_name = supplier
        inv.line_items[0].description = item
        invoices.append(inv)
    upload(*[make_pdf(inv, name=f"{i}.pdf") for i, inv in enumerate(invoices)])
    return invoices


def test_filters(client, archive) -> None:
    def suppliers(**params: object) -> set[str]:
        response = client.get(f"{API}/invoices", params=params)
        assert response.status_code == 200, response.text
        return {i["supplier_name"] for i in response.json()["items"]}

    freight, catering, software = archive
    assert suppliers(supplier="greenleaf") == {catering.supplier_name}
    assert suppliers(invoice_number=software.invoice_number[1:]) == {software.supplier_name}
    assert suppliers(min_total=freight.total, max_total=freight.total) == {freight.supplier_name}
    assert len(suppliers()) == 3
    day = freight.invoice_date
    assert freight.supplier_name in suppliers(date_from=day, date_to=day)
    assert freight.supplier_name not in suppliers(date_from=day + timedelta(days=1))
    assert suppliers(supplier="100%") == set()  # Wildcards are treated as text.


def test_keyword_search(client, archive) -> None:
    def search(q: str) -> list[dict]:
        return client.get(f"{API}/search", params={"q": q, "mode": "keyword"}).json()["items"]

    assert [h["invoice"]["supplier_name"] for h in search("freight container")] == [
        "Blue River Logistics Ltd"
    ]
    number = archive[1].invoice_number
    assert search(number)[0]["invoice"]["invoice_number"] == number
    assert search("nothing like this") == []


@pytest.mark.parametrize(
    ("question", "position"),
    [("shipping costs by sea", 0), ("food for the event", 1), ("web server subscription", 2)],
)
def test_semantic_search_finds_meaning_without_shared_words(client, archive, question, position) -> None:
    hits = client.get(f"{API}/search", params={"q": question, "mode": "semantic"}).json()["items"]
    assert hits[0]["invoice"]["supplier_name"] == archive[position].supplier_name


def test_hybrid_search_respects_filters(client, archive) -> None:
    params = {"q": "invoice", "supplier": "ByteForge"}
    hits = client.get(f"{API}/search", params=params).json()["items"]
    assert {h["invoice"]["supplier_name"] for h in hits} == {"ByteForge Software GmbH"}


def test_search_follows_corrections(client, archive) -> None:
    found = client.get(f"{API}/invoices", params={"supplier": "Greenleaf"}).json()["items"][0]
    version = client.get(f"{API}/invoices/{found['id']}").json()["version"]
    body = {"version": version, "supplier_name": "Zephyr Banquets"}
    client.patch(f"{API}/invoices/{found['id']}", json=body)
    hits = client.get(f"{API}/search", params={"q": "zephyr", "mode": "keyword"}).json()["items"]
    assert [h["invoice"]["id"] for h in hits] == [found["id"]]


def test_export_is_safe_to_open_in_excel(client, upload, make_pdf, invoice) -> None:
    found = only_invoice(client, upload(make_pdf(invoice))[0])
    body = {"version": found["version"], "customer_name": '=HYPERLINK("http://evil.example")'}
    client.patch(f"{API}/invoices/{found['id']}", json=body)
    lines = client.get(f"{API}/invoices/export.csv").text.splitlines()
    assert lines[0].startswith("invoice_number,invoice_date")
    assert "'=HYPERLINK" in lines[1]


# --- Cross-checks ------------------------------------------------------------------------------


def test_pdf_bundle_against_excel_register(client, upload, make_pdf, rng, tmp_path: Path) -> None:
    invoices = [make_invoice(rng) for _ in range(5)]
    bundle = make_pdf(*invoices)
    register = tmp_path / "register.xlsx"
    invoices[1].total += 10  # A typing mistake in the register.
    write_register(register, [*invoices[:4], make_invoice(rng)])  # One is missing, one is extra.
    left, right = (r["document_id"] for r in upload(bundle, register))

    body = {"left_document_ids": [left], "right_document_ids": [right]}
    response = client.post(f"{API}/cross-checks", json=body)
    assert response.status_code == 201, response.text
    check = response.json()
    counts = {k: check["summary"][k] for k in ("match", "mismatch", "only_left", "only_right")}
    assert counts == {"match": 3, "mismatch": 1, "only_left": 1, "only_right": 1}
    wrong = next(r for r in check["results"] if r["status"] == "mismatch")
    assert [f["field"] for f in wrong["fields"] if f["result"] == "different"] == ["total"]
    assert client.get(f"{API}/cross-checks/{check['id']}").json()["summary"] == check["summary"]


def test_pdf_against_pdf(client, upload, make_pdf, invoice) -> None:
    original = make_pdf(invoice, name="original.pdf")
    content = original.read_bytes()
    invoice.customer_name = "Someone Else Ltd"
    changed = make_pdf(invoice, name="changed.pdf")
    assert content != changed.read_bytes()
    left, right = (r["document_id"] for r in upload(original, changed))
    body = {"left_document_ids": [left], "right_document_ids": [right]}
    result = client.post(f"{API}/cross-checks", json=body).json()["results"][0]
    assert result["status"] == "mismatch"
    assert [f["field"] for f in result["fields"] if f["result"] == "different"] == ["customer_name"]


def test_cross_check_input_is_checked(client, upload, make_pdf, invoice) -> None:
    known = upload(make_pdf(invoice))[0]["document_id"]
    same = {"left_document_ids": [known], "right_document_ids": [known]}
    unknown = {"left_document_ids": [known], "right_document_ids": [str(uuid.uuid4())]}
    assert client.post(f"{API}/cross-checks", json=same).status_code == 422
    assert client.post(f"{API}/cross-checks", json=unknown).status_code == 404


def test_item_export_keeps_rows_together(client, upload, tmp_path: Path, rng) -> None:
    path = tmp_path / "lines.xlsx"
    invoices = [make_invoice(rng, items=n) for n in (2, 4)]
    write_items(path, invoices)
    document = client.get(f"{API}/documents/{upload(path)[0]['document_id']}").json()
    assert document["invoice_count"] == 2


# --- Access and health -------------------------------------------------------------------------


def test_api_key_is_required_when_configured(client, monkeypatch) -> None:
    monkeypatch.setenv("API_KEYS", "alice:secret-1,bob:secret-2")
    get_settings.cache_clear()
    client.app.dependency_overrides[get_settings] = get_settings
    assert client.get(f"{API}/documents").status_code == 401
    assert client.get(f"{API}/documents", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get(f"{API}/documents", headers={"X-API-Key": "secret-2"}).status_code == 200
    assert client.get("/health/live").status_code == 200


def test_production_refuses_to_start_without_keys(monkeypatch) -> None:
    from app.config import Settings

    with pytest.raises(ValueError, match="API_KEYS"):
        Settings(environment="production", api_keys="")


def test_security_headers_and_stats(client, archive) -> None:
    response = client.get(f"{API}/stats")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.json()["documents"] == {"completed": 3}
    assert response.json()["pages"] == 3


def test_documents_in_the_database_match_the_api(client, archive) -> None:
    with db.get_session_factory()() as session:
        assert session.query(Document).count() == client.get(f"{API}/documents").json()["total"]
