import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Bot, CalendarCheck, Languages, Megaphone, Plug, ShieldCheck } from "lucide-react";
import { Logo, Mascot, TAGLINE } from "../components/Brand";
import { PlanCards } from "../components/PlanCards";
import { ErrorState, LoadingState } from "../components/States";
import { LinkButton } from "../components/ui/button";
import { billingApi, billingKeys } from "../lib/billingApi";
import { LANGUAGES } from "../lib/agentsApi";
import { useAuth } from "../lib/auth";

const FEATURES = [
  { icon: Bot, title: "Build an agent in four steps", body: "Tell us your business and goal. Sangam writes the opening line and call script; you edit and go live." },
  { icon: Languages, title: "Speaks 11 Indian languages", body: "Hindi, Kannada, Telugu, Tamil, Malayalam, Marathi, Bengali, Gujarati, Punjabi, Odia and English." },
  { icon: Megaphone, title: "Bulk calling campaigns", body: "Upload a CSV and watch calls happen live. Calling hours and do-not-call rules are built in." },
  { icon: CalendarCheck, title: "Ready-made goals", body: "Lead qualification, appointment booking, payment reminders and customer support templates." },
  { icon: Plug, title: "Works with your tools", body: "Send every lead to WhatsApp, Google Sheets and your CRM as soon as the call ends." },
  { icon: ShieldCheck, title: "Built for TRAI rules", body: "Calls run only from 9 am to 9 pm IST, DND checks before live campaigns, and a per-business do-not-call list." },
];

export function LandingPage() {
  const { isAuthenticated } = useAuth();
  const plans = useQuery({ queryKey: billingKeys.plans, queryFn: billingApi.plans, staleTime: 5 * 60_000 });

  return (
    <div className="min-h-screen bg-white">
      <header className="sticky top-0 z-30 border-b border-slate-100 bg-white/90 backdrop-blur">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6">
          <Logo to="/welcome" />
          <nav className="flex items-center gap-1 sm:gap-2">
            <a href="#pricing" className="hidden rounded-lg px-3 py-2 text-sm font-medium text-slate-600 hover:text-slate-900 sm:inline">
              Pricing
            </a>
            {isAuthenticated ? (
              <LinkButton to="/">Open dashboard</LinkButton>
            ) : (
              <>
                <Link to="/login" className="rounded-lg px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">
                  Sign in
                </Link>
                <LinkButton to="/signup">Start now</LinkButton>
              </>
            )}
          </nav>
        </div>
      </header>

      <section className="relative overflow-hidden">
        <div className="absolute inset-x-0 top-0 -z-10 h-[520px] bg-gradient-to-b from-sangam-50/80 to-white" />
        <div className="mx-auto grid max-w-6xl items-center gap-10 px-4 pb-16 pt-12 sm:px-6 md:grid-cols-[1.2fr_1fr] md:pt-20">
          <div>
            <p className="inline-flex items-center rounded-full border border-sangam-200 bg-white px-3 py-1 text-xs font-medium text-sangam-800">
              AI voice agents for Indian businesses
            </p>
            <h1 className="mt-5 text-4xl font-bold leading-tight tracking-tight text-slate-900 sm:text-5xl">{TAGLINE}</h1>
            <p className="mt-5 max-w-xl text-lg leading-relaxed text-slate-600">
              Sangam agents call your leads, book appointments, remind customers about payments and answer questions, in your
              customer&apos;s language, at the scale of a full call centre.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <LinkButton to={isAuthenticated ? "/agents/new" : "/signup"} size="lg">
                {isAuthenticated ? "Build an agent" : "Create your agent"}
                <ArrowRight className="ml-2 h-4 w-4" />
              </LinkButton>
              <a href="#pricing" className="inline-flex h-11 items-center rounded-lg border px-6 text-sm font-semibold text-slate-800 hover:bg-slate-50">
                See pricing
              </a>
            </div>
            <div className="mt-8 flex flex-wrap gap-2">
              {LANGUAGES.map((l) => (
                <span key={l.code} className="rounded-full bg-slate-100 px-2.5 py-1 text-xs text-slate-700">
                  {l.native}
                </span>
              ))}
            </div>
          </div>
          <div className="flex justify-center">
            <div className="relative">
              <div className="absolute inset-6 -z-10 rounded-full bg-sangam-100 blur-2xl" />
              <Mascot className="h-64 w-64 sm:h-80 sm:w-80" />
            </div>
          </div>
        </div>
      </section>

      <section className="border-t border-slate-100 bg-slate-50/60 py-16">
        <div className="mx-auto max-w-6xl px-4 sm:px-6">
          <h2 className="text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">Everything a calling team does, done by an agent</h2>
          <div className="mt-8 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {FEATURES.map(({ icon: Icon, title, body }) => (
              <div key={title} className="rounded-2xl border bg-white p-6 shadow-sm">
                <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-sangam-50 text-sangam-700">
                  <Icon className="h-5 w-5" />
                </div>
                <h3 className="mt-4 font-semibold text-slate-900">{title}</h3>
                <p className="mt-1.5 text-sm leading-relaxed text-slate-600">{body}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section id="pricing" className="scroll-mt-16 py-16">
        <div className="mx-auto max-w-6xl px-4 sm:px-6">
          <div className="text-center">
            <h2 className="text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">Simple monthly plans</h2>
            <p className="mt-2 text-slate-600">
              Prices in Indian rupees, excluding GST.
              {plans.data && !plans.data.rollover_unused_minutes && " Unused minutes do not roll over."}
            </p>
          </div>
          <div className="mt-10">
            {plans.isLoading ? (
              <LoadingState label="Loading plans" />
            ) : plans.isError ? (
              <ErrorState error={plans.error} title="Plans did not load" onRetry={() => plans.refetch()} />
            ) : (
              <PlanCards
                plans={plans.data?.plans ?? []}
                gstPercent={plans.data?.gst_percent ?? 18}
                renderAction={(plan) => (
                  <LinkButton to={isAuthenticated ? "/billing" : `/signup?plan=${plan.id}`} className="w-full" variant={plan.id === "growth" ? "default" : "outline"}>
                    Choose {plan.name}
                  </LinkButton>
                )}
              />
            )}
          </div>
        </div>
      </section>

      <footer className="border-t border-slate-100 py-10">
        <div className="mx-auto flex max-w-6xl flex-col items-start justify-between gap-4 px-4 text-sm text-slate-500 sm:flex-row sm:items-center sm:px-6">
          <Logo to="/welcome" />
          <p>{TAGLINE}</p>
          <p>&copy; {new Date().getFullYear()} Sangam</p>
        </div>
      </footer>
    </div>
  );
}
