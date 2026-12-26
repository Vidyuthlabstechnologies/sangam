import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { AuthShell, FirebaseSetupNotice } from "../components/AuthShell";
import { Button } from "../components/ui/button";
import { Field, Input } from "../components/ui/input";
import { Alert } from "../components/ui/alert";
import { Spinner } from "../components/States";
import { authErrorMessage, useAuth } from "../lib/auth";

export function ForgotPasswordPage() {
  const { configured, missingEnv, resetPassword } = useAuth();
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await resetPassword(email);
      setSent(true);
    } catch (err) {
      const code = (err as { code?: string }).code;
      // Do not reveal whether an account exists.
      if (code === "auth/user-not-found") setSent(true);
      else setError(authErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell
      title="Reset your password"
      subtitle="Enter your account email and we will send you a reset link."
      footer={
        <Link to="/login" className="font-semibold text-sangam-700 hover:underline">
          Back to sign in
        </Link>
      }
    >
      {!configured ? (
        <FirebaseSetupNotice missing={missingEnv} />
      ) : sent ? (
        <Alert tone="success" title="Check your email">
          If an account exists for {email}, a reset link is on its way.
        </Alert>
      ) : (
        <form className="space-y-4" onSubmit={onSubmit}>
          {error && <Alert tone="error">{error}</Alert>}
          <Field label="Email" htmlFor="email">
            <Input id="email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          </Field>
          <Button type="submit" className="h-11 w-full" disabled={busy}>
            {busy && <Spinner className="mr-2 h-4 w-4 text-white" />}
            Send reset link
          </Button>
        </form>
      )}
    </AuthShell>
  );
}
