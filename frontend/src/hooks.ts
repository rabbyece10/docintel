import { useCallback, useEffect, useRef, useState } from "react";
import { errorText } from "./format";

interface Loaded<T> {
  data: T | null;
  error: string | null;
  reload: () => void;
}

/**
 * Load data when `key` changes. While `refreshEvery` returns a number, load again after that many
 * milliseconds. Answers that arrive after the key has changed are ignored.
 */
export function useLoad<T>(
  key: string,
  load: (signal: AbortSignal) => Promise<T>,
  refreshEvery?: (data: T) => number | null,
): Loaded<T> {
  const [state, setState] = useState<{ key: string; data: T | null; error: string | null }>({
    key,
    data: null,
    error: null,
  });
  const [round, setRound] = useState(0);
  const latest = useRef({ load, refreshEvery });
  latest.current = { load, refreshEvery };

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    latest.current
      .load(controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setState({ key, data, error: null });
        const wait = latest.current.refreshEvery?.(data);
        if (wait) timer = setTimeout(() => setRound((r) => r + 1), wait);
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setState((old) => ({ ...old, key, error: errorText(error) }));
      });
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [key, round]);

  const reload = useCallback(() => setRound((r) => r + 1), []);
  const current = state.key === key;
  return { data: current ? state.data : null, error: current ? state.error : null, reload };
}
