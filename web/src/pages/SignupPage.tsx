import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { AuthShell, FirebaseSetupNotice, GoogleIcon, OrDivider } from "../components/AuthShell";
import { Button } from "../components/ui/button";
import { Field, Input } from "../components/ui/input";
import { Alert } from "../components/ui/alert";
import { Spinner } from "../components/States";
import { authErrorMessage, useAuth } from "../lib/auth";
import { afterSignInPath, pendingPlan } from "../lib/billingApi";

export function SignupPage() {
  const { configured, missingEnv, isAuthenticated, isLoading, needsVerification, signUpWithEmail, signInWithGoogle } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const planParam = params.get("plan");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState<"email" | "google" | null>(null);
  const [error, setError] = useState<string | null>(null);

  // A plan chosen on the landing page (/signup?plan=growth) is kept until the billing page opens.
  useEffect(() => {
    pendingPlan.remember(planParam);
  }, [planParam]);

  useEffect(() => {
    if (isLoading || !isAuthenticated) return;
    navigate(needsVerification ? "/verify-email" : afterSignInPath("/billing"), { replace: true });
  }, [isAuthenticated, isLoading, needsVerification, navigate]);

  async function run(kind: "email" | "google", fn: () => Promise<void>) {
    setBusy(kind);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(authErrorMessage(err));
    } finally {
      setBusy(null);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (password.length < 8) {
      setError("Use a password with at least 8 characters.");
      return;
    }
    void run("email", () => signUpWithEmail(email, password, name));
  }

  return (
    <AuthShell
      title="Create your Sangam account"
      subtitle="Set up your business, build an agent and make your first call today."
      footer={
        <>
          Already have an account?{" "}
          <Link to={planParam ? `/login?next=${encodeURIComponent(`/billing?plan=${planParam}`)}` : "/login"} className="font-semibold text-sangam-700 hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      {!configured ? (
        <FirebaseSetupNotice missing={missingEnv} />
      ) : (
        <>
          {error && <Alert tone="error" className="mb-4">{error}</Alert>}
          <Button type="button" variant="outline" className="h-11 w-full" disabled={busy !== null} onClick={() => run("google", signInWithGoogle)}>
            {busy === "google" ? <Spinner className="mr-2 h-4 w-4" /> : <GoogleIcon className="mr-2 h-5 w-5" />}
            Sign up with Google
          </Button>
          <OrDivider />
          <form className="space-y-4" onSubmit={onSubmit}>
            <Field label="Your name" htmlFor="name">
              <Input id="name" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field label="Work email" htmlFor="email">
              <Input id="email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
            </Field>
            <Field label="Password" htmlFor="password" hint="At least 8 characters.">
              <Input id="password" type="password" autoComplete="new-password" required minLength={8} value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <Button type="submit" className="h-11 w-full" disabled={busy !== null}>
              {busy === "email" && <Spinner className="mr-2 h-4 w-4 text-white" />}
              Create account
            </Button>
            <p className="text-center text-xs text-muted-foreground">We will email you a link to confirm your address.</p>
          </form>
        </>
      )}
    </AuthShell>
  );
}
