import { useState } from "react";
import { Link } from "react-router";
import { api, ApiError, type InvoiceDetail, type Issue, type LineItem } from "../api";
import { errorText, fieldLabel, formatTime } from "../format";
import { StatusTag } from "./StatusTag";

const DETAILS = ["supplier_name", "customer_name", "invoice_number", "invoice_date", "currency"] as const;
const AMOUNTS = ["subtotal", "discount", "shipping", "tax", "total"] as const;
const COLUMNS = ["description", "quantity", "unit_price", "amount"] as const;
const COLUMN_LABELS = { description: "Description", quantity: "Quantity", unit_price: "Unit price", amount: "Amount" };
const NUMBER = /^-?\d{1,14}(\.\d{1,4})?$/;

type FieldName = (typeof DETAILS)[number] | (typeof AMOUNTS)[number];
type Fields = Record<FieldName, string>;
type Row = Record<keyof LineItem, string>;

interface Props {
  invoice: InvoiceDetail;
  onSaved: (invoice: InvoiceDetail) => void;
  onPage: (page: number) => void;
}

/** Edit one invoice. Give it a `key` with the id and version, so it restarts with fresh values. */
export function InvoiceForm({ invoice, onSaved, onPage }: Props) {
  const original = toFields(invoice);
  const originalRows = invoice.line_items.map(toRow);
  const [fields, setFields] = useState(original);
  const [rows, setRows] = useState(originalRows);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const changedFields = [...DETAILS, ...AMOUNTS].filter((name) => fields[name] !== original[name]);
  const rowsChanged = JSON.stringify(rows) !== JSON.stringify(originalRows);
  const changed = changedFields.length > 0 || rowsChanged;
  const badAmounts = AMOUNTS.filter((name) => fields[name] && !NUMBER.test(fields[name]));
  const badRows = rows.some((row) => COLUMNS.slice(1).some((c) => row[c] && !NUMBER.test(row[c])));
  const general = invoice.issues.filter((i) => !i.field || i.field === "line_items");

  async function run(action: () => Promise<InvoiceDetail>) {
    setBusy(true);
    setProblem(null);
    try {
      onSaved(await action());
    } catch (error) {
      const outdated = error instanceof ApiError && error.status === 409;
      setProblem(outdated ? `${error.message} Your changes were not saved.` : errorText(error));
      setBusy(false);
    }
  }

  function save() {
    const changes: Record<string, unknown> = { version: invoice.version };
    for (const name of changedFields) changes[name] = fields[name].trim() || null;
    if (rowsChanged) {
      changes.line_items = rows.map((row) =>
        Object.fromEntries(COLUMNS.map((column) => [column, row[column].trim() || null])),
      );
    }
    void run(() => api.correct(invoice.id, changes));
  }

  const field = (name: FieldName, numeric = false) => (
    <Field
      key={name}
      name={name}
      value={fields[name]}
      numeric={numeric}
      edited={fields[name] !== original[name]}
      invoice={invoice}
      invalid={badAmounts.includes(name as (typeof AMOUNTS)[number])}
      onChange={(value) => setFields({ ...fields, [name]: value })}
      onPage={onPage}
    />
  );

  return (
    <form
      className="invoice"
      onSubmit={(event) => {
        event.preventDefault();
        save();
      }}
    >
      <header className="invoice-head">
        <h2>{invoice.invoice_number ?? "Invoice without a number"}</h2>
        <StatusTag status={invoice.status} />
      </header>

      <fieldset disabled={busy}>
        <div className="fields">{DETAILS.map((name) => field(name))}</div>

        <h3>Line items</h3>
        {general.map((issue, index) => (
          <Mark key={index} issue={issue} />
        ))}
        <LineItems rows={rows} onChange={setRows} />

        <div className="fields totals">{AMOUNTS.map((name) => field(name, true))}</div>
      </fieldset>

      <footer className="invoice-actions">
        {problem && (
          <p className="error-text" role="alert">
            {problem}
          </p>
        )}
        {badRows && <p className="error-text">Quantities, prices and amounts must be numbers such as 1250.50.</p>}
        <button className="primary" disabled={!changed || busy || badAmounts.length > 0 || badRows}>
          Save corrections
        </button>
        <button
          type="button"
          disabled={changed || busy || invoice.status === "approved"}
          onClick={() => void run(() => api.approve(invoice.id, invoice.version))}
        >
          Approve
        </button>
        {changed && (
          <button
            type="button"
            className="quiet"
            onClick={() => {
              setFields(original);
              setRows(originalRows);
            }}
          >
            Undo changes
          </button>
        )}
      </footer>

      {invoice.corrections.length > 0 && <History invoice={invoice} />}
    </form>
  );
}

interface FieldProps {
  name: FieldName;
  value: string;
  numeric: boolean;
  edited: boolean;
  invalid: boolean;
  invoice: InvoiceDetail;
  onChange: (value: string) => void;
  onPage: (page: number) => void;
}

function Field({ name, value, numeric, edited, invalid, invoice, onChange, onPage }: FieldProps) {
  const issues = invoice.issues.filter((issue) => issue.field === name);
  const meta = invoice.field_meta[name];
  const id = `field-${name}`;
  return (
    <div className={`field ${numeric ? "field-number" : ""} ${edited ? "field-edited" : ""}`}>
      <label htmlFor={id}>{fieldLabel(name)}</label>
      <input
        id={id}
        value={value}
        type={name === "invoice_date" ? "date" : "text"}
        inputMode={numeric ? "decimal" : undefined}
        maxLength={name === "currency" ? 3 : undefined}
        placeholder={name === "discount" || name === "shipping" ? "None" : "Not found"}
        aria-invalid={invalid || issues.length > 0}
        aria-describedby={issues.length ? `${id}-issues` : undefined}
        onChange={(event) => onChange(name === "currency" ? event.target.value.toUpperCase() : event.target.value)}
      />
      {meta?.source === "manual" ? (
        <span className="origin">Corrected by hand</span>
      ) : meta?.page ? (
        <button type="button" className="origin" onClick={() => onPage(meta.page!)}>
          Page {meta.page}, {Math.round(meta.confidence * 100)}% sure
        </button>
      ) : (
        <span />
      )}
      <div id={`${id}-issues`} className="field-issues">
        {invalid && <p className="error-text">Enter a number such as 1250.50.</p>}
        {issues.map((issue, index) => (
          <Mark key={index} issue={issue} onUse={numeric && !edited ? onChange : undefined} />
        ))}
      </div>
    </div>
  );
}

/** A reviewer's mark next to the value it is about, with a fix where there is one. */
function Mark({ issue, onUse }: { issue: Issue; onUse?: (value: string) => void }) {
  return (
    <p className={`mark mark-${issue.severity}`}>
      {issue.message}
      {issue.expected && ` Calculated ${issue.expected}, printed ${issue.actual}.`}
      {issue.expected && onUse && (
        <button type="button" onClick={() => onUse(issue.expected!)}>
          Use {issue.expected}
        </button>
      )}
      {issue.related_document_id && (
        <Link to={`/documents/${issue.related_document_id}`}>Open the other document</Link>
      )}
    </p>
  );
}

function LineItems({ rows, onChange }: { rows: Row[]; onChange: (rows: Row[]) => void }) {
  const update = (index: number, column: keyof Row, value: string) =>
    onChange(rows.map((row, i) => (i === index ? { ...row, [column]: value } : row)));

  return (
    <div className="table-scroll">
      <table className="items">
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th key={column} className={column === "description" ? "" : "number"}>
                {COLUMN_LABELS[column]}
              </th>
            ))}
            <th>
              <span className="visually-hidden">Remove</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>
              {COLUMNS.map((column) => (
                <td key={column} className={column === "description" ? "" : "number"}>
                  <input
                    aria-label={`${COLUMN_LABELS[column]}, line ${index + 1}`}
                    value={row[column]}
                    title={row[column]}
                    inputMode={column === "description" ? undefined : "decimal"}
                    aria-invalid={column !== "description" && row[column] !== "" && !NUMBER.test(row[column])}
                    onChange={(event) => update(index, column, event.target.value)}
                  />
                </td>
              ))}
              <td>
                <button
                  type="button"
                  className="quiet"
                  aria-label={`Remove line ${index + 1}`}
                  onClick={() => onChange(rows.filter((_, i) => i !== index))}
                >
                  Remove
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <button
        type="button"
        className="quiet"
        onClick={() => onChange([...rows, { description: "", quantity: "", unit_price: "", amount: "" }])}
      >
        Add line
      </button>
    </div>
  );
}

function History({ invoice }: { invoice: InvoiceDetail }) {
  return (
    <details className="history">
      <summary>Changes ({invoice.corrections.length})</summary>
      <ul>
        {invoice.corrections.map((change, index) => (
          <li key={index}>
            <strong>{fieldLabel(change.field)}</strong>
            {change.field === "line_items" ? " edited" : ` ${change.old_value ?? "empty"} to ${change.new_value ?? "empty"}`}
            <span>
              {change.corrected_by}, {formatTime(change.created_at)}
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}

function toFields(invoice: InvoiceDetail): Fields {
  return Object.fromEntries([...DETAILS, ...AMOUNTS].map((name) => [name, invoice[name] ?? ""])) as Fields;
}

function toRow(item: LineItem): Row {
  return {
    description: item.description ?? "",
    quantity: item.quantity ?? "",
    unit_price: item.unit_price ?? "",
    amount: item.amount ?? "",
  };
}
