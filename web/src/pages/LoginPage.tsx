import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { AuthShell, FirebaseSetupNotice, GoogleIcon, OrDivider } from "../components/AuthShell";
import { Button } from "../components/ui/button";
import { Field, Input } from "../components/ui/input";
import { Alert } from "../components/ui/alert";
import { Spinner } from "../components/States";
import { authErrorMessage, useAuth } from "../lib/auth";
import { afterSignInPath } from "../lib/billingApi";

/** Only same-site paths, so ?next= cannot send people elsewhere. */
export function safeNext(next: string | null): string {
  return next && next.startsWith("/") && !next.startsWith("//") ? next : "/";
}

export function LoginPage() {
  const { configured, missingEnv, isAuthenticated, isLoading, needsVerification, signInWithEmail, signInWithGoogle } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const next = safeNext(params.get("next"));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState<"email" | "google" | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (isLoading || !isAuthenticated) return;
    navigate(needsVerification ? "/verify-email" : next === "/" ? afterSignInPath("/") : next, { replace: true });
  }, [isAuthenticated, isLoading, needsVerification, navigate, next]);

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
    void run("email", () => signInWithEmail(email, password));
  }

  return (
    <AuthShell
      title="Sign in to Sangam"
      subtitle="Manage your voice agents, calls, campaigns and plan."
      footer={
        <>
          New to Sangam?{" "}
          <Link to="/signup" className="font-semibold text-sangam-700 hover:underline">
            Create an account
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
            Continue with Google
          </Button>
          <OrDivider />
          <form className="space-y-4" onSubmit={onSubmit}>
            <Field label="Email" htmlFor="email">
              <Input id="email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
            </Field>
            <Field label="Password" htmlFor="password">
              <Input id="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <div className="flex justify-end">
              <Link to="/forgot-password" className="text-sm font-medium text-sangam-700 hover:underline">
                Forgot password?
              </Link>
            </div>
            <Button type="submit" className="h-11 w-full" disabled={busy !== null}>
              {busy === "email" && <Spinner className="mr-2 h-4 w-4 text-white" />}
              Sign in
            </Button>
          </form>
        </>
      )}
    </AuthShell>
  );
}
