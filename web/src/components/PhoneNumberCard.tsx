import { useCallback, useEffect, useState } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "./ui/card";
import { Button } from "./ui/button";
import { api, PhoneSignup } from "../lib/api";

const BUSINESS_TYPES: Record<string, string> = {
  individual: "Individual",
  proprietorship: "Proprietorship",
  private_limited: "Private limited company",
  llp: "LLP",
  partnership: "Partnership",
  public_limited: "Public limited company",
  trust: "Trust",
  society: "Society",
  huf: "Hindu undivided family (HUF)",
  government: "Government",
};

// The check runs on Vobiz's site, so only its own address is ever linked.
const VOBIZ_CHECK = "https://kyc.vobiz.ai/";

/** The identity check a business passes before it gets its own number. */
export function PhoneNumberCard({ paidPlan, onReady }: { paidPlan?: string | null; onReady: (n: string) => void }) {
  const [signup, setSignup] = useState<PhoneSignup | null>(null);
  const [businessType, setBusinessType] = useState("");
  const [email, setEmail] = useState("");
  const [page, setPage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const show = useCallback(
    (body: PhoneSignup) => {
      setSignup(body);
      setBusinessType((current) => current || body.business_type || body.suggested_business_type || "");
      if (body.status === "ready" && body.number) onReady(body.number);
    },
    [onReady]
  );

  const load = useCallback(() => {
    api.phone.status().then(show).catch(() => undefined);
  }, [show]);

  useEffect(load, [load, paidPlan]);

  // Keeps looking while Vobiz checks the documents or the number is being set up.
  const waiting = signup?.status === "identity_check_pending" || signup?.status === "setting_up";
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(load, 20_000);
    return () => window.clearInterval(timer);
  }, [waiting, load]);

  async function openCheck(retry: boolean) {
    setBusy(true);
    setError("");
    try {
      const body = retry
        ? await api.phone.retry()
        : await api.phone.start({ business_type: businessType, ...(email.trim() && { email: email.trim() }) });
      show(body);
      setPage(body.verification_url?.startsWith(VOBIZ_CHECK) ? body.verification_url : "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not open the identity check");
    } finally {
      setBusy(false);
    }
  }

  if (!signup) return null;
  const checking = signup.status === "identity_check_pending" || signup.status === "identity_check_failed";

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-lg">Your phone number</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p>{signup.message}</p>
        {signup.status === "ready" && <p className="text-lg font-mono">{signup.number}</p>}
        {signup.status === "not_started" && (
          <>
            <p className="text-muted-foreground">
              Vobiz, our phone provider, checks your documents on its own page: PAN, and Aadhaar or GST. Sangam never
              sees your Aadhaar number.
            </p>
            <label className="block">
              What kind of business is this?
              <select
                className="ml-2 border rounded-md px-2 py-1"
                value={businessType}
                onChange={(e) => setBusinessType(e.target.value)}
              >
                <option value="">Choose one</option>
                {Object.entries(BUSINESS_TYPES).map(([id, label]) => (
                  <option key={id} value={id}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <input
              className="w-full border rounded-md px-3 py-2"
              type="email"
              placeholder="Email for the check (empty uses your account's)"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
            <Button type="button" disabled={busy || !businessType} onClick={() => void openCheck(false)}>
              Verify your business
            </Button>
          </>
        )}
        {page && checking && (
          <p>
            <a className="underline font-medium" href={page} target="_blank" rel="noreferrer">
              Open the identity check
            </a>
          </p>
        )}
        {checking && !page && (
          <Button type="button" variant="outline" disabled={busy} onClick={() => void openCheck(true)}>
            Open the check again
          </Button>
        )}
        {error && <p className="text-destructive">{error}</p>}
      </CardContent>
    </Card>
  );
}
