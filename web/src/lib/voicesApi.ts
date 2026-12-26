/**
 * Voices API client: stock Bulbul voices, consented voice cloning and previews.
 *
 * Contract: VOICES.md (voices thread). Every route takes the usual bearer token
 * and the caller's own business. Voice ids are "bulbul:<speaker>" (stock) or
 * "clone:<uuid>" (this business's cloned voice). Languages are the short codes
 * the agent API uses (te hi en kn ta ml mr gu bn pa od as).
 */
import { http } from "./api";

export type VoiceKind = "stock" | "cloned";
export type VoiceStatus = "ready" | "processing" | "failed";

export interface Voice {
  id: string;
  name: string;
  language: string | null;
  gender: string | null;
  description: string | null;
  kind: VoiceKind;
  status: VoiceStatus;
  /** Always null today; use POST /voices/preview. */
  preview_url: string | null;
  speaker_name: string | null;
  created_at: string | null;
}

export interface ConsentScript {
  challenge_id: string;
  language: string;
  /** The consent paragraph, with its two code words. Read first. */
  text: string;
  /** Read after `text` to reach the minimum length. */
  continue_text: string;
  expires_at: string;
  min_seconds: number;
  max_seconds: number;
  instructions: string;
}

export interface CloneInput {
  name: string;
  language: string;
  challenge_id: string;
  audio: Blob;
  /** File name for the upload, with an extension matching the recording. */
  filename: string;
  speaker_is_owner?: boolean;
  gender?: string | null;
}

/** Most cloned voices a business can keep (VOICE_CLONE_LIMIT_PER_TENANT). */
export const VOICE_CLONE_LIMIT = 5;

export const voiceKeys = {
  all: ["voices"] as const,
  list: (language: string) => ["voices", "list", language] as const,
};

const enc = encodeURIComponent;

export const voicesApi = {
  /** Stock voices for the language plus this business's cloned voices (clones speak every language). */
  list: (language: string) => http.get<Voice[]>(`/voices?language=${enc(language)}`),
  consentScript: (body: { language: string; speaker_name: string }) => http.post<ConsentScript>("/voices/consent-script", body),
  clone: (input: CloneInput) => {
    const form = new FormData();
    form.append("name", input.name);
    form.append("language", input.language);
    form.append("challenge_id", input.challenge_id);
    form.append("consent", "true");
    form.append("audio", input.audio, input.filename);
    if (input.speaker_is_owner !== undefined) form.append("speaker_is_owner", String(input.speaker_is_owner));
    if (input.gender) form.append("gender", input.gender);
    return http.postForm<Voice>("/voices/clone", form);
  },
  /** audio/wav, 24 kHz. text is at most 300 characters. */
  preview: (body: { voice_id: string; text: string; language: string }) =>
    http.postBlob("/voices/preview", { ...body, text: body.text.slice(0, 300) }),
  /** Cloned voices only; stock voices answer 403. */
  remove: (voiceId: string) => http.delete<void>(`/voices/${enc(voiceId)}`),
};

/** The 12 languages the voices service speaks. Assamese is voice-only (agents do not offer it yet). */
export const VOICE_LANGUAGES: { code: string; label: string; native: string }[] = [
  { code: "hi", label: "Hindi", native: "हिन्दी" },
  { code: "en", label: "English", native: "English" },
  { code: "te", label: "Telugu", native: "తెలుగు" },
  { code: "ta", label: "Tamil", native: "தமிழ்" },
  { code: "kn", label: "Kannada", native: "ಕನ್ನಡ" },
  { code: "ml", label: "Malayalam", native: "മലയാളം" },
  { code: "mr", label: "Marathi", native: "मराठी" },
  { code: "gu", label: "Gujarati", native: "ગુજરાતી" },
  { code: "bn", label: "Bengali", native: "বাংলা" },
  { code: "pa", label: "Punjabi", native: "ਪੰਜਾਬੀ" },
  { code: "od", label: "Odia", native: "ଓଡ଼ିଆ" },
  { code: "as", label: "Assamese", native: "অসমীয়া" },
];

/** "hi-IN", "HI" or "or" to the voices service's short code. */
export function toVoiceLanguage(code: string | null | undefined): string {
  const short = (code ?? "").split("-")[0].toLowerCase();
  if (short === "or") return "od";
  return VOICE_LANGUAGES.some((l) => l.code === short) ? short : "hi";
}

export function voiceLanguageLabel(code: string | null | undefined): string {
  return VOICE_LANGUAGES.find((l) => l.code === code)?.label ?? code ?? "";
}

/** A short line to preview a voice in each language. */
export const SAMPLE_LINES: Record<string, string> = {
  hi: "नमस्ते! आपकी एआई कॉल पर यह आवाज़ ऐसी सुनाई देगी। बताइए, आज हम आपकी कैसे मदद करें?",
  en: "Hello! This is how your AI assistant will sound on calls. How may I help you today?",
  te: "నమస్కారం! మీ ఏఐ కాల్స్‌లో ఈ గొంతు ఇలా వినిపిస్తుంది. ఈ రోజు మీకు ఎలా సహాయం చేయగలను?",
  ta: "வணக்கம்! உங்கள் AI அழைப்புகளில் இந்தக் குரல் இப்படித்தான் ஒலிக்கும். இன்று உங்களுக்கு எப்படி உதவலாம்?",
  kn: "ನಮಸ್ಕಾರ! ನಿಮ್ಮ ಎಐ ಕರೆಗಳಲ್ಲಿ ಈ ಧ್ವನಿ ಹೀಗೆ ಕೇಳಿಸುತ್ತದೆ. ಇಂದು ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?",
  ml: "നമസ്കാരം! നിങ്ങളുടെ എഐ കോളുകളിൽ ഈ ശബ്ദം ഇങ്ങനെയാണ് കേൾക്കുക. ഇന്ന് ഞാൻ എങ്ങനെ സഹായിക്കണം?",
  mr: "नमस्कार! तुमच्या एआय कॉलमध्ये हा आवाज असा ऐकू येईल. आज मी तुमची कशी मदत करू?",
  gu: "નમસ્તે! તમારા એઆઈ કૉલમાં આ અવાજ આવો સંભળાશે. આજે હું તમારી કેવી રીતે મદદ કરું?",
  bn: "নমস্কার! আপনার এআই কলে এই কণ্ঠস্বর এমন শোনাবে। আজ আমি আপনাকে কীভাবে সাহায্য করতে পারি?",
  pa: "ਸਤ ਸ੍ਰੀ ਅਕਾਲ! ਤੁਹਾਡੀਆਂ ਏਆਈ ਕਾਲਾਂ ਵਿੱਚ ਇਹ ਆਵਾਜ਼ ਇਸ ਤਰ੍ਹਾਂ ਸੁਣਾਈ ਦੇਵੇਗੀ। ਅੱਜ ਮੈਂ ਤੁਹਾਡੀ ਕਿਵੇਂ ਮਦਦ ਕਰਾਂ?",
  od: "ନମସ୍କାର! ଆପଣଙ୍କ ଏଆଇ କଲରେ ଏହି ସ୍ୱର ଏମିତି ଶୁଣାଯିବ। ଆଜି ମୁଁ ଆପଣଙ୍କୁ କିପରି ସାହାଯ୍ୟ କରିପାରିବି?",
  as: "নমস্কাৰ! আপোনাৰ এআই কলত এই মাত এনেদৰে শুনা যাব। আজি মই আপোনাক কেনেকৈ সহায় কৰিব পাৰোঁ?",
};

export function sampleLine(language: string): string {
  return SAMPLE_LINES[language] ?? SAMPLE_LINES.en;
}
