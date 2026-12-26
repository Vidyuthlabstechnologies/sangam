import { useCallback, useEffect, useRef, useState } from "react";
import { Play, Square } from "lucide-react";
import { Button } from "./ui/button";
import { Spinner } from "./States";
import { sampleLine, voicesApi } from "../lib/voicesApi";

type PreviewState = { voiceId: string; phase: "loading" | "playing" } | null;

/**
 * Plays one voice preview at a time: POST /voices/preview, then an Audio element
 * on a Blob URL that is revoked when playback ends, stops or the component unmounts.
 */
export function useVoicePreview() {
  const [state, setState] = useState<PreviewState>(null);
  const [error, setError] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlRef = useRef<string | null>(null);
  const tokenRef = useRef(0);

  const release = useCallback(() => {
    if (audioRef.current) {
      audioRef.current.onended = null;
      audioRef.current.onerror = null;
      audioRef.current.pause();
      audioRef.current = null;
    }
    if (urlRef.current) {
      URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
    }
  }, []);

  const stop = useCallback(() => {
    tokenRef.current += 1;
    release();
    setState(null);
  }, [release]);

  const play = useCallback(
    async (voiceId: string, language: string, text?: string) => {
      stop();
      const token = tokenRef.current;
      setError(null);
      setState({ voiceId, phase: "loading" });
      try {
        const blob = await voicesApi.preview({ voice_id: voiceId, language, text: text ?? sampleLine(language) });
        if (token !== tokenRef.current) return;
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        urlRef.current = url;
        audioRef.current = audio;
        audio.onended = () => {
          if (token === tokenRef.current) stop();
        };
        audio.onerror = () => {
          if (token !== tokenRef.current) return;
          stop();
          setError("This preview could not be played.");
        };
        setState({ voiceId, phase: "playing" });
        await audio.play();
      } catch (err) {
        if (token !== tokenRef.current) return;
        stop();
        setError(err instanceof Error ? err.message : "The preview did not load.");
      }
    },
    [stop],
  );

  useEffect(() => () => {
    tokenRef.current += 1;
    release();
  }, [release]);

  return { state, error, play, stop, clearError: () => setError(null) };
}

export type VoicePreview = ReturnType<typeof useVoicePreview>;

/** Play / stop button bound to a shared useVoicePreview(). */
export function PreviewButton({
  preview,
  voiceId,
  language,
  disabled,
  label = "Play",
  size = "sm",
}: {
  preview: VoicePreview;
  voiceId: string | null;
  language: string;
  disabled?: boolean;
  label?: string;
  size?: "sm" | "default";
}) {
  const mine = Boolean(voiceId) && preview.state?.voiceId === voiceId;
  const loading = mine && preview.state?.phase === "loading";
  const playing = mine && preview.state?.phase === "playing";
  return (
    <Button
      type="button"
      variant="outline"
      size={size}
      disabled={disabled || !voiceId}
      aria-label={playing ? "Stop preview" : `${label} preview`}
      onClick={() => (mine ? preview.stop() : voiceId && preview.play(voiceId, language))}
    >
      {loading ? <Spinner className="mr-2 h-4 w-4" /> : playing ? <Square className="mr-2 h-4 w-4" /> : <Play className="mr-2 h-4 w-4" />}
      {loading ? "Loading" : playing ? "Stop" : label}
    </Button>
  );
}
