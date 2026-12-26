import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { LogOut } from "lucide-react";
import { ErrorState, LoadingState, PageHeader, Spinner } from "../components/States";
import { Alert } from "../components/ui/alert";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { Dialog, DialogContent } from "../components/ui/dialog";
import { Field, Input, Select } from "../components/ui/input";
import { http } from "../lib/api";
import { LANGUAGES } from "../lib/agentsApi";
import { businessApi, businessKeys, type BusinessUpdate } from "../lib/businessApi";
import { useAuth } from "../lib/auth";

const SUPPORT_EMAIL = import.meta.env.VITE_SUPPORT_EMAIL;

function ProfileForm() {
  const queryClient = useQueryClient();
  const business = useQuery({ queryKey: businessKeys.me, queryFn: businessApi.me });
  const [form, setForm] = useState({ business_name: "", gstin: "", primary_language: "", caller_id: "", dlt_entity_id: "" });

  useEffect(() => {
    if (!business.data) return;
    setForm({
      business_name: business.data.business_name ?? "",
      gstin: business.data.gstin ?? "",
      primary_language: business.data.primary_language ?? "",
      caller_id: business.data.caller_id ?? "",
      dlt_entity_id: business.data.dlt_entity_id ?? "",
    });
  }, [business.data]);

  const save = useMutation({
    mutationFn: (body: BusinessUpdate) => businessApi.update(body),
    onSuccess: (data) => queryClient.setQueryData(businessKeys.me, data),
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    save.mutate({
      business_name: form.business_name.trim(),
      gstin: form.gstin.trim() || null,
      primary_language: form.primary_language || null,
      caller_id: form.caller_id.trim() || null,
      dlt_entity_id: form.dlt_entity_id.trim() || null,
    });
  }

  if (business.isLoading) return <LoadingState />;
  if (business.isError) return <ErrorState error={business.error} onRetry={() => business.refetch()} />;

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm((f) => ({ ...f, [k]: e.target.value }));

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle>Business profile</CardTitle>
        <CardDescription>Shown on your invoices and used by your agents.</CardDescription>
      </CardHeader>
      <CardContent>
        <form className="space-y-4" onSubmit={onSubmit}>
          <Field label="Business name" htmlFor="s-name">
            <Input id="s-name" required minLength={2} maxLength={120} value={form.business_name} onChange={set("business_name")} />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="GSTIN" htmlFor="s-gstin" hint="15 characters, such as 29ABCDE1234F1Z5. Optional.">
              <Input id="s-gstin" maxLength={15} className="uppercase" value={form.gstin} onChange={set("gstin")} />
            </Field>
            <Field label="Primary language" htmlFor="s-lang">
              <Select id="s-lang" value={form.primary_language} onChange={set("primary_language")}>
                <option value="">Not set</option>
                {LANGUAGES.map((l) => (
                  <option key={l.code} value={l.code}>
                    {l.label}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Caller ID" htmlFor="s-caller" hint="TRAI 140 or 1600 series. Needed for promotional calls.">
              <Input id="s-caller" inputMode="numeric" value={form.caller_id} onChange={set("caller_id")} />
            </Field>
            <Field label="DLT entity id" htmlFor="s-dlt" hint="12 to 19 digits from your DLT portal.">
              <Input id="s-dlt" inputMode="numeric" value={form.dlt_entity_id} onChange={set("dlt_entity_id")} />
            </Field>
          </div>
          {save.isError && <Alert tone="error">{save.error.message}</Alert>}
          {save.isSuccess && <Alert tone="success">Saved.</Alert>}
          <Button type="submit" disabled={save.isPending}>
            {save.isPending && <Spinner className="mr-2 h-4 w-4 text-white" />}
            Save changes
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

function DangerZone() {
  const { logout } = useAuth();
  const navigate = useNavigate();
  const business = useQuery({ queryKey: businessKeys.me, queryFn: businessApi.me });
  const [open, setOpen] = useState(false);
  const [confirmText, setConfirmText] = useState("");
  const del = useMutation({
    mutationFn: () => http.delete(`/onboarding/delete-account/${encodeURIComponent(business.data?.tenant_id ?? "")}`),
    onSuccess: async () => {
      await logout();
      navigate("/welcome", { replace: true });
    },
  });

  return (
    <Card className="border-red-200">
      <CardHeader className="pb-3">
        <CardTitle className="text-red-800">Delete account</CardTitle>
        <CardDescription>
          Deletes your business data, agents, call records and connections. Cancel your plan first if you have one. This cannot be undone.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-wrap gap-3">
        <Button variant="outline" className="text-red-700 hover:bg-red-50" onClick={() => setOpen(true)} disabled={!business.data}>
          Delete my account
        </Button>
        {SUPPORT_EMAIL && (
          <a href={`mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent("Delete my Sangam account")}`} className="self-center text-sm text-muted-foreground hover:text-slate-900">
            Or ask us to delete it
          </a>
        )}
      </CardContent>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent title="Delete your account?" description="Type DELETE to confirm. Your data is removed and you are signed out.">
          <div className="space-y-4">
            <Input value={confirmText} onChange={(e) => setConfirmText(e.target.value)} placeholder="DELETE" aria-label="Type DELETE to confirm" />
            {del.isError && <Alert tone="error">{del.error.message}</Alert>}
            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button variant="outline" onClick={() => setOpen(false)}>
                Keep my account
              </Button>
              <Button variant="destructive" disabled={confirmText !== "DELETE" || del.isPending} onClick={() => del.mutate()}>
                {del.isPending && <Spinner className="mr-2 h-4 w-4 text-white" />}
                Delete account
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </Card>
  );
}

export function SettingsPage() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader title="Settings" />
      <div className="space-y-6">
        <ProfileForm />
        <Card>
          <CardHeader className="pb-3">
            <CardTitle>Your login</CardTitle>
            <CardDescription>{user?.email}</CardDescription>
          </CardHeader>
          <CardContent>
            <Button
              variant="outline"
              onClick={async () => {
                await logout();
                navigate("/login", { replace: true });
              }}
            >
              <LogOut className="mr-2 h-4 w-4" />
              Sign out
            </Button>
          </CardContent>
        </Card>
        <DangerZone />
      </div>
    </div>
  );
}
