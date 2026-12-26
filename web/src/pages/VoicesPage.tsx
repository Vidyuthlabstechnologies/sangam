import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, Check, Mic, RefreshCw, RotateCcw, Square, Trash2, Upload } from "lucide-react";
import { ErrorState, LoadingState, PageHeader, Spinner } from "../components/States";
import { PreviewButton, useVoicePreview, type VoicePreview } from "../components/VoicePreview";
import { Alert } from "../components/ui/alert";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../components/ui/card";
import { Dialog, DialogContent } from "../components/ui/dialog";
import { Field, Input, Select } from "../components/ui/input";
import { Progress } from "../components/ui/progress";
import { isApiError } from "../lib/api";
import { businessApi, businessKeys } from "../lib/businessApi";
import { formatDate, titleCase } from "../lib/format";
import { cn } from "../lib/utils";
import {
  VOICE_CLONE_LIMIT,
  VOICE_LANGUAGES,
  toVoiceLanguage,
  voiceKeys,
  voiceLanguageLabel,
  voicesApi,
  type ConsentScript,
  type Voice,
} from "../lib/voicesApi";

const CONSENT_TEXT = "I confirm the person speaking agreed to have their voice cloned for this business's AI calls.";

export function VoicesPage() {
  const queryClient = useQueryClient();
  const business = useQuery({ queryKey: businessKeys.me, queryFn: businessApi.me, retry: false });
  const [chosenLang, setChosenLang] = useState<string | null>(null);
  const lang = chosenLang ?? toVoiceLanguage(business.data?.primary_language);
  const voices = useQuery({ queryKey: voiceKeys.list(lang), queryFn: () => voicesApi.list(lang) });
  const preview = useVoicePreview();
  const [cloneOpen, setCloneOpen] = useState(false);
  const [toDelete, setToDelete] = useState<Voice | null>(null);
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  const remove = useMutation({
    mutationFn: (v: Voice) => voicesApi.remove(v.id),
    onSuccess: (_, v) => {
      if (preview.state?.voiceId === v.id) preview.stop();
      setToDelete(null);
      setNotice({ tone: "success", text: `${v.name} was deleted. Agents that used it now speak in the default voice.` });
      queryClient.invalidateQueries({ queryKey: voiceKeys.all });
    },
    onError: (err) => {
      setToDelete(null);
      setNotice({ tone: "error", text: err instanceof Error ? err.message : "The voice was not deleted." });
    },
  });

  const list = voices.data ?? [];
  const cloned = list.filter((v) => v.kind === "cloned");
  const stock = list.filter((v) => v.kind !== "cloned");
  // Failed clones do not count toward the limit; ready and processing ones do.
  const counted = cloned.filter((v) => v.status === "ready" || v.status === "processing").length;
  const atLimit = counted >= VOICE_CLONE_LIMIT;

  return (
    <div>
      <PageHeader
        title="Voices"
        description="Hear the voices your agents can speak in, and clone a voice with the speaker's recorded consent."
        actions={
          <Button onClick={() => setCloneOpen(true)} disabled={!voices.isSuccess || atLimit}>
            <Mic className="mr-2 h-4 w-4" />
            Clone a voice
          </Button>
        }
      />

      <div className="mb-6 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <Field label="Language" htmlFor="v-lang" className="sm:w-64">
          <Select
            id="v-lang"
            value={lang}
            onChange={(e) => {
              preview.stop();
              setChosenLang(e.target.value);
            }}
          >
            {VOICE_LANGUAGES.map((l) => (
              <option key={l.code} value={l.code}>
                {l.label} ({l.native})
              </option>
            ))}
          </Select>
        </Field>
        <p className="text-sm text-muted-foreground sm:max-w-sm sm:text-right">
          Previews read a short line in {voiceLanguageLabel(lang)}. Cloned voices speak all 12 languages.
        </p>
      </div>

      {notice && (
        <Alert tone={notice.tone} className="mb-4" action={<Button variant="ghost" size="sm" onClick={() => setNotice(null)}>Dismiss</Button>}>
          {notice.text}
        </Alert>
      )}
      {preview.error && (
        <Alert tone="error" className="mb-4" action={<Button variant="ghost" size="sm" onClick={preview.clearError}>Dismiss</Button>}>
          {preview.error}
        </Alert>
      )}

      {voices.isLoading ? (
        <LoadingState label="Loading voices" />
      ) : voices.isError ? (
        <ErrorState
          error={voices.error}
          title={isApiError(voices.error, 404, 501) ? "Voices are not available yet" : undefined}
          onRetry={() => voices.refetch()}
        />
      ) : (
        <div className="space-y-6">
          <Card>
            <CardHeader>
              <div className="flex items-start justify-between gap-3">
                <div>
                  <CardTitle>Your cloned voices</CardTitle>
                  <CardDescription>
                    {counted} of {VOICE_CLONE_LIMIT} used. Only your business can use these.
                  </CardDescription>
                </div>
                {atLimit && <Badge tone="amber">Limit reached</Badge>}
              </div>
            </CardHeader>
            <CardContent className="pt-0">
              {cloned.length === 0 ? (
                <div className="flex flex-col items-start gap-3 rounded-xl border border-dashed p-5 sm:flex-row sm:items-center sm:justify-between">
                  <p className="text-sm text-muted-foreground">
                    No cloned voices yet. Record the owner or a staff member reading a short consent script, and your agents can call in their voice.
                  </p>
                  <Button variant="secondary" size="sm" onClick={() => setCloneOpen(true)}>
                    <Mic className="mr-2 h-4 w-4" />
                    Clone a voice
                  </Button>
                </div>
              ) : (
                <ul className="divide-y">
                  {cloned.map((v) => (
                    <VoiceRow key={v.id} voice={v} language={lang} preview={preview} onDelete={() => setToDelete(v)} />
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Stock voices</CardTitle>
              <CardDescription>Ready-made {voiceLanguageLabel(lang)} voices.</CardDescription>
            </CardHeader>
            <CardContent className="pt-0">
              {stock.length === 0 ? (
                <p className="text-sm text-muted-foreground">No stock voices for this language yet. Agents use the default voice.</p>
              ) : (
                <ul className="divide-y">
                  {stock.map((v) => (
                    <VoiceRow key={v.id} voice={v} language={lang} preview={preview} />
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </div>
      )}

      <Dialog open={cloneOpen} onOpenChange={setCloneOpen}>
        {cloneOpen && (
          <DialogContent
            title="Clone a voice"
            description="One recording does two jobs: the speaker reads a consent script, then keeps talking so we can learn their voice."
            className="max-w-2xl"
          >
            <CloneFlow
              defaultLanguage={lang}
              preview={preview}
              onDone={(v) => {
                setCloneOpen(false);
                setNotice({ tone: "success", text: `${v.name} is ready. Pick it in the agent builder under Voice.` });
              }}
              onCancel={() => setCloneOpen(false)}
            />
          </DialogContent>
        )}
      </Dialog>

      <Dialog open={Boolean(toDelete)} onOpenChange={(o) => !o && setToDelete(null)}>
        {toDelete && (
          <DialogContent
            title={`Delete ${toDelete.name}?`}
            description="The voice and its recording are removed for good. Agents using it switch to the default voice for their language."
          >
            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button variant="outline" onClick={() => setToDelete(null)}>
                Keep it
              </Button>
              <Button variant="destructive" onClick={() => remove.mutate(toDelete)} disabled={remove.isPending}>
                {remove.isPending && <Spinner className="mr-2 h-4 w-4 text-white" />}
                Delete voice
              </Button>
            </div>
          </DialogContent>
        )}
      </Dialog>
    </div>
  );
}

function statusBadge(status: Voice["status"]) {
  if (status === "ready") return null;
  if (status === "processing") return <Badge tone="amber">Processing</Badge>;
  return <Badge tone="red">Failed</Badge>;
}

function VoiceRow({ voice, language, preview, onDelete }: { voice: Voice; language: string; preview: VoicePreview; onDelete?: () => void }) {
  const meta = [
    voice.gender ? titleCase(voice.gender) : null,
    voice.kind === "cloned" && voice.speaker_name ? `Speaker: ${voice.speaker_name}` : null,
    voice.kind === "cloned" && voice.created_at ? `Added ${formatDate(voice.created_at)}` : null,
  ].filter(Boolean);
  return (
    <li className="flex flex-col gap-3 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex min-w-0 items-start gap-3">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-sangam-50 text-sangam-700">
          <AudioLines className="h-4 w-4" />
        </div>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <p className="font-medium text-slate-900">{voice.name || voice.id}</p>
            {voice.kind === "cloned" && <Badge tone="brand">Cloned</Badge>}
            {statusBadge(voice.status)}
          </div>
          {voice.description && <p className="text-sm text-muted-foreground">{voice.description}</p>}
          {meta.length > 0 && <p className="text-xs text-muted-foreground">{meta.join(" · ")}</p>}
        </div>
      </div>
      <div className="flex shrink-0 gap-2">
        <PreviewButton preview={preview} voiceId={voice.id} language={language} disabled={voice.status !== "ready"} />
        {onDelete && (
          <Button variant="ghost" size="sm" onClick={onDelete} aria-label={`Delete ${voice.name}`}>
            <Trash2 className="mr-2 h-4 w-4" />
            Delete
          </Button>
        )}
      </div>
    </li>
  );
}

// ==================================================================== clone flow

type Details = { speaker: string; name: string; language: string; owner: boolean; gender: string };

function CloneFlow({
  defaultLanguage,
  preview,
  onDone,
  onCancel,
}: {
  defaultLanguage: string;
  preview: VoicePreview;
  onDone: (v: Voice) => void;
  onCancel: () => void;
}) {
  const [details, setDetails] = useState<Details>({ speaker: "", name: "", language: defaultLanguage, owner: true, gender: "" });
  const [script, setScript] = useState<ConsentScript | null>(null);
  const [nameError, setNameError] = useState<string | null>(null);

  const getScript = useMutation({
    mutationFn: () => voicesApi.consentScript({ language: details.language, speaker_name: details.speaker.trim() }),
    onSuccess: (s) => setScript(s),
  });

  if (script) {
    return (
      <RecordStep
        key={script.challenge_id}
        details={details}
        script={script}
        preview={preview}
        refreshing={getScript.isPending}
        refreshError={getScript.error}
        onNewScript={() => getScript.mutate()}
        onBack={() => setScript(null)}
        onDone={onDone}
      />
    );
  }

  const set = <K extends keyof Details>(k: K, v: Details[K]) => setDetails((d) => ({ ...d, [k]: v }));

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (details.speaker.trim().length < 2) {
          setNameError("Enter the full name of the person who will speak.");
          return;
        }
        setNameError(null);
        getScript.mutate();
      }}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Speaker's full name" htmlFor="c-speaker" error={nameError} hint="They say this name in the consent script.">
          <Input id="c-speaker" value={details.speaker} onChange={(e) => set("speaker", e.target.value)} placeholder="Priya Sharma" autoComplete="name" />
        </Field>
        <Field label="Voice name (optional)" htmlFor="c-name" hint="How it shows in your voice list.">
          <Input id="c-name" value={details.name} onChange={(e) => set("name", e.target.value)} placeholder={details.speaker.trim() || "Priya"} />
        </Field>
        <Field label="Script language" htmlFor="c-lang" hint="The language they read the script in. The voice then speaks all 12.">
          <Select id="c-lang" value={details.language} onChange={(e) => set("language", e.target.value)}>
            {VOICE_LANGUAGES.map((l) => (
              <option key={l.code} value={l.code}>
                {l.label} ({l.native})
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Gender (optional)" htmlFor="c-gender">
          <Select id="c-gender" value={details.gender} onChange={(e) => set("gender", e.target.value)}>
            <option value="">Prefer not to say</option>
            <option value="female">Female</option>
            <option value="male">Male</option>
          </Select>
        </Field>
      </div>

      <label className="flex cursor-pointer items-start gap-3 rounded-xl border p-4">
        <input
          type="checkbox"
          className="mt-0.5 h-4 w-4 accent-sangam-600"
          checked={details.owner}
          onChange={(e) => set("owner", e.target.checked)}
        />
        <span className="text-sm">
          <span className="font-medium text-slate-900">This is my own voice</span>
          <span className="block text-muted-foreground">
            Untick if you are recording a staff member or someone else. They must be with you and read the script themselves.
          </span>
        </span>
      </label>

      {getScript.isError && <Alert tone="error">{getScript.error instanceof Error ? getScript.error.message : "The script did not load."}</Alert>}

      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button type="button" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" disabled={getScript.isPending}>
          {getScript.isPending && <Spinner className="mr-2 h-4 w-4 text-white" />}
          Get consent script
        </Button>
      </div>
    </form>
  );
}

type Take = { blob: Blob; url: string; seconds: number; mime: string };
type RecPhase = "idle" | "starting" | "recording";

const MIME_PREFERENCE = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4", "audio/mpeg"];

function pickMime(): string | undefined {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") return undefined;
  return MIME_PREFERENCE.find((m) => MediaRecorder.isTypeSupported(m));
}

function extensionFor(mime: string): string {
  if (mime.includes("webm")) return "webm";
  if (mime.includes("ogg")) return "ogg";
  if (mime.includes("mp4") || mime.includes("aac") || mime.includes("m4a")) return "m4a";
  if (mime.includes("mpeg") || mime.includes("mp3")) return "mp3";
  if (mime.includes("wav")) return "wav";
  return "webm";
}

function micErrorMessage(err: unknown): string {
  const name = (err as { name?: string } | null)?.name;
  if (name === "NotAllowedError" || name === "SecurityError")
    return "Microphone access is blocked. Allow the microphone for this site (the icon in the address bar), then press Record again.";
  if (name === "NotFoundError" || name === "OverconstrainedError") return "No microphone was found. Plug one in or use a phone, then try again.";
  if (name === "NotReadableError") return "The microphone is busy in another app. Close that app and try again.";
  return "The microphone could not be started. Try again, or use another browser.";
}

function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function timeOfDay(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : new Intl.DateTimeFormat("en-IN", { hour: "numeric", minute: "2-digit" }).format(d);
}

function RecordStep({
  details,
  script,
  preview,
  refreshing,
  refreshError,
  onNewScript,
  onBack,
  onDone,
}: {
  details: Details;
  script: ConsentScript;
  preview: VoicePreview;
  refreshing: boolean;
  refreshError: unknown;
  onNewScript: () => void;
  onBack: () => void;
  onDone: (v: Voice) => void;
}) {
  const queryClient = useQueryClient();
  const minS = script.min_seconds || 20;
  const maxS = script.max_seconds || 180;
  const expiresAt = new Date(script.expires_at).getTime();

  const [now, setNow] = useState(() => Date.now());
  const [phase, setPhase] = useState<RecPhase>("idle");
  const [elapsed, setElapsed] = useState(0);
  const [take, setTake] = useState<Take | null>(null);
  const [hitMax, setHitMax] = useState(false);
  const [micError, setMicError] = useState<string | null>(null);
  const [consent, setConsent] = useState(false);
  const [goneByServer, setGoneByServer] = useState(false);
  const [created, setCreated] = useState<Voice | null>(null);

  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const timerRef = useRef<number | null>(null);
  const startedRef = useRef(0);
  const takeUrlRef = useRef<string | null>(null);

  const expired = goneByServer || (Number.isFinite(expiresAt) && now >= expiresAt);
  const minutesLeft = Math.max(0, Math.ceil((expiresAt - now) / 60_000));

  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, []);

  function stopTimer() {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }

  function releaseStream() {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
  }

  function stopRecording(reachedMax = false) {
    stopTimer();
    if (reachedMax) setHitMax(true);
    const rec = recorderRef.current;
    if (rec && rec.state !== "inactive") rec.stop();
  }

  function discardTake() {
    if (takeUrlRef.current) URL.revokeObjectURL(takeUrlRef.current);
    takeUrlRef.current = null;
    setTake(null);
  }

  // Unmount (dialog closed, new script): stop the mic and free the take.
  useEffect(
    () => () => {
      stopTimer();
      const rec = recorderRef.current;
      if (rec) {
        rec.ondataavailable = null;
        rec.onstop = null;
        if (rec.state !== "inactive") rec.stop();
      }
      releaseStream();
      if (takeUrlRef.current) URL.revokeObjectURL(takeUrlRef.current);
    },
    [],
  );

  async function startRecording() {
    setMicError(null);
    setHitMax(false);
    discardTake();
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setMicError("This browser cannot record audio. Use a recent Chrome, Edge, Firefox or Safari over https.");
      return;
    }
    preview.stop();
    setPhase("starting");
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
    } catch (err) {
      setPhase("idle");
      setMicError(micErrorMessage(err));
      return;
    }
    streamRef.current = stream;
    const mime = pickMime();
    let rec: MediaRecorder;
    try {
      rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    } catch {
      releaseStream();
      setPhase("idle");
      setMicError("This browser cannot record audio in a format we accept. Try Chrome or Safari.");
      return;
    }
    const chunks: Blob[] = [];
    rec.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) chunks.push(e.data);
    };
    rec.onstop = () => {
      stopTimer();
      releaseStream();
      const type = rec.mimeType || mime || "audio/webm";
      const blob = new Blob(chunks, { type });
      const seconds = (Date.now() - startedRef.current) / 1000;
      recorderRef.current = null;
      setPhase("idle");
      setElapsed(seconds);
      if (blob.size === 0) {
        setMicError("Nothing was recorded. Check the microphone and try again.");
        return;
      }
      const url = URL.createObjectURL(blob);
      takeUrlRef.current = url;
      setTake({ blob, url, seconds, mime: type });
    };
    recorderRef.current = rec;
    startedRef.current = Date.now();
    setElapsed(0);
    rec.start(1000);
    setPhase("recording");
    timerRef.current = window.setInterval(() => {
      const s = (Date.now() - startedRef.current) / 1000;
      setElapsed(s);
      if (s >= maxS) stopRecording(true);
    }, 200);
  }

  const upload = useMutation({
    mutationFn: () => {
      if (!take) throw new Error("Record the script first.");
      return voicesApi.clone({
        name: details.name.trim() || details.speaker.trim(),
        language: details.language,
        challenge_id: script.challenge_id,
        audio: take.blob,
        filename: `consent-take.${extensionFor(take.mime)}`,
        speaker_is_owner: details.owner,
        gender: details.gender || null,
      });
    },
    onSuccess: (v) => {
      setCreated(v);
      queryClient.invalidateQueries({ queryKey: voiceKeys.all });
    },
    onError: (err) => {
      if (isApiError(err, 410)) setGoneByServer(true);
    },
  });

  if (created) {
    return (
      <div className="space-y-4">
        <Alert tone="success" title={`${created.name} is ready`}>
          Your agents can now speak in this voice. Choose it in the agent builder under Voice. Agents still say they are an AI assistant at the start of every call.
        </Alert>
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <PreviewButton preview={preview} voiceId={created.id} language={details.language} size="default" label="Play a sample" />
          <Button onClick={() => onDone(created)}>
            <Check className="mr-2 h-4 w-4" />
            Done
          </Button>
        </div>
      </div>
    );
  }

  const recording = phase === "recording";
  const tooShort = take !== null && take.seconds < minS;
  const canUpload = Boolean(take) && !tooShort && consent && !expired && !upload.isPending && !recording;
  const uploadError = upload.error;

  return (
    <div className="space-y-5">
      {expired ? (
        <Alert
          tone="warning"
          title="This script has expired"
          action={
            <Button size="sm" onClick={onNewScript} disabled={refreshing}>
              {refreshing ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <RefreshCw className="mr-2 h-4 w-4" />}
              Get a new script
            </Button>
          }
        >
          Scripts work once and only for 15 minutes. A new script has new code words, so record again after you get it.
        </Alert>
      ) : (
        <p className="text-sm text-muted-foreground">
          Script for <span className="font-medium text-slate-900">{details.speaker.trim()}</span> in {voiceLanguageLabel(details.language)}. Valid until{" "}
          {timeOfDay(script.expires_at)} ({minutesLeft} min left).
        </p>
      )}
      {Boolean(refreshError) && <Alert tone="error">{refreshError instanceof Error ? refreshError.message : "A new script did not load."}</Alert>}

      <div className="space-y-3 rounded-xl border bg-slate-50/60 p-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">1. Read this first</p>
          <p className="mt-1 whitespace-pre-line text-base leading-relaxed text-slate-900">{script.text}</p>
        </div>
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">2. Then keep talking, for example</p>
          <p className="mt-1 whitespace-pre-line text-sm leading-relaxed text-slate-700">{script.continue_text}</p>
        </div>
      </div>

      {script.instructions && <Alert tone="info">{script.instructions}</Alert>}

      <div className="rounded-xl border p-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-3">
            <span
              className={cn("h-3 w-3 rounded-full", recording ? "animate-pulse bg-red-500" : "bg-slate-300")}
              aria-hidden="true"
            />
            <span className="font-mono text-2xl font-semibold tabular-nums text-slate-900" aria-live="polite">
              {clock(recording ? elapsed : take?.seconds ?? 0)}
            </span>
            <span className="text-sm text-muted-foreground">/ {clock(maxS)}</span>
          </div>
          <div className="flex gap-2">
            {recording ? (
              <Button variant="destructive" onClick={() => stopRecording()}>
                <Square className="mr-2 h-4 w-4" />
                Stop
              </Button>
            ) : (
              <Button onClick={startRecording} disabled={phase === "starting" || expired || upload.isPending} variant={take ? "outline" : "default"}>
                {phase === "starting" ? (
                  <Spinner className="mr-2 h-4 w-4" />
                ) : take ? (
                  <RotateCcw className="mr-2 h-4 w-4" />
                ) : (
                  <Mic className="mr-2 h-4 w-4" />
                )}
                {take ? "Record again" : "Record"}
              </Button>
            )}
          </div>
        </div>

        {recording && (
          <div className="mt-3 space-y-1.5">
            <Progress value={(elapsed / minS) * 100} />
            <p className="text-xs text-muted-foreground">
              {elapsed < minS
                ? `Keep talking: ${Math.ceil(minS - elapsed)} s more to reach the minimum of ${minS} s.`
                : `Enough recorded. Stop whenever you like; recording stops on its own at ${clock(maxS)}.`}
            </p>
          </div>
        )}

        {!recording && !take && !micError && (
          <p className="mt-3 text-xs text-muted-foreground">
            One continuous take in a quiet room, with only the speaker talking. Speak for at least {minS} seconds.
          </p>
        )}

        {micError && (
          <Alert tone="error" className="mt-3" title="Cannot use the microphone">
            {micError}
          </Alert>
        )}

        {take && !recording && (
          <div className="mt-4 space-y-3">
            <audio controls src={take.url} className="w-full" />
            {hitMax && <p className="text-xs text-muted-foreground">Recording stopped at the {clock(maxS)} limit.</p>}
            {tooShort && (
              <Alert tone="warning">
                This take is {Math.round(take.seconds)} seconds. Record again and keep talking for at least {minS} seconds.
              </Alert>
            )}
          </div>
        )}
      </div>

      <label className="flex cursor-pointer items-start gap-3 rounded-xl border p-4">
        <input
          type="checkbox"
          className="mt-0.5 h-4 w-4 accent-sangam-600"
          checked={consent}
          onChange={(e) => setConsent(e.target.checked)}
        />
        <span className="text-sm text-slate-900">{CONSENT_TEXT}</span>
      </label>

      {uploadError && !isApiError(uploadError, 410) && (
        <Alert tone="error" title="The voice was not created">
          {uploadError instanceof Error ? uploadError.message : "Please try again."}
        </Alert>
      )}

      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-between">
        <Button variant="ghost" onClick={onBack} disabled={recording || upload.isPending}>
          Change details
        </Button>
        <Button onClick={() => upload.mutate()} disabled={!canUpload}>
          {upload.isPending ? <Spinner className="mr-2 h-4 w-4 text-white" /> : <Upload className="mr-2 h-4 w-4" />}
          {upload.isPending ? "Checking the recording" : "Create voice"}
        </Button>
      </div>
      {upload.isPending && <p className="text-right text-xs text-muted-foreground">This takes about 10 seconds.</p>}
    </div>
  );
}
