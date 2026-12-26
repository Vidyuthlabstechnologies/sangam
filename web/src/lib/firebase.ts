import { initializeApp, type FirebaseApp } from "firebase/app";
import { getAuth, type Auth } from "firebase/auth";

/**
 * Firebase web config, from env only (the repo is public). Same Firebase project
 * as the Android app. The API key is a public identifier, but still keep it out
 * of git: set it in .env.local or the hosting build environment.
 */
const config = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN || "sangamitra-ai.firebaseapp.com",
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID || "sangamitra-ai",
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
};

export const missingFirebaseEnv: string[] = [
  !config.apiKey && "VITE_FIREBASE_API_KEY",
  !config.appId && "VITE_FIREBASE_APP_ID",
].filter((v): v is string => Boolean(v));

export const firebaseConfigured = missingFirebaseEnv.length === 0;

let app: FirebaseApp | null = null;
let auth: Auth | null = null;

/** The Auth instance, or null when the Firebase env vars are missing. */
export function firebaseAuth(): Auth | null {
  if (!firebaseConfigured) return null;
  if (!auth) {
    app = initializeApp(config);
    auth = getAuth(app);
    auth.useDeviceLanguage();
  }
  return auth;
}
