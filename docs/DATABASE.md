# Database schema

```mermaid
erDiagram
    documents ||--o{ pages : contains
    documents ||--o{ invoices : contains
    documents ||--o{ processing_events : records
    documents ||--o{ search_chunks : indexes
    invoices ||--o{ line_items : has
    invoices ||--o{ validation_issues : has
    invoices ||--o{ corrections : has
    invoices ||--o{ search_chunks : indexes

    documents {
        uuid id PK
        string filename
        string sha256 UK
        string kind
        string status
        string stage
        int page_count
        int pages_done
        int attempts
        string error_code
        datetime heartbeat_at
    }
    pages {
        int id PK
        uuid document_id FK
        int number
        string source
        text text
        float confidence
    }
    invoices {
        uuid id PK
        uuid document_id FK
        int page_start
        int page_end
        string invoice_number
        date invoice_date
        string supplier_name
        string customer_name
        string currency
        numeric subtotal
        numeric discount
        numeric shipping
        numeric tax
        numeric total
        json field_meta
        string status
        int version
    }
    line_items {
        int id PK
        uuid invoice_id FK
        text description
        numeric quantity
        numeric unit_price
        numeric amount
    }
    validation_issues {
        int id PK
        uuid invoice_id FK
        string code
        string severity
        string field
        string expected
        string actual
    }
    corrections {
        int id PK
        uuid invoice_id FK
        string field
        text old_value
        text new_value
        string corrected_by
    }
    processing_events {
        int id PK
        uuid document_id FK
        string stage
        text message
        int duration_ms
    }
    search_chunks {
        int id PK
        uuid document_id FK
        uuid invoice_id FK
        text content
        vector embedding
    }
    cross_checks {
        uuid id PK
        json left_documents
        json right_documents
        json summary
        json results
    }
```

## Notes

- **Money** is stored as `NUMERIC(18, 4)`, never as a floating point number.
- **`field_meta`** holds the confidence, source, page and evidence of each extracted value.
- **`number_key` and `supplier_key`** on `invoices` are normalised copies for finding duplicates. They ignore
  case, punctuation and legal suffixes, and treat `I` and `1` as equal.
- **`sha256`** is unique, so the same file is never processed twice.
- **Deleting a document** removes everything that belongs to it through foreign keys.
- **Cross-check results** are stored as they were at the time. They do not change when an invoice is corrected
  later.

## Indexes for search

| Index | Purpose |
|---|---|
| GIN on `to_tsvector('simple', content)` | Keyword search in any language |
| HNSW on `embedding` with cosine distance | Semantic search |
| B-tree on number, supplier with total, date and status | Duplicates and filters |

Migrations are in `backend/migrations`. Run them with `alembic upgrade head` in the `backend` folder.
Development does this on its own when the API starts.
