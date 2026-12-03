export function formatUsd(value: number | null | undefined, compact = false): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    notation: compact ? "compact" : "standard",
    maximumFractionDigits: compact ? 2 : Math.abs(value) >= 1000 ? 0 : Math.abs(value) >= 1 ? 2 : 4,
  }).format(value);
}

export function formatSignedUsd(value: number | null | undefined, compact = false): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const prefix = value > 0 ? "+" : "";
  return `${prefix}${formatUsd(value, compact)}`;
}

export function formatNumber(value: number | null | undefined, decimals = 2, compact = false): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat("en-US", {
    notation: compact ? "compact" : "standard",
    maximumFractionDigits: decimals,
    minimumFractionDigits: compact ? 0 : decimals,
  }).format(value);
}

export function formatPct(value: number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(decimals)}%`;
}

export function formatPrice(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const abs = Math.abs(value);
  const decimals = abs >= 1000 ? 2 : abs >= 1 ? 3 : 5;
  return `$${new Intl.NumberFormat("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals }).format(value)}`;
}

export function formatRelative(isoOrTs: string | number | null | undefined): string {
  if (!isoOrTs) return "—";
  const ms = typeof isoOrTs === "number" ? (isoOrTs > 1e11 ? isoOrTs : isoOrTs * 1000) : Date.parse(isoOrTs);
  if (!Number.isFinite(ms)) return "—";
  const diffSec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
  if (diffSec < 60) return `${diffSec}s 前`;
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m 前`;
  if (diffSec < 86400) return `${(diffSec / 3600).toFixed(1)}h 前`;
  return `${Math.floor(diffSec / 86400)}d 前`;
}

export function formatLocalTime(iso: string | null | undefined, dateOnly = false): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  if (dateOnly) {
    return d.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
  }
  return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
}

export function scoreTone(score: number | null | undefined): "good" | "warn" | "bad" | "neutral" {
  if (score === null || score === undefined) return "neutral";
  if (score >= 70) return "good";
  if (score >= 60) return "warn";
  return "neutral";
}
