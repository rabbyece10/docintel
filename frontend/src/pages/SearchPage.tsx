import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { api, type SearchHit } from "../api";
import { StatusTag } from "../components/StatusTag";
import { errorText, formatAmount, plural } from "../format";
import { useLoad } from "../hooks";

const FILTERS = ["supplier", "customer", "currency", "status", "date_from", "date_to", "min_total", "max_total"];
const MODES = [
  ["hybrid", "Words and meaning"],
  ["keyword", "Exact words"],
  ["semantic", "Meaning only"],
];

export function SearchPage() {
  const [params, setParams] = useSearchParams();
  const query = params.get("q") ?? "";
  const current = Object.fromEntries(params);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const entries = [...new FormData(event.currentTarget)].map(([k, v]) => [k, String(v).trim()] as const);
    setParams(Object.fromEntries(entries.filter(([, value]) => value)));
  }

  return (
    <div className="page">
      <h1>Search</h1>
      <form className="search" onSubmit={submit} key={params.toString()}>
        <div className="search-line">
          <label>
            <span className="visually-hidden">Search for</span>
            <input
              name="q"
              type="search"
              defaultValue={query}
              minLength={2}
              required
              autoFocus
              placeholder="Invoice number, supplier, product, or a description such as shipping costs"
            />
          </label>
          <label>
            <span className="visually-hidden">Search by</span>
            <select name="mode" defaultValue={current.mode ?? "hybrid"}>
              {MODES.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <button className="primary">Search</button>
        </div>
        <details open={FILTERS.some((name) => current[name])}>
          <summary>Filters</summary>
          <div className="filter-grid">
            <Text name="supplier" label="Supplier" values={current} />
            <Text name="customer" label="Customer" values={current} />
            <Text name="currency" label="Currency" values={current} pattern="[A-Za-z]{3}" title="Three letters, such as USD" />
            <label>
              Status
              <select name="status" defaultValue={current.status ?? ""}>
                <option value="">Any</option>
                <option value="valid">Checked</option>
                <option value="needs_review">Needs review</option>
                <option value="approved">Approved</option>
              </select>
            </label>
            <Text name="date_from" label="Dated from" values={current} type="date" />
            <Text name="date_to" label="Dated until" values={current} type="date" />
            <Text name="min_total" label="Total from" values={current} inputMode="decimal" pattern="\d+(\.\d+)?" title="A number such as 1250.50" />
            <Text name="max_total" label="Total up to" values={current} inputMode="decimal" pattern="\d+(\.\d+)?" title="A number such as 1250.50" />
          </div>
        </details>
      </form>
      {query.length >= 2 ? <Results params={current} /> : <ExportHint />}
    </div>
  );
}

type TextProps = { name: string; label: string; values: Record<string, string> } & React.ComponentProps<"input">;

function Text({ name, label, values, ...rest }: TextProps) {
  return (
    <label>
      {label}
      <input name={name} defaultValue={values[name] ?? ""} {...rest} />
    </label>
  );
}

function Results({ params }: { params: Record<string, string> }) {
  const { data, error } = useLoad(JSON.stringify(params), (signal) => api.search({ ...params, limit: 50 }, signal));
  if (error) return <p className="error-text">{error}</p>;
  if (!data) return <p className="empty">Searching.</p>;
  if (!data.items.length) {
    return <p className="empty">Nothing found. Try fewer words, or search by meaning.</p>;
  }
  return (
    <>
      <p>{plural(data.total, "result")}</p>
      <ul className="hits">
        {data.items.map((hit) => (
          <Hit key={`${hit.document_id}-${hit.invoice?.id ?? hit.page_number}`} hit={hit} />
        ))}
      </ul>
    </>
  );
}

function Hit({ hit }: { hit: SearchHit }) {
  const { invoice } = hit;
  const query = invoice ? `invoice=${invoice.id}` : `page=${hit.page_number ?? 1}`;
  const title = invoice ? `${invoice.supplier_name ?? "Unknown supplier"}, ${invoice.invoice_number ?? "no number"}` : hit.filename;
  return (
    <li>
      <div className="hit-head">
        <Link to={`/documents/${hit.document_id}?${query}`}>{title}</Link>
        {invoice && <StatusTag status={invoice.status} />}
        {invoice && <strong>{formatAmount(invoice.total, invoice.currency)}</strong>}
      </div>
      <p>{hit.snippet}</p>
      <p className="hit-source">
        {hit.filename}, page {hit.page_number}. Found by {hit.matched_by.map((m) => (m === "keyword" ? "words" : "meaning")).join(" and ")}.
      </p>
    </li>
  );
}

function ExportHint() {
  const [problem, setProblem] = useState<string | null>(null);

  async function download() {
    try {
      const url = URL.createObjectURL(await api.exportInvoices({}));
      const link = Object.assign(document.createElement("a"), { href: url, download: "invoices.csv" });
      link.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      setProblem(errorText(error));
    }
  }

  return (
    <div className="empty">
      <p>Search every invoice and page that has been processed, or take all invoices with you.</p>
      <button onClick={() => void download()}>Download all invoices as CSV</button>
      {problem && <p className="error-text">{problem}</p>}
    </div>
  );
}
