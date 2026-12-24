import { useState } from "react";
import { Link } from "react-router";
import { api, type CrossCheck, type CrossCheckRow, type DocumentRow } from "../api";
import { errorText, fieldLabel, formatAmount, plural } from "../format";
import { useLoad } from "../hooks";

const STATUS: Record<CrossCheckRow["status"], string> = {
  mismatch: "Different",
  only_left: "Only in the first set",
  only_right: "Only in the second set",
  match: "Same",
};
const AMOUNTS = new Set(["subtotal", "tax", "total"]);
const ORDER = ["mismatch", "only_left", "only_right", "match"] as const;

export function CrossCheckPage() {
  const { data, error } = useLoad("finished", async (signal) => {
    const [done, review] = await Promise.all(
      ["completed", "needs_review"].map((status) => api.documents({ status, limit: 200 }, signal)),
    );
    return [...done!.items, ...review!.items]
      .filter((d) => d.invoice_count > 0)
      .sort((a, b) => a.filename.localeCompare(b.filename));
  });
  const [left, setLeft] = useState<string[]>([]);
  const [right, setRight] = useState<string[]>([]);
  const [result, setResult] = useState<CrossCheck | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function compare() {
    setBusy(true);
    setProblem(null);
    try {
      setResult(await api.crossCheck(left, right));
    } catch (failure) {
      setProblem(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page">
      <h1>Cross-check</h1>
      <p className="lead">
        Compare two sets of documents, for example a PDF bundle with the Excel register. Invoices are matched by number,
        then by supplier, date and total.
      </p>
      {error && <p className="error-text">{error}</p>}
      {data && data.length < 2 && <p className="empty">Upload at least two documents with invoices first.</p>}
      {data && data.length >= 2 && (
        <>
          <div className="sides">
            <Side title="First set" documents={data} chosen={left} blocked={right} onChange={setLeft} />
            <Side title="Second set" documents={data} chosen={right} blocked={left} onChange={setRight} />
          </div>
          <button className="primary" disabled={!left.length || !right.length || busy} onClick={() => void compare()}>
            Compare
          </button>
        </>
      )}
      {problem && <p className="error-text">{problem}</p>}
      {result && <Result key={result.id} check={result} />}
    </div>
  );
}

interface SideProps {
  title: string;
  documents: DocumentRow[];
  chosen: string[];
  blocked: string[];
  onChange: (ids: string[]) => void;
}

function Side({ title, documents, chosen, blocked, onChange }: SideProps) {
  return (
    <fieldset className="side">
      <legend>{title}</legend>
      {documents.map((document) => (
        <label key={document.id}>
          <input
            type="checkbox"
            checked={chosen.includes(document.id)}
            disabled={blocked.includes(document.id)}
            onChange={(event) =>
              onChange(event.target.checked ? [...chosen, document.id] : chosen.filter((id) => id !== document.id))
            }
          />
          <span>{document.filename}</span>
          <small>{plural(document.invoice_count, "invoice")}</small>
        </label>
      ))}
    </fieldset>
  );
}

function Result({ check }: { check: CrossCheck }) {
  const first = ORDER.find((status) => check.summary[status] > 0) ?? "match";
  const [shown, setShown] = useState<CrossCheckRow["status"]>(first);
  const rows = check.results.filter((row) => row.status === shown);
  return (
    <section className="check-result" aria-label="Result">
      <div className="tabs" role="group" aria-label="Result type">
        {ORDER.map((status) => (
          <button key={status} aria-pressed={shown === status} onClick={() => setShown(status)}>
            {STATUS[status]} ({check.summary[status]})
          </button>
        ))}
      </div>
      {rows.length === 0 ? (
        <p className="empty">No invoices in this group.</p>
      ) : (
        <div className="table-scroll">
          <table className="list">
            <thead>
              <tr>
                <th>Invoice</th>
                <th>Supplier</th>
                <th>First set</th>
                <th>Second set</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <CheckRow key={index} row={row} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function CheckRow({ row }: { row: CrossCheckRow }) {
  const differences = row.fields.filter((field) => field.result === "different");
  const side = (name: "left" | "right") => {
    const invoice = row[name];
    if (!invoice) return "Not found";
    return (
      <>
        <Link to={`/documents/${invoice.document_id}?invoice=${invoice.invoice_id}`}>
          {invoice.filename}, page {invoice.page}
        </Link>
        {differences.length === 0 && <div>{formatAmount(invoice.total)}</div>}
        {differences.map((field) => (
          <div key={field.field} className="difference">
            {fieldLabel(field.field)}:{" "}
            <strong>{AMOUNTS.has(field.field) ? formatAmount(field[name]) : (field[name] ?? "empty")}</strong>
          </div>
        ))}
      </>
    );
  };
  return (
    <tr>
      <td>{row.invoice_number ?? "No number"}</td>
      <td>{row.supplier_name ?? "Unknown"}</td>
      <td>{side("left")}</td>
      <td>{side("right")}</td>
    </tr>
  );
}
