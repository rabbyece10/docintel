import { useEffect, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { api, type DocumentDetail, type InvoiceDetail } from "../api";
import { InvoiceForm } from "../components/InvoiceForm";
import { PageViewer } from "../components/PageViewer";
import { StatusTag } from "../components/StatusTag";
import { errorText, formatDuration, plural } from "../format";
import { useLoad } from "../hooks";
import { Progress } from "./DocumentsPage";

export function DocumentPage() {
  const { documentId = "" } = useParams();
  const { data, error, reload } = useLoad(
    documentId,
    (signal) => api.document(documentId, signal),
    (document) => (document.status === "queued" || document.status === "processing" ? 1000 : null),
  );
  if (error) return <p className="empty">{error}</p>;
  if (!data) return <p className="empty">Loading the document.</p>;
  return <Review document={data} reload={reload} />;
}

function Review({ document, reload }: { document: DocumentDetail; reload: () => void }) {
  const [params, setParams] = useSearchParams();
  const waiting = document.invoices.filter((i) => i.status === "needs_review");
  const selected =
    document.invoices.find((i) => i.id === params.get("invoice")) ?? waiting[0] ?? document.invoices[0];
  const [page, setPage] = useState(Number(params.get("page")) || selected?.page_start || 1);
  const next = waiting.find((i) => i.position > (selected?.position ?? -1)) ?? waiting.find((i) => i !== selected);

  function open(id: string) {
    setParams({ invoice: id }, { replace: true });
    setPage(document.invoices.find((i) => i.id === id)?.page_start ?? 1);
  }

  return (
    <div className="review">
      <DocumentHeader document={document} reload={reload} />
      {document.invoices.length > 1 && (
        <div className="picker">
          <label className="inline">
            Invoice
            <select value={selected?.id} onChange={(event) => open(event.target.value)}>
              {document.invoices.map((invoice) => (
                <option key={invoice.id} value={invoice.id}>
                  {invoice.position + 1}. {invoice.invoice_number ?? "No number"},{" "}
                  {invoice.supplier_name ?? "unknown supplier"}
                  {invoice.status === "needs_review" ? " (needs review)" : ""}
                </option>
              ))}
            </select>
          </label>
          <span>{waiting.length ? `${waiting.length} left to review` : "Nothing left to review"}</span>
          {next && <button onClick={() => open(next.id)}>Next to review</button>}
        </div>
      )}
      <div className="review-columns">
        {document.page_count > 0 && document.status !== "failed" && (
          <PageViewer document={document} page={page} onPage={setPage} />
        )}
        {selected ? (
          <Invoice key={selected.id} id={selected.id} onSaved={reload} onPage={setPage} />
        ) : (
          <Log document={document} />
        )}
      </div>
    </div>
  );
}

function Invoice(props: { id: string; onSaved: () => void; onPage: (page: number) => void }) {
  const { data, error } = useLoad(props.id, (signal) => api.invoice(props.id, signal));
  const [saved, setSaved] = useState<InvoiceDetail | null>(null);
  const invoice = saved ?? data;
  useEffect(() => setSaved(null), [data]);

  if (error) return <p className="empty">{error}</p>;
  if (!invoice) return <p className="empty">Loading the invoice.</p>;
  return (
    <InvoiceForm
      key={`${invoice.id}-${invoice.version}`}
      invoice={invoice}
      onPage={props.onPage}
      onSaved={(updated) => {
        setSaved(updated);
        props.onSaved();
      }}
    />
  );
}

function DocumentHeader({ document, reload }: { document: DocumentDetail; reload: () => void }) {
  const navigate = useNavigate();
  const [problem, setProblem] = useState<string | null>(null);
  const active = document.status === "queued" || document.status === "processing";

  async function attempt(action: () => Promise<unknown>, done: () => void) {
    setProblem(null);
    try {
      await action();
      done();
    } catch (error) {
      setProblem(errorText(error));
    }
  }

  function readAgain() {
    const question = "Read this file again? Manual corrections in this document will be lost.";
    if (window.confirm(question)) {
      void attempt(() => api.reprocess(document.id, { read_again: true, discard_corrections: true }), reload);
    }
  }

  function remove() {
    if (window.confirm(`Delete "${document.filename}" and everything read from it? This cannot be undone.`)) {
      void attempt(() => api.deleteDocument(document.id), () => navigate("/"));
    }
  }

  return (
    <header className="document-head">
      <div>
        <h1>{document.filename}</h1>
        <p>
          <StatusTag status={document.status} />{" "}
          {active ? (
            <Progress document={document} />
          ) : (
            document.error_message ??
            `${plural(document.page_count, "page")} read in ${formatDuration(document.processing_ms)}`
          )}
        </p>
        {problem && <p className="error-text">{problem}</p>}
      </div>
      <div className="actions">
        <button onClick={readAgain} disabled={active}>
          Read again
        </button>
        <button className="danger" onClick={remove} disabled={active}>
          Delete
        </button>
      </div>
    </header>
  );
}

function Log({ document }: { document: DocumentDetail }) {
  return (
    <section className="log">
      <h2>Processing history</h2>
      {document.events.length === 0 && <p>The document is waiting for its turn.</p>}
      <ol>
        {document.events.map((event, index) => (
          <li key={index} className={event.level === "info" ? "" : "error-text"}>
            {event.message} <span>{formatDuration(event.duration_ms)}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}
