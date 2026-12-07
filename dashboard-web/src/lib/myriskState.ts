import type { ApiHookState } from "./api";
import type { MyRiskData, SmartMoneyEnvelope } from "../types/api";

export const MYRISK_MAX_FRESH_AGE_SECONDS = 90;

export type MyRiskViewKind =
  | "loading"
  | "error"
  | "stale"
  | "fresh_flat"
  | "fresh_positions";

export interface DerivedMyRiskView {
  kind: MyRiskViewKind;
  isFreshLive: boolean;
  isDegradedOrStale: boolean;
  canShowConfirmedFlat: boolean;
  ageSeconds: number | null;
  errorMessage: string | null;
  staleReason: string | null;
}

/**
 * Pure deterministic view-state classifier for /api/smart-money/myrisk.
 *
 * Guarantees:
 * 1. NEVER classifies loading, HTTP failure, unavailable snapshot, failed background
 *    refresh, or >90s old snapshot as `fresh_flat` (`canShowConfirmedFlat` is strictly false).
 * 2. Surfaces explicit `staleReason` whenever `useApi` retains older `data` after a
 *    failed poll (`res.error`) or when backend snapshot age exceeds 90s.
 */
export function deriveMyRiskViewState(
  res: Pick<ApiHookState<SmartMoneyEnvelope<MyRiskData>>, "data" | "loading" | "error">
): DerivedMyRiskView {
  const env = res.data;
  const payload = env?.data;

  if (!env) {
    if (res.loading && !res.error) {
      return {
        kind: "loading",
        isFreshLive: false,
        isDegradedOrStale: false,
        canShowConfirmedFlat: false,
        ageSeconds: null,
        errorMessage: null,
        staleReason: null,
      };
    }
    return {
      kind: "error",
      isFreshLive: false,
      isDegradedOrStale: true,
      canShowConfirmedFlat: false,
      ageSeconds: null,
      errorMessage: res.error || "无法连接 OKX 风控快照接口",
      staleReason: null,
    };
  }

  const age = typeof env.freshness?.ageSeconds === "number" ? env.freshness.ageSeconds : null;

  if (!payload || payload.available === false || Boolean(payload.error)) {
    return {
      kind: "error",
      isFreshLive: false,
      isDegradedOrStale: true,
      canShowConfirmedFlat: false,
      ageSeconds: age,
      errorMessage: payload?.error || res.error || "OKX 只读快照不可用",
      staleReason: null,
    };
  }

  const pollFailed = Boolean(res.error);
  const envStale =
    env.stale === true ||
    env.sourceState !== "live" ||
    env.freshness?.state === "stale" ||
    age === null ||
    age > MYRISK_MAX_FRESH_AGE_SECONDS;

  if (pollFailed || envStale) {
    const reasons: string[] = [];
    if (pollFailed) {
      reasons.push(`最新轮询失败 (${res.error})`);
    }
    if (age !== null && age > MYRISK_MAX_FRESH_AGE_SECONDS) {
      reasons.push(`快照距今 ${Math.round(age)}s，超过 ${MYRISK_MAX_FRESH_AGE_SECONDS}s 有效窗口`);
    } else if (envStale) {
      reasons.push("快照已标记过期");
    }
    return {
      kind: "stale",
      isFreshLive: false,
      isDegradedOrStale: true,
      canShowConfirmedFlat: false,
      ageSeconds: age,
      errorMessage: res.error,
      staleReason: reasons.join("；") || "数据已过期",
    };
  }

  const positions = Array.isArray(payload.positions) ? payload.positions : [];
  if (positions.length === 0) {
    return {
      kind: "fresh_flat",
      isFreshLive: true,
      isDegradedOrStale: false,
      canShowConfirmedFlat: true,
      ageSeconds: age,
      errorMessage: null,
      staleReason: null,
    };
  }

  return {
    kind: "fresh_positions",
    isFreshLive: true,
    isDegradedOrStale: false,
    canShowConfirmedFlat: false,
    ageSeconds: age,
    errorMessage: null,
    staleReason: null,
  };
}
