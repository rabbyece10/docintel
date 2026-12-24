/** Typed client for the REST API. Amounts are strings, so no cents are lost in JavaScript numbers. */

export type DocumentStatus = "queued" | "processing" | "completed" | "needs_review" | "failed";
export type InvoiceStatus = "valid" | "needs_review" | "approved";

export interface Paged<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface UploadResult {
  filename: string;
  outcome: "accepted" | "duplicate" | "rejected";
  document_id: string | null;
  message: string | null;
}

export interface DocumentRow {
  id: string;
  filename: string;
  kind: "pdf" | "image" | "xlsx" | "xls" | "csv";
  size_bytes: number;
  status: DocumentStatus;
  stage: string;
  page_count: number;
  pages_done: number;
  error_message: string | null;
  processing_ms: number | null;
  created_at: string;
  invoice_count: number;
  review_count: number;
}

export interface InvoiceSummary {
  id: string;
  document_id: string;
  position: number;
  page_start: number;
  page_end: number;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  currency: string | null;
  total: string | null;
  status: InvoiceStatus;
}

export interface ProcessingEvent {
  stage: string;
  level: "info" | "warning" | "error";
  message: string;
  duration_ms: number | null;
  created_at: string;
}

export interface DocumentDetail extends DocumentRow {
  invoices: InvoiceSummary[];
  events: ProcessingEvent[];
}

export interface LineItem {
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  amount: string | null;
}

export interface Issue {
  code: string;
  severity: "error" | "warning" | "info";
  field: string | null;
  message: string;
  expected: string | null;
  actual: string | null;
  related_document_id: string | null;
}

export interface Correction {
  field: string;
  old_value: string | null;
  new_value: string | null;
  corrected_by: string;
  created_at: string;
}

export interface InvoiceDetail extends InvoiceSummary {
  filename: string;
  subtotal: string | null;
  discount: string | null;
  shipping: string | null;
  tax: string | null;
  line_items: LineItem[];
  issues: Issue[];
  corrections: Correction[];
  field_meta: Record<string, { confidence: number; source: string; page: number | null }>;
  version: number;
}

export interface PageText {
  number: number;
  source: string;
  text: string;
  sheet: string | null;
  error: string | null;
}

export interface SearchHit {
  document_id: string;
  filename: string;
  page_number: number | null;
  invoice: InvoiceSummary | null;
  snippet: string;
  matched_by: ("keyword" | "semantic")[];
}

export interface CheckedField {
  field: string;
  left: string | null;
  right: string | null;
  result: "same" | "different" | "not_compared";
}

interface CheckedInvoice {
  invoice_id: string;
  document_id: string;
  filename: string;
  page: number;
  total: string | null;
}

export interface CrossCheckRow {
  status: "match" | "mismatch" | "only_left" | "only_right";
  invoice_number: string | null;
  supplier_name: string | null;
  matched_by: string | null;
  left: CheckedInvoice | null;
  right: CheckedInvoice | null;
  fields: CheckedField[];
}

export interface CrossCheck {
  id: string;
  left_documents: { id: string; filename: string }[];
  right_documents: { id: string; filename: string }[];
  summary: Record<CrossCheckRow["status"] | "left_total" | "right_total", number>;
  results: CrossCheckRow[];
  created_at: string;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

const KEY = "docintel-api-key";

export const apiKey = {
  get: () => sessionStorage.getItem(KEY) ?? "",
  set: (value: string) => sessionStorage.setItem(KEY, value),
};

type Params = Record<string, string | number | boolean | undefined>;

async function request(path: string, options: RequestInit = {}, params: Params = {}): Promise<Response> {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") query.set(name, String(value));
  }
  const headers = new Headers(options.headers);
  if (apiKey.get()) headers.set("X-API-Key", apiKey.get());
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}${query.size ? `?${query}` : ""}`, { ...options, headers });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "The server cannot be reached. Check that the API is running.");
  }
  if (response.ok) return response;
  if (response.status === 401) window.dispatchEvent(new Event("api-key-required"));
  throw new ApiError(response.status, await errorMessage(response));
}

async function errorMessage(response: Response): Promise<string> {
  const body = await response.json().catch(() => null);
  if (typeof body?.detail === "string") return body.detail;
  if (Array.isArray(body?.detail)) {
    return body.detail
      .map((e: { loc: string[]; msg: string }) => `${e.loc.at(-1)}: ${e.msg}`)
      .join(". ");
  }
  return `The request failed (${response.status}).`;
}

async function json<T>(path: string, options?: RequestInit, params?: Params): Promise<T> {
  return (await request(path, options, params)).json() as Promise<T>;
}

function send(method: string, body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

export const api = {
  upload(files: File[]): Promise<UploadResult[]> {
    const form = new FormData();
    for (const file of files) form.append("files", file);
    return json("/documents", { method: "POST", body: form });
  },
  documents: (params: Params, signal?: AbortSignal) =>
    json<Paged<DocumentRow>>("/documents", { signal }, params),
  document: (id: string, signal?: AbortSignal) => json<DocumentDetail>(`/documents/${id}`, { signal }),
  reprocess: (id: string, params: Params = {}) =>
    request(`/documents/${id}/reprocess`, { method: "POST" }, params),
  deleteDocument: (id: string) => request(`/documents/${id}`, { method: "DELETE" }),
  pageText: async (id: string, page: number, signal?: AbortSignal) =>
    (await json<Paged<PageText>>(`/documents/${id}/pages`, { signal }, { limit: 1, offset: page - 1 })).items[0],
  pageImage: async (id: string, page: number, signal?: AbortSignal) =>
    (await request(`/documents/${id}/pages/${page}/image`, { signal })).blob(),
  invoice: (id: string, signal?: AbortSignal) => json<InvoiceDetail>(`/invoices/${id}`, { signal }),
  correct: (id: string, changes: Record<string, unknown>) =>
    json<InvoiceDetail>(`/invoices/${id}`, send("PATCH", changes)),
  approve: (id: string, version: number) =>
    json<InvoiceDetail>(`/invoices/${id}/approve`, send("POST", { version })),
  exportInvoices: async (params: Params) => (await request("/invoices/export.csv", {}, params)).blob(),
  search: (params: Params, signal?: AbortSignal) => json<Paged<SearchHit>>("/search", { signal }, params),
  crossCheck: (left: string[], right: string[]) =>
    json<CrossCheck>("/cross-checks", send("POST", { left_document_ids: left, right_document_ids: right })),
};
