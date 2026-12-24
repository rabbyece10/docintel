import { useEffect, useRef, type FormEvent } from "react";
import { apiKey } from "../api";

/** Asks for the API key when the server requires one. It is kept until the tab is closed. */
export function KeyPrompt() {
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const open = () => {
      if (!dialog.current?.open) dialog.current?.showModal();
    };
    window.addEventListener("api-key-required", open);
    return () => window.removeEventListener("api-key-required", open);
  }, []);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    apiKey.set(String(new FormData(event.currentTarget).get("key")).trim());
    window.location.reload();
  }

  return (
    <dialog ref={dialog} aria-labelledby="key-title">
      <form onSubmit={save} className="stack">
        <h2 id="key-title">Enter your API key</h2>
        <p>Your administrator gives you this key. It is forgotten when you close the tab.</p>
        <label>
          API key
          <input name="key" type="password" required autoComplete="off" />
        </label>
        <button className="primary">Continue</button>
      </form>
    </dialog>
  );
}
