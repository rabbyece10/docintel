# Architecture

```mermaid
flowchart LR
    user([Accounts team]) --> web[React interface]
    client([Other systems]) --> api
    web --> api[FastAPI]
    api -->|save file| files[(File storage)]
    api -->|job| queue[[Redis queue]]
    api <--> db[(PostgreSQL + pgvector)]
    queue --> worker[Celery workers]
    worker --> files
    worker --> db
    worker -.->|unsure documents only| llm[LLM API]
```

The API only accepts work and answers questions. Slow steps run in workers, so uploads return at once
and throughput grows by adding workers.

## What happens to a document

```mermaid
flowchart TD
    upload[Upload] --> check{Real file type<br/>supported?}
    check -->|no| reject[Rejected with a reason]
    check -->|yes| known{Same file<br/>already here?}
    known -->|yes| existing[Existing document returned]
    known -->|no| read[Read pages]
    read --> text[Text PDF: read directly]
    read --> ocr[Scan or image: clean up, then OCR]
    read --> sheet[Spreadsheet: read rows]
    text --> split[Split into invoices]
    ocr --> split
    split --> rules[Extract with rules]
    sheet --> map[Map columns to fields]
    rules --> sure{Complete and<br/>adds up?}
    sure -->|yes| validate[Validate]
    sure -->|no| llm[Ask the LLM, keep only printed values]
    llm --> validate
    map --> validate
    validate --> index[Index for search]
    index --> ok[Done]
    index --> review[Needs review]
```

## Design decisions

**FastAPI and Python instead of NestJS.** OCR, PDF and spreadsheet libraries are in Python. One language
for the API and the workers means one set of models and no calls between services.

**Rules first, LLM second.** Most business documents have clear labels and totals that add up. Rules read
these in milliseconds, at no cost, and give the same answer every time. The LLM is used only when a key
field is missing or uncertain, or when the amounts do not confirm each other.

**No invented values.** The prompt asks for values exactly as printed. The code then looks for each value
in the document text and drops it if it is not there. A dropped value becomes a note for the reviewer.
This check does not depend on the model behaving well, so it also limits prompt injection: text hidden in
a document cannot add a value that is not visible.

**One text format for everything.** Digital PDFs and OCR both produce words with coordinates. They are
written onto a character grid that keeps columns aligned, and the rules and the LLM read that same text.
The text is stored, so extraction can run again without repeating OCR.

**OCR only where it is needed.** Each page is checked for its own text. In a mixed PDF, only scanned pages
go to Tesseract. At most two pages per OCR worker wait in memory, whatever the length of the file.

**Confidence for every value.** It depends on how clear the label was, how well the page was read, and
whether the amounts add up. Low confidence sends the invoice to review.

**PostgreSQL for data, text search and vectors.** One database keeps invoices and search entries in the
same transaction, so search never shows outdated values. A separate vector database would add an extra
service without a benefit at this size.

**A small local embedding model.** WordLlama ships 256-dimension vectors in a 16 MB package and runs on a
CPU. No document text leaves the server for search. A larger model would understand longer questions
better, and `embeddings.py` is the only file to change for that.

**SQLite and threads for development.** The same code runs without Docker. The test suite runs on both
databases to keep them equal.

## Reliability

- Pages are saved in groups of 20. After a crash, the next attempt continues after the last saved group.
- Workers write a heartbeat. The API looks for silent jobs every three minutes and submits them again.
- Claiming a job is one atomic database update, so two workers cannot process the same document.
- A temporary failure, such as an LLM timeout, is retried after 10 and 20 seconds. A damaged file is
  not retried, because the result would be the same.
- A document that crashes its worker three times is marked as failed.
- One unreadable page does not fail the document. It is reported and the document goes to review.
- Corrections carry a version number. If two people edit the same invoice, the second one is told.

## Security

| Risk | Protection |
|---|---|
| Harmful or disguised uploads | Type is detected from the content, size is limited while streaming |
| Path traversal | Files are stored under random names, the original name is only a label |
| Decompression bombs | Limits for unzipped size, pixels, pages and rows |
| Unauthorised access | API keys, compared in constant time. Production does not start without them |
| Prompt injection | Document text is marked as data, and values must be printed in the document |
| Formula injection in exports | Cells that start with `=`, `+`, `-` or `@` are exported as text |
| Lost accountability | Every correction is stored with old value, new value, person and time |
| Error messages | Internal details are written to the log, never to the response |
| Too many requests | Rate limit in nginx |

Put the web server behind HTTPS before using it outside a private network.

## Scaling

Workers share nothing except the database, the queue and the files, so more workers mean more throughput.
OCR is the slowest step by far. If it becomes the limit, add CPU cores before anything else.
The next steps for a larger installation would be object storage, one job per range of pages for very
long scans, and connection pooling with PgBouncer.
