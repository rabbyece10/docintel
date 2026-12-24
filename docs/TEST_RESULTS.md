# Test results

## On this computer

Windows 11, Intel Core Ultra 5 125U with 12 cores and 14 threads, Python 3.13.17, Node.js 26.13.1,
Tesseract 5.4.0. Database tests ran on SQLite only, because `TEST_POSTGRES_URL` was not set.

| Suite | Result | Command |
|---|---|---|
| Backend | 195 passed, 0 failed, 0 skipped | `pytest --cov` in `backend` |
| Frontend | 10 passed, 0 failed | `npm test` in `frontend` |
| Lint | No errors | `ruff check backend evaluation --config backend/pyproject.toml` |
| Frontend build | Succeeded | `npm run build` in `frontend` |

Backend line and branch coverage is 91%.

## Earlier run with PostgreSQL

On another machine, the database tests also ran on PostgreSQL 18 with pgvector. That run had 245 backend
tests, all passed, with 91% coverage. The 50 extra tests are the PostgreSQL copies of tests in
`test_api.py` and `test_pipeline.py`.

## Backend tests by file

| File | Covers | Tests on SQLite | Tests with PostgreSQL |
|---|---|---|---|
| `test_normalize.py` | Amounts, dates, currencies and names | 33 | 33 |
| `test_processing.py` | PDF, OCR, images, spreadsheets, damaged files | 35 | 35 |
| `test_extraction.py` | Rules, page splitting, spreadsheets, LLM and its safeguards | 52 | 52 |
| `test_validation.py` | Business rules | 24 | 24 |
| `test_api.py` | Uploads, results, corrections, search, cross-checks, access | 39 | 77 |
| `test_pipeline.py` | Retries, crashes, repeated and parallel jobs | 12 | 24 |

OCR tests run the real Tesseract program on generated scans in three qualities and four formats. LLM tests
use a fake model and a local server that imitates the Anthropic and OpenAI APIs, so they need no key.

## Checked by hand on the running system

On this computer, with the API on SQLite and jobs inside the API:

- `/health/ready` reported `ok` for the database and OCR, and the frontend dev server answered.
- Uploaded through the API: a text PDF with 1 invoice, a poor JPG scan read with OCR with 1 invoice, a PDF
  bundle with 10 invoices, and an XLSX register with 25 invoices. All were found. `damaged.pdf` failed with
  `corrupted_file`.
- A correction with `PATCH` was saved and recorded, and a second one with the old version was refused with 409.
  A search for "shipping costs" found the bundle. A cross-check between the bundle and the register finished.

On another machine, with the API, a Celery worker, Redis and PostgreSQL running:

- The interface was used in a browser: upload, progress, correction, search and cross-check, on desktop and
  phone sizes.
- The worker was stopped with `kill -9` after 40 of 120 scanned pages. After a restart the job continued on its
  second attempt and finished with all 120 invoices.

On this computer, `docker compose up --build` built both images with Docker 29.10.2 on WSL 2. PostgreSQL 17 with
pgvector, Redis, the migration, the API, a Celery worker and the web server all started, and the health check
reported the database, OCR and queue as `ok`. Through the web server on port 8080, requests without a valid
API key were refused with 401. With the key, a text PDF, a scanned PDF, a bundle of ten invoices and an XLSX
register were processed by the worker with the right number of invoices, and `damaged.pdf` failed with
`corrupted_file`. A correction was recorded under the key's name, semantic search for "shipping costs" found
the freight invoice, and a cross-check finished.
