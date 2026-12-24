import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { api, ApiError, type InvoiceDetail } from "../api";
import { InvoiceForm } from "./InvoiceForm";

const invoice: InvoiceDetail = {
  id: "i1", document_id: "d1", position: 0, page_start: 1, page_end: 1, filename: "a.pdf",
  invoice_number: "A-1", invoice_date: "2026-11-02", supplier_name: "Acme Ltd", customer_name: null,
  currency: "USD", subtotal: "100.00", discount: null, shipping: null, tax: "15.00", total: "120.00",
  status: "needs_review", version: 3, corrections: [],
  line_items: [{ description: "Desk", quantity: "1", unit_price: "100.00", amount: "100.00" }],
  field_meta: { total: { confidence: 0.85, source: "rules", page: 2 } },
  issues: [
    {
      code: "total_mismatch", severity: "error", field: "total", message: "The amounts do not add up.",
      expected: "115.00", actual: "120.00", related_document_id: null,
    },
  ],
};

const onSaved = vi.fn();
const onPage = vi.fn();

beforeEach(() => {
  render(
    <MemoryRouter>
      <InvoiceForm invoice={invoice} onSaved={onSaved} onPage={onPage} />
    </MemoryRouter>,
  );
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  onSaved.mockClear();
});

test("a suggested value is saved together with the version", async () => {
  const correct = vi.spyOn(api, "correct").mockResolvedValue({ ...invoice, total: "115.00" });
  await userEvent.click(screen.getByRole("button", { name: "Use 115.00" }));
  await userEvent.click(screen.getByRole("button", { name: "Save corrections" }));
  expect(correct).toHaveBeenCalledWith("i1", { version: 3, total: "115.00" });
  expect(onSaved).toHaveBeenCalled();
});

test("an emptied field is sent as null and rows are sent as a whole", async () => {
  const correct = vi.spyOn(api, "correct").mockResolvedValue(invoice);
  await userEvent.clear(screen.getByLabelText("Tax"));
  await userEvent.type(screen.getByLabelText("Description, line 1"), " lamp");
  await userEvent.click(screen.getByRole("button", { name: "Save corrections" }));
  expect(correct).toHaveBeenCalledWith("i1", {
    version: 3,
    tax: null,
    line_items: [{ description: "Desk lamp", quantity: "1", unit_price: "100.00", amount: "100.00" }],
  });
});

test("text in an amount cannot be saved", async () => {
  await userEvent.type(screen.getByLabelText("Total"), "abc");
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Save corrections" }).disabled).toBe(true);
});

test("a conflict is explained and keeps the typed values", async () => {
  vi.spyOn(api, "correct").mockRejectedValue(new ApiError(409, "Someone else changed this invoice."));
  await userEvent.type(screen.getByLabelText("Customer"), "Globex");
  await userEvent.click(screen.getByRole("button", { name: "Save corrections" }));
  expect((await screen.findByRole("alert")).textContent).toContain("Your changes were not saved");
  expect(screen.getByLabelText<HTMLInputElement>("Customer").value).toBe("Globex");
});

test("the source link opens the page the value came from", async () => {
  await userEvent.click(screen.getByRole("button", { name: "Page 2, 85% sure" }));
  expect(onPage).toHaveBeenCalledWith(2);
});
