"""Turn positioned words into plain text that keeps the page's columns.

Digital PDFs and OCR both produce words with coordinates. Writing them onto a character
grid gives the rules and the LLM one simple format, where a label and its value stay on the
same line and table columns stay aligned.
"""

from statistics import median

from app.processing.types import Word

MAX_COLUMNS = 220
COLUMN_GAP = 2


def words_to_text(words: list[Word], page_width: float) -> str:
    words = [w for w in words if w.text.strip()]
    if not words or page_width <= 0:
        return ""

    char_width = median((w.x1 - w.x0) / len(w.text) for w in words) * 0.9
    char_width = max(char_width, page_width / MAX_COLUMNS)

    lines: list[str] = []
    previous_bottom: float | None = None
    for row in group_into_rows(words):
        top = min(w.y0 for w in row)
        height = median(w.y1 - w.y0 for w in row)
        if previous_bottom is not None and top - previous_bottom > height * 1.2:
            lines.append("")
        lines.append(_render_row(row, char_width))
        previous_bottom = max(w.y1 for w in row)
    return "\n".join(lines)


def group_into_rows(words: list[Word]) -> list[list[Word]]:
    """Group words whose vertical centres line up, then sort each row left to right."""
    rows: list[list[Word]] = []
    centres: list[float] = []
    for word in sorted(words, key=lambda w: (w.y0 + w.y1) / 2):
        centre = (word.y0 + word.y1) / 2
        height = word.y1 - word.y0
        if rows and centre - centres[-1] <= max(height, 1) * 0.5:
            rows[-1].append(word)
            centres[-1] += (centre - centres[-1]) / len(rows[-1])
        else:
            rows.append([word])
            centres.append(centre)
    return [sorted(row, key=lambda w: w.x0) for row in rows]


def _render_row(row: list[Word], char_width: float) -> str:
    text = ""
    previous_end = 0.0
    for word in row:
        if text:
            gap = (word.x0 - previous_end) / char_width
            if gap < 0.2:
                spaces = 0
            elif gap < 1.8:
                spaces = 1
            else:
                spaces = max(COLUMN_GAP, round(word.x0 / char_width) - len(text))
        else:
            spaces = round(word.x0 / char_width)
        text += " " * spaces + word.text.strip()
        previous_end = word.x1
    return text.rstrip()
