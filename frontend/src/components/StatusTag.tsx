import type { DocumentStatus, InvoiceStatus } from "../api";

const LABELS: Record<DocumentStatus | InvoiceStatus, string> = {
  queued: "Waiting",
  processing: "Processing",
  completed: "Done",
  needs_review: "Needs review",
  failed: "Failed",
  valid: "Checked",
  approved: "Approved",
};

export function StatusTag({ status }: { status: DocumentStatus | InvoiceStatus }) {
  return <span className={`status status-${status}`}>{LABELS[status]}</span>;
}
