import type { ReactNode } from "react";
import { ApiError } from "./services/agents";

export type LoadState = "idle" | "loading" | "ready" | "error";

export const errorText = (error: unknown, fallback: string) =>
  error instanceof Error && error.message ? error.message : fallback;

export const errorCode = (error: unknown) => (error instanceof ApiError ? error.code : "");

export const errorFields = (error: unknown): Record<string, string> => {
  if (!(error instanceof ApiError)) return {};
  const fields = error.details?.fields;
  return fields && typeof fields === "object" ? (fields as Record<string, string>) : {};
};

export function PillButton({
  children,
  onClick,
  outline = false,
  type = "button",
  disabled = false,
  mini = false,
}: {
  children: ReactNode;
  onClick?: () => void;
  outline?: boolean;
  type?: "button" | "submit";
  disabled?: boolean;
  mini?: boolean;
}) {
  return (
    <button
      className={`pill ${outline ? "pill-outline" : "pill-dark"} ${mini ? "mini" : ""}`}
      onClick={onClick}
      type={type}
      disabled={disabled}
    >
      {children}
    </button>
  );
}

export function AsyncMessage({
  state,
  loading,
  error,
  onRetry,
}: {
  state: LoadState;
  loading: string;
  error: string;
  onRetry?: () => void;
}) {
  if (state === "loading")
    return (
      <div className="state-line working" role="status">
        <span className="pulse-dot" />
        {loading}
      </div>
    );
  if (state === "error")
    return (
      <div className="state-line" role="alert">
        <span>{error}</span>
        {onRetry && (
          <PillButton outline onClick={onRetry}>
            try again
          </PillButton>
        )}
      </div>
    );
  return null;
}

export function Notices({ items, tone = "info" }: { items: string[]; tone?: "info" | "warn" }) {
  if (!items.length) return null;
  return (
    <ul className={`notices ${tone}`}>
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}

export function Badge({ children, tone = "neutral" }: { children: ReactNode; tone?: "neutral" | "good" | "warn" | "muted" }) {
  return <span className={`badge ${tone}`}>{children}</span>;
}

export const pipelineSteps = ["review", "alumni", "pathfinder", "plan", "study"] as const;

export function Pipeline({ step, working }: { step: number; working?: boolean }) {
  return (
    <div className="pipeline" aria-label={`progress: ${pipelineSteps[step] ?? "start"}`}>
      {pipelineSteps.map((label, index) => (
        <div
          className={`pipeline-step ${index < step ? "complete" : ""} ${index === step ? "active" : ""}`}
          key={label}
        >
          <span className={working && index === step ? "is-working" : ""} />
          <small>{label}</small>
        </div>
      ))}
    </div>
  );
}

export const minutesLabel = (m: number) => (m >= 60 ? `${Math.floor(m / 60)}h${m % 60 ? ` ${m % 60}m` : ""}` : `${m} min`);
