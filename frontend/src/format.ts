export function formatAmount(value: string | null, currency?: string | null): string {
  if (value === null) return "Missing";
  const [whole = "", fraction = ""] = value.replace("-", "").split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const text = `${value.startsWith("-") ? "-" : ""}${grouped}${fraction ? `.${fraction}` : ""}`;
  return currency ? `${text} ${currency}` : text;
}

export function formatDuration(ms: number | null): string {
  if (ms === null) return "";
  if (ms < 1000) return `${ms} ms`;
  const seconds = ms / 1000;
  return seconds < 90 ? `${seconds.toFixed(1)} s` : `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`;
}

export function formatTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export const FIELD_LABELS: Record<string, string> = {
  invoice_number: "Invoice number",
  invoice_date: "Invoice date",
  supplier_name: "Supplier",
  customer_name: "Customer",
  currency: "Currency",
  subtotal: "Subtotal",
  discount: "Discount",
  shipping: "Shipping",
  tax: "Tax",
  total: "Total",
  line_items: "Line items",
  status: "Status",
};

export const fieldLabel = (name: string) => FIELD_LABELS[name] ?? name;

export const plural = (count: number, word: string) =>
  `${count.toLocaleString("en")} ${word}${count === 1 ? "" : "s"}`;

export const errorText = (error: unknown) =>
  error instanceof Error ? error.message : "Something went wrong.";
