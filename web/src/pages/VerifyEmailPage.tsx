import { useEffect, useState } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { MailCheck } from "lucide-react";
import { AuthShell } from "../components/AuthShell";
import { Button } from "../components/ui/button";
import { Alert } from "../components/ui/alert";
import { FullPageLoader, Spinner } from "../components/States";
import { authErrorMessage, useAuth } from "../lib/auth";
import { afterSignInPath } from "../lib/billingApi";

export function VerifyEmailPage() {
  const { user, isLoading, isAuthenticated, needsVerification, resendVerification, refreshVerification, logout } = useAuth();
  const navigate = useNavigate();
  const [busy, setBusy] = useState<"resend" | "check" | null>(null);
  const [message, setMessage] = useState<{ tone: "success" | "error" | "info"; text: string } | null>(null);
  const [cooldown, setCooldown] = useState(0);

  useEffect(() => {
    if (cooldown <= 0) return;
    const t = window.setTimeout(() => setCooldown((c) => c - 1), 1000);
    return () => window.clearTimeout(t);
  }, [cooldown]);

  if (isLoading) return <FullPageLoader />;
  if (!isAuthenticated) return <Navigate to="/login" replace />;
  if (!needsVerification) return <Navigate to="/" replace />;

  async function resend() {
    setBusy("resend");
    setMessage(null);
    try {
      await resendVerification();
      setMessage({ tone: "success", text: `We sent a new link to ${user?.email}.` });
      setCooldown(60);
    } catch (err) {
      setMessage({ tone: "error", text: authErrorMessage(err) });
    } finally {
      setBusy(null);
    }
  }

  async function check() {
    setBusy("check");
    setMessage(null);
    try {
      const ok = await refreshVerification();
      if (ok) navigate(afterSignInPath("/billing"), { replace: true });
      else setMessage({ tone: "info", text: "We have not seen the confirmation yet. Open the link in the email, then try again." });
    } catch (err) {
      setMessage({ tone: "error", text: authErrorMessage(err) });
    } finally {
      setBusy(null);
    }
  }

  return (
    <AuthShell title="Verify your email" subtitle={<>We sent a confirmation link to <span className="font-medium text-slate-900">{user?.email}</span>.</>}>
      <div className="space-y-4">
        <div className="flex items-start gap-3 rounded-xl border bg-sangam-50/60 p-4 text-sm text-slate-700">
          <MailCheck className="mt-0.5 h-5 w-5 shrink-0 text-sangam-700" />
          <p>Open the email and click the link to confirm your address. Check your spam or promotions folder if you do not see it within a minute.</p>
        </div>
        {message && <Alert tone={message.tone}>{message.text}</Alert>}
        <Button className="h-11 w-full" onClick={check} disabled={busy !== null}>
          {busy === "check" && <Spinner className="mr-2 h-4 w-4 text-white" />}
          I&apos;ve verified
        </Button>
        <Button variant="outline" className="h-11 w-full" onClick={resend} disabled={busy !== null || cooldown > 0}>
          {busy === "resend" && <Spinner className="mr-2 h-4 w-4" />}
          {cooldown > 0 ? `Resend email in ${cooldown}s` : "Resend email"}
        </Button>
        <button
          type="button"
          className="w-full text-center text-sm text-muted-foreground hover:text-slate-900"
          onClick={async () => {
            await logout();
            navigate("/login", { replace: true });
          }}
        >
          Use a different account
        </button>
      </div>
    </AuthShell>
  );
}
