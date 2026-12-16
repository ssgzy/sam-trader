import { useCallback, useEffect, useRef, useState } from "react";
import type { SafetyEnvelope } from "../types/api";

function assertSafeEnvelope(payload: unknown): void {
  if (!payload || typeof payload !== "object") {
    throw new Error("Invalid JSON payload");
  }
  const obj = payload as Record<string, unknown>;
  if ("safety" in obj && obj.safety && typeof obj.safety === "object") {
    const s = obj.safety as SafetyEnvelope;
    const liveDisabled = s.liveTradingEnabled === false || s.liveTrading === false;
    const autoDisabled = s.autoExecutionEnabled === false || s.autoExecution === false;
    if (s.dryRun !== true || !liveDisabled || !autoDisabled || s.orderEndpointsExposed !== false) {
      throw new Error("Safety envelope assertion failed");
    }
  }
}

export async function fetchJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 10000);
  const onAbort = () => controller.abort();
  signal?.addEventListener("abort", onAbort);
  try {
    const response = await fetch(url, {
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller.signal,
    });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const payload: unknown = await response.json();
    assertSafeEnvelope(payload);
    return payload as T;
  } finally {
    window.clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
  }
}

export interface ApiHookState<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  updatedAt: string | null;
  refresh: () => void;
}

const GLOBAL_REFRESH_EVENT = "sam:global-refresh";

export function triggerGlobalApiRefresh(): void {
  window.dispatchEvent(new CustomEvent(GLOBAL_REFRESH_EVENT));
}

export function useApi<T>(url: string | null, pollMs = 60000): ApiHookState<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState<boolean>(Boolean(url));
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<string | null>(null);
  const mounted = useRef(true);

  const load = useCallback(async () => {
    if (!url) return;
    setLoading(true);
    try {
      const result = await fetchJson<T>(url);
      if (!mounted.current) return;
      setData(result);
      setError(null);
      setUpdatedAt(new Date().toISOString());
    } catch (err) {
      if (!mounted.current) return;
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, [url]);

  useEffect(() => {
    mounted.current = true;
    void load();
    const onGlobalRefresh = () => { void load(); };
    window.addEventListener(GLOBAL_REFRESH_EVENT, onGlobalRefresh);
    if (!url || pollMs <= 0) {
      return () => {
        mounted.current = false;
        window.removeEventListener(GLOBAL_REFRESH_EVENT, onGlobalRefresh);
      };
    }
    const id = window.setInterval(() => { void load(); }, pollMs);
    return () => {
      mounted.current = false;
      window.clearInterval(id);
      window.removeEventListener(GLOBAL_REFRESH_EVENT, onGlobalRefresh);
    };
  }, [url, pollMs, load]);

  return { data, loading, error, updatedAt, refresh: () => { void load(); } };
}
