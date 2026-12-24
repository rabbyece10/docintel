# Document Intelligence System

Reads invoices, receipts and purchase registers, checks them, and makes them searchable.
Upload PDFs, scans, photos, Excel or CSV files and get structured, validated data back through
a REST API and a web interface.

**Walkthrough video:** https://drive.google.com/file/d/1jYft1fTqla4BGVoaNe4wTBRaiCIIpePm/view?usp=sharing

![Review screen](docs/screenshots/review.png)

## What it does

| Assignment task | Where it lives |
|---|---|
| 1. Document processing | `backend/app/processing`: text PDFs, OCR for scans and images, XLSX, XLS, CSV |
| 2. AI extraction | `backend/app/extraction`: rules first, LLM when needed, no invented values |
| 3. Validation | `backend/app/validation.py`: missing fields, arithmetic, duplicates, review flags |
| 4. Backend API | `backend/app/api`: FastAPI with background jobs |
| 5. Database and search | `backend/app/models.py`, `backend/app/search.py`: PostgreSQL, full text and pgvector |
| 6. Frontend | `frontend`: React and TypeScript |
| 7. Tests and evaluation | `backend/tests`, `evaluation` |
| PDF to PDF and PDF to Excel checks | `backend/app/crosscheck.py` |

A single PDF may contain hundreds of invoices. The system finds where each one starts and ends.

## Run it on your computer

You need Python 3.12 or 3.13, Node.js 22 and [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html).
No database server is needed: development uses SQLite and runs jobs inside the API.

**Windows (PowerShell)**

```powershell
winget install -e --id Python.Python.3.13
winget install UB-Mannheim.TesseractOCR
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r backend\requirements-dev.txt
copy .env.example .env
```

Use Python 3.12 or 3.13, not 3.14: `wordllama` has no Windows build for 3.14 yet. If Tesseract is not on
your PATH, set `TESSERACT_CMD` in `.env`. The file shows an example.

**macOS and Linux**

```bash
brew install tesseract            # or: sudo apt install tesseract-ocr
python3 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements-dev.txt
cp .env.example .env
```

Start the API and the frontend in two terminals:

```bash
cd backend
uvicorn app.main:app --port 8000
```

```bash
cd frontend
npm install
npm run dev
```

Open <http://localhost:5173>. The API documentation is at <http://localhost:8000/docs>.
In VS Code you can press F5 and choose **API and frontend** instead.

To get files to try, run `python -m evaluation.generate` from the project folder and upload a few
documents from `evaluation/dataset`.

## Run the full stack with Docker

This starts PostgreSQL with pgvector, Redis, the API, a Celery worker and the web server.

```bash
cp .env.example .env     # then set POSTGRES_PASSWORD and API_KEYS
docker compose up --build
```

Open <http://localhost:8080> and enter the key from `API_KEYS`. For more throughput, add workers with
`docker compose up --scale worker=4`.

## Turn on AI extraction

The system works without an API key by using rules. To add an LLM for documents that the rules are
unsure about, set these in `.env`:

```ini
EXTRACTION_MODE=hybrid
LLM_PROVIDER=anthropic        # or openai, also for compatible services with LLM_BASE_URL
LLM_API_KEY=your-key
LLM_MODEL=claude-haiku-5-5
```

`hybrid` sends only the difficult documents to the model. `llm` sends all of them.

## API overview

| Method and path | Purpose |
|---|---|
| `POST /api/v1/documents` | Upload one or more files |
| `GET /api/v1/documents` | List documents, filter by status or file name |
| `GET /api/v1/documents/{id}/status` | Progress of one document |
| `GET /api/v1/documents/{id}` | Document with its invoices and processing history |
| `GET /api/v1/documents/{id}/pages` | Recognised text, page by page |
| `POST /api/v1/documents/{id}/reprocess` | Run a failed or finished document again |
| `DELETE /api/v1/documents/{id}` | Delete a document and its data |
| `GET /api/v1/invoices` | Extracted invoices, with filters |
| `GET /api/v1/invoices/{id}` | One invoice with line items, issues and changes |
| `PATCH /api/v1/invoices/{id}` | Correct values, which are then checked again |
| `POST /api/v1/invoices/{id}/approve` | Accept an invoice as it is |
| `GET /api/v1/invoices/export.csv` | Download invoices as CSV |
| `GET /api/v1/search` | Keyword, semantic or combined search |
| `POST /api/v1/cross-checks` | Compare two sets of documents |
| `GET /health/ready` | State of the database, OCR and queue |

Send the key in the `X-API-Key` header when `API_KEYS` is set.

## Tests and evaluation

```bash
cd backend && pytest --cov                 # backend
cd frontend && npm test                    # frontend
python -m evaluation.generate              # create the labelled dataset, from the project folder
python -m evaluation.evaluate              # measure accuracy, time, success and failure rates
python -m evaluation.benchmark             # time 1,000-page PDFs
```

Set `TEST_POSTGRES_URL` to run the database tests on PostgreSQL as well as SQLite. The database must be
empty, because the tests clear it.

Results: [test results](docs/TEST_RESULTS.md) and [evaluation report](docs/EVALUATION.md).

## Documentation

- [Architecture and design decisions](docs/ARCHITECTURE.md)
- [Database schema](docs/DATABASE.md)
- [Evaluation report](docs/EVALUATION.md)
- [Test results](docs/TEST_RESULTS.md)
- [Prompts](docs/PROMPTS.md)
- [Use of AI in development](docs/AI_USAGE.md)

## Known limits

- OCR confuses characters that look the same in some typefaces, mostly `I` and `1` in invoice numbers.
  The system marks those numbers for review instead of guessing.
- Handwriting is not supported.
- Files are stored on a shared disk. For several servers, replace `storage.py` with object storage.
- API keys identify people but do not give different permissions.
