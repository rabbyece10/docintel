"""LLM extraction with a choice of provider.

Nothing the model returns is accepted on trust: `ground` keeps a value only when it can be
found in the document text.
"""

import json
import logging
import re
from datetime import date
from decimal import Decimal
from typing import Protocol

from rapidfuzz import fuzz

from app.config import Settings
from app.errors import TransientError
from app.extraction.normalize import (
    NumberStyle,
    find_amounts,
    find_currency,
    parse_amount,
    parse_date,
)
from app.extraction.prompts import RESPONSE_SCHEMA, SYSTEM_PROMPT, USER_PROMPT
from app.extraction.schema import MONEY_FIELDS, ExtractedInvoice, FieldValue, LineItem, Note
from app.processing.types import PageContent

logger = logging.getLogger(__name__)

MAX_OUTPUT_TOKENS = 8000
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"


class LlmClient(Protocol):
    def complete(self, text: str) -> dict:
        """Return the model's answer, shaped like RESPONSE_SCHEMA."""


class UnusableAnswer(Exception):
    """The model answered, but not with usable JSON. The rules' result is kept."""


class AnthropicClient:
    def __init__(self, settings: Settings) -> None:
        import anthropic

        self._errors = (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError)
        self._model = settings.llm_model or DEFAULT_ANTHROPIC_MODEL
        self._client = anthropic.Anthropic(
            api_key=settings.llm_api_key.get_secret_value(),
            base_url=settings.llm_base_url or None,
            timeout=settings.llm_timeout_seconds,
            max_retries=2,
        )

    def complete(self, text: str) -> dict:
        try:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=MAX_OUTPUT_TOKENS,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": USER_PROMPT.format(text=text)}],
                output_config={"format": {"type": "json_schema", "schema": RESPONSE_SCHEMA}},
            )
        except self._errors as exc:
            raise TransientError(f"The LLM is not reachable: {type(exc).__name__}") from exc
        if response.stop_reason not in ("end_turn", "stop_sequence"):
            raise UnusableAnswer(f"stopped early: {response.stop_reason}")
        return _parse_json("".join(b.text for b in response.content if b.type == "text"))


class OpenAiClient:
    """Works with OpenAI and with any service that offers the same API."""

    def __init__(self, settings: Settings) -> None:
        import openai

        self._errors = (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)
        self._model = settings.llm_model
        self._client = openai.OpenAI(
            api_key=settings.llm_api_key.get_secret_value(),
            base_url=settings.llm_base_url or None,
            timeout=settings.llm_timeout_seconds,
            max_retries=2,
        )

    def complete(self, text: str) -> dict:
        schema = {"name": "invoice", "strict": True, "schema": RESPONSE_SCHEMA}
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": USER_PROMPT.format(text=text)},
                ],
                response_format={"type": "json_schema", "json_schema": schema},
            )
        except self._errors as exc:
            raise TransientError(f"The LLM is not reachable: {type(exc).__name__}") from exc
        choice = response.choices[0]
        if choice.finish_reason != "stop":
            raise UnusableAnswer(f"stopped early: {choice.finish_reason}")
        return _parse_json(choice.message.content or "")


def create_client(settings: Settings) -> LlmClient | None:
    if settings.extraction_mode == "rules" or settings.llm_provider == "none":
        return None
    return AnthropicClient(settings) if settings.llm_provider == "anthropic" else OpenAiClient(settings)


def extract_with_llm(pages: list[PageContent], client: LlmClient, max_chars: int) -> ExtractedInvoice:
    text = _shorten("\n\n".join(page.text for page in pages), max_chars)
    return ground(client.complete(text), pages)


def ground(answer: dict, pages: list[PageContent]) -> ExtractedInvoice:
    """Turn the model's answer into typed values and drop everything the page does not show."""
    text = "\n".join(page.text for page in pages)
    style = NumberStyle.detect(text)
    printed_amounts = {abs(a) for line in text.splitlines() for a in find_amounts(line, style)}
    result = ExtractedInvoice(pages[0].number, pages[-1].number)

    def reject(name: str, printed: str) -> None:
        logger.info("Dropped LLM value for %s because it is not in the document", name)
        message = f'The model suggested "{printed[:80]}", which is not in the document. It was left empty.'
        result.notes.append(Note("ungrounded_value", message, name))

    def amount(printed: str | None) -> Decimal | None:
        value = parse_amount(printed, style) if printed else None
        return value if value is not None and abs(value) in printed_amounts else None

    for name in ("invoice_number", "supplier_name", "customer_name", *MONEY_FIELDS):
        printed = _text(answer.get(name))
        if printed is None:
            continue
        value = amount(printed) if name in MONEY_FIELDS else _printed_text(name, printed, text)
        if value is None:
            reject(name, printed)
        else:
            value = abs(value) if name == "discount" else value
            result.fields[name] = FieldValue(value, 0.85, "llm", _page_of(printed, pages), printed[:200])

    _ground_currency(answer, text, result, reject)
    _ground_date(answer, text, pages, result, reject)

    for row in answer.get("line_items") or []:
        item = LineItem(
            description=_text(row.get("description")),
            quantity=amount(_text(row.get("quantity"))),
            unit_price=amount(_text(row.get("unit_price"))),
            amount=amount(_text(row.get("amount"))),
        )
        if item.description and _printed_text("description", item.description, text):
            item.page = _page_of(item.description, pages)
            result.line_items.append(item)
        else:
            reject("line_items", item.description or "a row without a description")
    return result


def _ground_currency(answer: dict, text: str, result: ExtractedInvoice, reject) -> None:
    code = _text(answer.get("currency"))
    if code is None:
        return
    printed = find_currency(text)
    if printed is None:
        reject("currency", code)
        return
    if re.search(rf"\b{re.escape(code)}\b", text):
        result.fields["currency"] = FieldValue(code, 0.9, "llm", None, code)
    else:  # The model may know the country behind a shared sign such as "$".
        result.fields["currency"] = FieldValue(printed[0], printed[1], "llm", None, printed[2])


def _ground_date(answer: dict, text: str, pages: list[PageContent], result: ExtractedInvoice, reject) -> None:
    printed = _text(answer.get("invoice_date"))
    if printed is None:
        return
    if _squash(printed) not in _squash(text):
        reject("invoice_date", printed)
        return
    parsed = parse_date(printed, month_first=result.get("currency") == "USD")
    value = parsed.value if parsed else _iso_date(answer.get("invoice_date_iso"), printed)
    if value is None:
        reject("invoice_date", printed)
        return
    confidence = 0.5 if parsed and parsed.ambiguous else 0.85
    result.fields["invoice_date"] = FieldValue(value, confidence, "llm", _page_of(printed, pages), printed)
    if parsed and parsed.ambiguous:
        result.notes.append(Note("ambiguous_date", "The date can be read two ways.", "invoice_date"))


def _iso_date(iso: object, printed: str) -> date | None:
    """Accept the model's reading of a date in another language if day and year are printed."""
    try:
        value = date.fromisoformat(str(iso))
    except ValueError:
        return None
    numbers = {int(n) for n in re.findall(r"\d+", printed)}
    return value if value.day in numbers and {value.year, value.year % 100} & numbers else None


def _printed_text(name: str, printed: str, text: str) -> str | None:
    if _squash(printed) in _squash(text):
        return printed
    if name == "invoice_number":  # Must match exactly: a similar number is a wrong number.
        return None
    return (
        printed if fuzz.partial_ratio(printed.casefold(), " ".join(text.casefold().split())) >= 90 else None
    )


def _page_of(printed: str, pages: list[PageContent]) -> int | None:
    needle = _squash(printed)
    return next((page.number for page in pages if needle in _squash(page.text)), None)


def _squash(text: str) -> str:
    return "".join(text.split()).casefold()


def _text(value: object) -> str | None:
    text = " ".join(str(value).split()) if value is not None else ""
    return None if text.lower() in ("", "null", "none", "n/a") else text


def _shorten(text: str, limit: int) -> str:
    """Keep the start and the end, where the header and the totals are."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n\n[... middle of the document left out ...]\n\n{text[-half:]}"


def _parse_json(text: str) -> dict:
    try:
        answer = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UnusableAnswer("the answer is not valid JSON") from exc
    if not isinstance(answer, dict):
        raise UnusableAnswer("the answer is not a JSON object")
    return answer
