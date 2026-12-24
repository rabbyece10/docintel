import { useEffect, useState } from "react";
import { api, type DocumentRow } from "../api";
import { useLoad } from "../hooks";

interface Props {
  document: DocumentRow;
  page: number;
  onPage: (page: number) => void;
}

/** Shows the original page, so the reviewer can compare it with the extracted values. */
export function PageViewer({ document, page, onPage }: Props) {
  const isSheet = ["xlsx", "xls", "csv"].includes(document.kind);
  const [asText, setAsText] = useState(isSheet);

  return (
    <section className="viewer" aria-label="Original page">
      <div className="viewer-bar">
        <button onClick={() => onPage(page - 1)} disabled={page <= 1}>
          Previous
        </button>
        <span>
          Page {page} of {document.page_count}
        </span>
        <button onClick={() => onPage(page + 1)} disabled={page >= document.page_count}>
          Next
        </button>
        {!isSheet && (
          <label className="switch">
            <input type="checkbox" checked={asText} onChange={(e) => setAsText(e.target.checked)} />
            Show recognised text
          </label>
        )}
      </div>
      {asText ? <PageText id={document.id} page={page} /> : <PageImage id={document.id} page={page} />}
    </section>
  );
}

function PageText({ id, page }: { id: string; page: number }) {
  const { data, error } = useLoad(`text-${id}-${page}`, (signal) => api.pageText(id, page, signal));
  if (error) return <p className="empty">{error}</p>;
  if (!data) return <p className="empty">Loading the text.</p>;
  return (
    <figure className="page-text">
      {data.sheet && <figcaption>Sheet: {data.sheet}</figcaption>}
      <pre>{data.error ?? (data.text || "This page has no text.")}</pre>
    </figure>
  );
}

function PageImage({ id, page }: { id: string; page: number }) {
  const { data, error } = useLoad(`image-${id}-${page}`, (signal) => api.pageImage(id, page, signal));
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    if (!data) return;
    const created = URL.createObjectURL(data);
    setUrl(created);
    return () => URL.revokeObjectURL(created);
  }, [data]);

  if (error) return <p className="empty">{error}</p>;
  if (!data || !url) return <p className="empty">Loading the page.</p>;
  return <img className="page-image" src={url} alt={`Page ${page} of the original document`} />;
}
