import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { api, type UploadResult } from "../api";
import { UploadTray } from "./UploadTray";

const choose = async (count: number) => {
  const files = Array.from({ length: count }, (_, i) => new File(["x"], `${i}.pdf`));
  await userEvent.upload(screen.getByLabelText("Choose files"), files);
};

const accepted = (files: File[]): UploadResult[] =>
  files.map((f) => ({ filename: f.name, outcome: "accepted", document_id: "d", message: null }));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

test("many files are sent in batches", async () => {
  const upload = vi.spyOn(api, "upload").mockImplementation(async (files) => accepted(files));
  const onUploaded = vi.fn();
  render(<UploadTray onUploaded={onUploaded} />);
  await choose(45);
  expect(await screen.findByText("45 files added to the queue.")).toBeTruthy();
  expect(upload.mock.calls.map(([files]) => files.length)).toEqual([20, 20, 5]);
  expect(onUploaded).toHaveBeenCalledTimes(3);
});

test("refused files are named with the reason", async () => {
  vi.spyOn(api, "upload").mockResolvedValue([
    { filename: "0.pdf", outcome: "rejected", document_id: null, message: "The file is empty." },
  ]);
  render(<UploadTray onUploaded={vi.fn()} />);
  await choose(1);
  expect(await screen.findByText("0.pdf: The file is empty.")).toBeTruthy();
});
