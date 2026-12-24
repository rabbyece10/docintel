import { useState } from "react";
import { Link } from "react-router";
import { api, type DocumentRow, type DocumentStatus } from "../api";
import { StatusTag } from "../components/StatusTag";
import { UploadTray } from "../components/UploadTray";
import { errorText, formatDuration, formatTime, plural } from "../format";
import { useLoad } from "../hooks";

const PAGE_SIZE = 25;
const FILTERS: [DocumentStatus | "", string][] = [
  ["", "All"],
  ["needs_review", "Needs review"],
  ["processing", "Processing"],
  ["completed", "Done"],
  ["failed", "Failed"],
];
const isActive = (d: DocumentRow) => d.status === "queued" || d.status === "processing";

export function DocumentsPage() {
  const [status, setStatus] = useState<DocumentStatus | "">("");
  const [filename, setFilename] = useState("");
  const [offset, setOffset] = useState(0);
  const params = { status, filename, limit: PAGE_SIZE, offset };
  const { data, error, reload } = useLoad(
    JSON.stringify(params),
    (signal) => api.documents(params, signal),
    (page) => (page.items.some(isActive) ? 1000 : null),
  );

  const show = (change: () => void) => {
    change();
    setOffset(0);
  };

  return (
    <div className="page">
      <h1>Documents</h1>
      <UploadTray onUploaded={reload} />

      <div className="filters">
        <div className="tabs" role="group" aria-label="Status">
          {FILTERS.map(([value, label]) => (
            <button key={value} aria-pressed={status === value} onClick={() => show(() => setStatus(value))}>
              {label}
            </button>
          ))}
        </div>
        <label className="inline">
          File name
          <input type="search" value={filename} onChange={(e) => show(() => setFilename(e.target.value))} />
        </label>
      </div>

      {error && <p className="error-text">{error}</p>}
      {data && data.items.length === 0 && (
        <p className="empty">
          {status || filename ? "No document matches these filters." : "No documents yet. Upload the first one above."}
        </p>
      )}
      {data && data.items.length > 0 && (
        <>
          <div className="table-scroll">
            <table className="list">
              <thead>
                <tr>
                  <th>File</th>
                  <th>Status</th>
                  <th>Result</th>
                  <th className="number">Pages</th>
                  <th className="number">Time</th>
                  <th>Uploaded</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((document) => (
                  <Row key={document.id} document={document} onChanged={reload} />
                ))}
              </tbody>
            </table>
          </div>
          <nav className="pager" aria-label="Pages of the list">
            <button disabled={offset === 0} onClick={() => setOffset(offset - PAGE_SIZE)}>
              Newer
            </button>
            <span>{plural(data.total, "document")}</span>
            <button disabled={offset + PAGE_SIZE >= data.total} onClick={() => setOffset(offset + PAGE_SIZE)}>
              Older
            </button>
          </nav>
        </>
      )}
    </div>
  );
}

function Row({ document, onChanged }: { document: DocumentRow; onChanged: () => void }) {
  const [problem, setProblem] = useState<string | null>(null);

  async function retry() {
    try {
      await api.reprocess(document.id);
      onChanged();
    } catch (error) {
      setProblem(errorText(error));
    }
  }

  return (
    <tr>
      <td className="filename">
        <Link to={`/documents/${document.id}`}>{document.filename}</Link>
      </td>
      <td>
        <StatusTag status={document.status} />
      </td>
      <td>
        {isActive(document) ? (
          <Progress document={document} />
        ) : document.status === "failed" ? (
          <>
            {problem ?? document.error_message}{" "}
            <button className="quiet" onClick={() => void retry()}>
              Try again
            </button>
          </>
        ) : (
          resultText(document)
        )}
      </td>
      <td className="number">{document.page_count || ""}</td>
      <td className="number">{formatDuration(document.processing_ms)}</td>
      <td>{formatTime(document.created_at)}</td>
    </tr>
  );
}

function resultText(document: DocumentRow): string {
  if (document.invoice_count === 0) return "No invoice data found";
  const found = plural(document.invoice_count, "invoice");
  return document.review_count ? `${found}, ${document.review_count} to review` : found;
}

export function Progress({ document }: { document: DocumentRow }) {
  if (document.status === "queued") return <>In the queue</>;
  if (document.stage !== "reading" || !document.page_count) {
    return <>{document.stage === "extracting" ? "Finding invoices" : "Checking the result"}</>;
  }
  return (
    <span className="progress">
      <progress value={document.pages_done} max={document.page_count} aria-label="Pages read" />
      {document.pages_done} of {document.page_count} pages
    </span>
  );
}
