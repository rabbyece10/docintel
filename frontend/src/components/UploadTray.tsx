import { useRef, useState, type DragEvent } from "react";
import { api, type UploadResult } from "../api";
import { errorText, plural } from "../format";

const ACCEPT = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv";
const BATCH = 20;

export function UploadTray({ onUploaded }: { onUploaded: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<UploadResult[]>([]);

  async function upload(files: File[]) {
    if (!files.length || busy) return;
    setError(null);
    setResults([]);
    const all: UploadResult[] = [];
    try {
      for (let start = 0; start < files.length; start += BATCH) {
        setBusy(`Uploading ${Math.min(start + BATCH, files.length)} of ${files.length}`);
        all.push(...(await api.upload(files.slice(start, start + BATCH))));
        setResults([...all]);
        onUploaded();
      }
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(null);
      if (input.current) input.current.value = "";
    }
  }

  function drop(event: DragEvent) {
    event.preventDefault();
    setOver(false);
    void upload([...event.dataTransfer.files]);
  }

  const accepted = results.filter((r) => r.outcome === "accepted").length;
  const others = results.filter((r) => r.outcome !== "accepted");

  return (
    <section
      className={`tray ${over ? "tray-over" : ""}`}
      aria-label="Upload documents"
      onDragOver={(event) => {
        event.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={drop}
    >
      <div>
        <h2>Drop invoices and receipts here</h2>
        <p>PDF, JPG, PNG, TIFF, XLSX, XLS or CSV. A PDF may hold many invoices.</p>
      </div>
      <label className="button primary">
        {busy ?? "Choose files"}
        <input
          ref={input}
          type="file"
          multiple
          accept={ACCEPT}
          disabled={busy !== null}
          onChange={(event) => void upload([...(event.target.files ?? [])])}
        />
      </label>
      <div className="tray-result" role="status">
        {error && <p className="error-text">{error}</p>}
        {accepted > 0 && <p>{plural(accepted, "file")} added to the queue.</p>}
        {others.map((result, index) => (
          <p key={index} className={result.outcome === "rejected" ? "error-text" : ""}>
            {result.filename}: {result.message}
          </p>
        ))}
      </div>
    </section>
  );
}
