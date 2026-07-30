import { useCallback, useEffect, useRef, useState } from "react";

/** Poll fetcher every intervalMs (null = fetch once). Backs off to 15s while erroring. */
export function usePoll<T>(
  fetcher: () => Promise<T>,
  intervalMs: number | null,
  deps: unknown[] = [],
) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  const load = useCallback(async () => {
    try {
      setData(await fetcherRef.current());
      setError(null);
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return false;
    }
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    const tick = async () => {
      const ok = await load();
      if (stopped || intervalMs == null) return;
      timer = window.setTimeout(tick, ok ? intervalMs : Math.max(intervalMs, 15000));
    };
    setData(null);
    setError(null);
    void tick();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intervalMs, load, ...deps]);

  return { data, error, loading: data === null && error === null, refresh: load };
}
