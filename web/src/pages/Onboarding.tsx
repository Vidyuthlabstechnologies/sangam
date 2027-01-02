import { FormEvent, useCallback, useEffect, useState } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "../components/ui/card";
import { Button } from "../components/ui/button";
import { api } from "../lib/api";
import { PhoneNumberCard } from "../components/PhoneNumberCard";

const LANGUAGES = [
  { code: "kn-IN", label: "Kannada" },
  { code: "hi-IN", label: "Hindi" },
  { code: "te-IN", label: "Telugu" },
  { code: "ta-IN", label: "Tamil" },
  { code: "ml-IN", label: "Malayalam" },
  { code: "mr-IN", label: "Marathi" },
  { code: "en-IN", label: "English" },
];

const PACKS = [
  { id: "", label: "Detect from what I write" },
  { id: "dental_clinic", label: "Clinic / dental" },
  { id: "restaurant_cloud", label: "Restaurant" },
  { id: "salon_bridal", label: "Salon" },
  { id: "real_estate", label: "Real estate" },
  { id: "hardware_tiles", label: "Hardware / tiles" },
  { id: "b2b_minerals", label: "B2B minerals" },
  { id: "csc_meeseva", label: "CSC / MeeSeva" },
  { id: "ca_tax_legal", label: "CA / tax / legal" },
  { id: "hotel_resort", label: "Hotel" },
  { id: "personal_vip", label: "Personal assistant" },
];

export function Onboarding() {
  const [language, setLanguage] = useState("kn-IN");
  const [pack, setPack] = useState("");
  const [url, setUrl] = useState("");
  const [description, setDescription] = useState("");
  const [boardText, setBoardText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [agent, setAgent] = useState<any>(null);
  const [business, setBusiness] = useState<any>(null);
  const [previewQ, setPreviewQ] = useState("What are your timings?");
  const [previewA, setPreviewA] = useState("");
  const [billing, setBilling] = useState<any>(null);
  const [plans, setPlans] = useState<any[]>([]);

  const onNumberReady = useCallback(() => {
    api.billing.me().then(setBilling).catch(() => undefined);
  }, []);

  useEffect(() => {
    api.onboarding.myBusiness().then(setBusiness).catch(() => undefined);
    api.onboarding.myAgent().then(setAgent).catch(() => undefined);
    api.billing.me().then(setBilling).catch(() => undefined);
    api.billing.plans().then((body) => setPlans(body.plans || [])).catch(() => undefined);
  }, []);

  async function run(build: () => Promise<any>) {
    setBusy(true);
    setError("");
    setPreviewA("");
    try {
      const spec = await build();
      setAgent({
        business_name: spec.business_name,
        system_prompt: spec.system_prompt,
        knowledge_base_markdown: spec.knowledge_base_markdown,
        greeting: spec.greeting || spec.first_message_multilingual,
        status: spec.agent_status || "READY",
        category_id: spec.business_profile?.category_id,
      });
      const biz = await api.onboarding.myBusiness();
      setBusiness(biz);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not build the agent");
    } finally {
      setBusy(false);
    }
  }

  function onUrl(e: FormEvent) {
    e.preventDefault();
    const trimmed = url.trim();
    if (!trimmed) {
      setError("Enter a website link");
      return;
    }
    const full = trimmed.includes("://") ? trimmed : `https://${trimmed}`;
    void run(() =>
      api.onboarding.ingestUrl({
        url: full,
        languages: [language, "en-IN"],
        mascot_id: "v1",
        category_id: pack || null,
      })
    );
  }

  function onDescribe(e: FormEvent) {
    e.preventDefault();
    if (description.trim().length < 20) {
      setError("Write a sentence or two about the business");
      return;
    }
    void run(() =>
      api.onboarding.ingestVoice({
        transcript: description.trim(),
        language_code: language,
        languages: [language, "en-IN"],
        mascot_id: "v1",
        category_id: pack || null,
      })
    );
  }

  function onBoard(e: FormEvent) {
    e.preventDefault();
    if (boardText.trim().length < 8) {
      setError("Paste the shop board, menu, or brochure text");
      return;
    }
    void run(() =>
      api.onboarding.ingestImage({
        extracted_text: boardText.trim(),
        filename: "shop_board.jpg",
        languages: [language, "en-IN"],
        mascot_id: "v1",
        category_id: pack || null,
      })
    );
  }

  async function onPreview(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const res = await api.onboarding.previewTurn({
        caller_utterance: previewQ,
        caller_language: language,
      });
      setPreviewA(res.agent_reply || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not preview the agent");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-bold tracking-tight">Set up your agent</h1>
        <p className="text-muted-foreground mt-1">
          Describe the business, paste a website, or paste shop-board text. The agent is saved on your account in seconds.
        </p>
      </div>

      {business && (
        <p className="text-sm text-gray-600">
          Business: <span className="font-medium">{business.business_name}</span>
          {business.assigned_did || billing?.assigned_did
            ? ` · Number ${business.assigned_did || billing.assigned_did}`
            : " · Your own number follows the identity check and payment"}
        </p>
      )}

      <PhoneNumberCard paidPlan={billing?.plan_id} onReady={onNumberReady} />

      <Card>
        <CardHeader>
          <CardTitle className="text-lg">Pay first, then go live</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          <p>
            Building the agent is free. Live calls and a phone number start only after Google Play or Apple confirms payment.
            Pay in the Sangamitra Android app with Google Play.
            {billing?.plan_id ? ` Current plan: ${billing.plan_id}.` : " No active plan yet."}
          </p>
          <ul className="list-disc pl-5">
            {plans.map((plan) => (
              <li key={plan.product_id}>
                {plan.name}: Rs {plan.price_inr} / {plan.days} days
              </li>
            ))}
          </ul>
          {billing?.paid && !(business?.assigned_did || billing?.assigned_did) && (
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={() => {
                setBusy(true);
                setError("");
                api.billing
                  .provisionNumber()
                  .then(async () => {
                    setBilling(await api.billing.me());
                    setBusiness(await api.onboarding.myBusiness());
                  })
                  .catch((err) => setError(err instanceof Error ? err.message : "Could not rent the number"))
                  .finally(() => setBusy(false));
              }}
            >
              Get my number
            </Button>
          )}
        </CardContent>
      </Card>

      <div className="flex flex-wrap gap-3">
        <label className="text-sm">
          Language
          <select
            className="ml-2 border rounded-md px-2 py-1"
            value={language}
            onChange={(e) => setLanguage(e.target.value)}
          >
            {LANGUAGES.map((l) => (
              <option key={l.code} value={l.code}>
                {l.label}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          Type of business
          <select className="ml-2 border rounded-md px-2 py-1" value={pack} onChange={(e) => setPack(e.target.value)}>
            {PACKS.map((p) => (
              <option key={p.id || "auto"} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && <p className="text-sm text-destructive">{error}</p>}

      <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle className="text-lg">Website</CardTitle>
          </CardHeader>
          <CardContent>
            <form className="space-y-3" onSubmit={onUrl}>
              <input
                className="w-full border rounded-md px-3 py-2 text-sm"
                placeholder="yourshop.in"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
              />
              <Button type="submit" disabled={busy} className="w-full">
                Build from this link
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-lg">Describe it</CardTitle>
          </CardHeader>
          <CardContent>
            <form className="space-y-3" onSubmit={onDescribe}>
              <textarea
                className="w-full border rounded-md px-3 py-2 text-sm min-h-[96px]"
                placeholder="We are a dental clinic in Jayanagar. Root canal, braces, emergency care."
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
              <Button type="submit" disabled={busy} className="w-full">
                Build from description
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-lg">Shop board text</CardTitle>
          </CardHeader>
          <CardContent>
            <form className="space-y-3" onSubmit={onBoard}>
              <textarea
                className="w-full border rounded-md px-3 py-2 text-sm min-h-[96px]"
                placeholder="Paste the name, phone, and services from the board or menu"
                value={boardText}
                onChange={(e) => setBoardText(e.target.value)}
              />
              <Button type="submit" disabled={busy} className="w-full">
                Build from board text
              </Button>
            </form>
          </CardContent>
        </Card>
      </div>

      {agent && (
        <Card>
          <CardHeader>
            <CardTitle className="text-lg">{agent.business_name || "Your agent"} is ready</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            {agent.greeting && <p className="text-sm">{agent.greeting}</p>}
            {agent.category_id && (
              <p className="text-xs text-muted-foreground">Desk type: {agent.category_id}</p>
            )}
            <form className="space-y-2" onSubmit={onPreview}>
              <input
                className="w-full border rounded-md px-3 py-2 text-sm"
                value={previewQ}
                onChange={(e) => setPreviewQ(e.target.value)}
              />
              <Button type="submit" disabled={busy} variant="outline">
                Preview a caller question
              </Button>
            </form>
            {previewA && <p className="text-sm bg-gray-50 border rounded-md p-3">{previewA}</p>}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
