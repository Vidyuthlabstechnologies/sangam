import { Link } from "react-router-dom";
import { cn } from "../lib/utils";

export const TAGLINE = "Deploy Autonomous Voice Agents in Seconds";

/** The Sangam mark: two streams meeting in one channel. */
export function BrandMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 108 108" className={cn("h-8 w-8", className)} aria-hidden="true">
      <rect width="108" height="108" rx="26" fill="#FFFBEB" />
      <g fill="none" strokeLinecap="round" strokeLinejoin="round">
        <path d="M29 24C29 50 50 47 50 70V84" stroke="#F59E0B" strokeWidth="9" />
        <path d="M79 24C79 50 58 47 58 70V84" stroke="#0F172A" strokeWidth="9" />
        <path d="M54 24V52" stroke="#0F172A" strokeOpacity=".45" strokeWidth="6" strokeDasharray="0 13" />
      </g>
    </svg>
  );
}

export function Logo({ to = "/", className }: { to?: string; className?: string }) {
  return (
    <Link to={to} className={cn("flex items-center gap-2", className)} aria-label="Sangam home">
      <BrandMark />
      <span className="text-lg font-bold tracking-tight text-slate-900">Sangam</span>
    </Link>
  );
}

const MASCOTS = {
  idle: "/mascot/kite-master.png",
  victory: "/mascot/kite-master-victory.png",
  thinking: "/mascot/kite-master-thinking.png",
} as const;

/** Kite Master, the Sangam mascot. */
export function Mascot({ pose = "idle", className, alt = "Kite Master, the Sangam mascot" }: { pose?: keyof typeof MASCOTS; className?: string; alt?: string }) {
  return <img src={MASCOTS[pose]} alt={alt} className={cn("select-none object-contain", className)} draggable={false} />;
}
