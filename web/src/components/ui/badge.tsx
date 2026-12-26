import { cn } from "../../lib/utils";

const tones = {
  neutral: "bg-slate-100 text-slate-700",
  brand: "bg-sangam-100 text-sangam-800",
  green: "bg-emerald-50 text-emerald-700",
  red: "bg-red-50 text-red-700",
  blue: "bg-sky-50 text-sky-700",
  amber: "bg-amber-50 text-amber-800",
} as const;

export type BadgeTone = keyof typeof tones;

export function Badge({ tone = "neutral", className, children }: { tone?: BadgeTone; className?: string; children: React.ReactNode }) {
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium whitespace-nowrap", tones[tone], className)}>
      {children}
    </span>
  );
}

/** Colour for a call, campaign or invoice status string. */
export function statusTone(status: string | null | undefined): BadgeTone {
  const s = (status ?? "").toLowerCase();
  if (["active", "completed", "connected", "paid", "running", "target_reached", "success", "succeeded"].includes(s)) return "green";
  if (["failed", "past_due", "canceled", "cancelled", "busy", "error", "void"].includes(s)) return "red";
  if (["pending_payment", "open", "paused", "no_answer", "queued", "pending", "initiated", "ringing"].includes(s)) return "amber";
  if (["dialing", "in_progress", "in-progress", "live"].includes(s)) return "blue";
  return "neutral";
}
