import React from "react";

export function PageIntro({
  kicker,
  title,
  description,
  actions,
}: {
  kicker: string;
  title: string;
  description: string;
  actions?: React.ReactNode;
}) {
  return (
    <header className="page-intro">
      <div>
        <span className="eyebrow">{kicker}</span>
        <h2>{title}</h2>
        <p>{description}</p>
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </header>
  );
}

export function StatusChip({
  text,
  tone = "neutral",
}: {
  text: string;
  tone?: "good" | "warn" | "bad" | "info" | "purple" | "neutral";
}) {
  return <span className={`status-chip ${tone}`}>{text}</span>;
}

export function MetricItem({
  label,
  value,
  note,
  tone,
}: {
  label: string;
  value: React.ReactNode;
  note?: string;
  tone?: "positive" | "negative" | "warning-text" | "";
}) {
  return (
    <article className="metric">
      <span className="metric__label">{label}</span>
      <strong className={tone || ""}>{value}</strong>
      <small>{note || "—"}</small>
    </article>
  );
}

export function Panel({
  kicker,
  title,
  description,
  right,
  edge,
  flush,
  className = "",
  children,
}: {
  kicker?: string;
  title?: string;
  description?: string;
  right?: React.ReactNode;
  edge?: "accent" | "warn" | "info" | "purple";
  flush?: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  const edgeClass = edge ? `${edge}-edge` : "";
  return (
    <section className={`panel ${flush ? "flush" : ""} ${edgeClass} ${className}`.trim()}>
      {title || kicker ? (
        <div className="panel__head">
          <div>
            {kicker ? <span className="eyebrow">{kicker}</span> : null}
            {title ? <h3>{title}</h3> : null}
            {description ? <p>{description}</p> : null}
          </div>
          {right ? <div className="panel__actions">{right}</div> : null}
        </div>
      ) : null}
      {children}
    </section>
  );
}

export function ProgressBar({
  value,
  tone = "",
}: {
  value: number;
  tone?: "" | "amber" | "red" | "blue";
}) {
  const clamped = Math.max(0, Math.min(100, Number.isFinite(value) ? value : 0));
  return (
    <div className="bar-track" role="progressbar" aria-valuenow={Math.round(clamped)} aria-valuemin={0} aria-valuemax={100}>
      <div className={`bar-fill ${tone}`} style={{ width: `${clamped}%` }} />
    </div>
  );
}

export function Sparkline({
  values,
  negative = false,
  label = "trend",
}: {
  values: number[];
  negative?: boolean;
  label?: string;
}) {
  if (!values || values.length < 2) {
    return <span className="muted-text mono">—</span>;
  }
  const width = 120;
  const height = 32;
  const pad = 2;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const spread = max - min || 1;
  const pts = values
    .map((v, i) => {
      const x = pad + (i * (width - pad * 2)) / (values.length - 1);
      const y = height - pad - ((v - min) / spread) * (height - pad * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const area = `${pad},${height} ${pts} ${width - pad},${height}`;
  return (
    <svg className={`sparkline ${negative ? "negative" : ""}`} viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img" aria-label={label}>
      <polygon points={area} />
      <polyline points={pts} />
    </svg>
  );
}

export function PlannedBanner({
  phase,
  title,
  description,
  tags,
}: {
  phase: string;
  title: string;
  description: string;
  tags?: string[];
}) {
  return (
    <div className="planned-banner">
      <div>
        <StatusChip text={`待开发 · ${phase}`} tone="warn" />
        <h4>{title}</h4>
        <p>{description}</p>
      </div>
      {tags && tags.length > 0 ? (
        <div className="tag-row">
          {tags.map((t) => (
            <span className="tag warn" key={t}>{t}</span>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function EmptyState({ title, description }: { title: string; description: string }) {
  return (
    <div style={{ padding: "32px 18px", textAlign: "center" }}>
      <strong style={{ display: "block", marginBottom: 6 }}>{title}</strong>
      <span className="muted-text" style={{ fontSize: 12 }}>{description}</span>
    </div>
  );
}
