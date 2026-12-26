import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  GoogleAuthProvider,
  createUserWithEmailAndPassword,
  onIdTokenChanged,
  reload,
  sendEmailVerification,
  sendPasswordResetEmail,
  signInWithEmailAndPassword,
  signInWithPopup,
  signOut,
  updateProfile,
  type User,
} from "firebase/auth";
import { firebaseAuth, firebaseConfigured, missingFirebaseEnv } from "./firebase";
import { setAccessTokenGetter } from "./api";

interface AuthContextType {
  /** False when the Firebase env vars are missing: show the setup message. */
  configured: boolean;
  missingEnv: string[];
  user: User | null;
  /** True until Firebase has restored (or ruled out) a session. */
  isLoading: boolean;
  isAuthenticated: boolean;
  /** Email/password accounts must verify; Google accounts are verified by Google. */
  needsVerification: boolean;
  signInWithGoogle: () => Promise<void>;
  signInWithEmail: (email: string, password: string) => Promise<void>;
  signUpWithEmail: (email: string, password: string, name?: string) => Promise<void>;
  resendVerification: () => Promise<void>;
  /** Reloads the user from Firebase; returns true when the email is now verified. */
  refreshVerification: () => Promise<boolean>;
  resetPassword: (email: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | null>(null);

function notConfigured(): never {
  throw new Error("Sign-in is not set up on this site yet.");
}

function verifyUrl() {
  return { url: `${window.location.origin}/login`, handleCodeInApp: false };
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const auth = firebaseAuth();
  const [user, setUser] = useState<User | null>(auth?.currentUser ?? null);
  const [isLoading, setIsLoading] = useState<boolean>(Boolean(auth));
  // Bumped after reload() so consumers see the new emailVerified value.
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (!auth) {
      setAccessTokenGetter(() => null);
      return;
    }
    // getIdToken() returns the cached token and refreshes it when it is near expiry.
    setAccessTokenGetter(async () => (auth.currentUser ? auth.currentUser.getIdToken() : null));
    return onIdTokenChanged(auth, (next) => {
      setUser(next);
      setIsLoading(false);
    });
  }, [auth]);

  const value = useMemo<AuthContextType>(() => {
    const isPasswordUser = Boolean(user?.providerData.some((p) => p.providerId === "password"));
    const needsVerification = Boolean(user && isPasswordUser && !user.emailVerified);
    return {
      configured: firebaseConfigured,
      missingEnv: missingFirebaseEnv,
      user,
      isLoading,
      isAuthenticated: Boolean(user),
      needsVerification,
      signInWithGoogle: async () => {
        if (!auth) notConfigured();
        const provider = new GoogleAuthProvider();
        provider.setCustomParameters({ prompt: "select_account" });
        await signInWithPopup(auth, provider);
      },
      signInWithEmail: async (email, password) => {
        if (!auth) notConfigured();
        await signInWithEmailAndPassword(auth, email.trim(), password);
      },
      signUpWithEmail: async (email, password, name) => {
        if (!auth) notConfigured();
        const cred = await createUserWithEmailAndPassword(auth, email.trim(), password);
        if (name?.trim()) await updateProfile(cred.user, { displayName: name.trim() });
        await sendEmailVerification(cred.user, verifyUrl());
      },
      resendVerification: async () => {
        if (!auth?.currentUser) notConfigured();
        await sendEmailVerification(auth.currentUser, verifyUrl());
      },
      refreshVerification: async () => {
        if (!auth?.currentUser) return false;
        await reload(auth.currentUser);
        // Force a fresh ID token so the backend sees email_verified=true.
        await auth.currentUser.getIdToken(true);
        setUser(auth.currentUser);
        setVersion((v) => v + 1);
        return auth.currentUser.emailVerified;
      },
      resetPassword: async (email) => {
        if (!auth) notConfigured();
        await sendPasswordResetEmail(auth, email.trim(), verifyUrl());
      },
      logout: async () => {
        if (auth) await signOut(auth);
      },
    };
    // `version` forces a new value after reload() mutates the same User object.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [auth, user, isLoading, version]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}

/** Firebase error codes in words a business owner can act on. */
export function authErrorMessage(err: unknown): string {
  const code = (err as { code?: string } | null)?.code ?? "";
  switch (code) {
    case "auth/invalid-credential":
    case "auth/wrong-password":
    case "auth/user-not-found":
    case "auth/invalid-login-credentials":
      return "That email and password do not match. Check them or reset your password.";
    case "auth/email-already-in-use":
      return "An account with this email already exists. Sign in instead.";
    case "auth/invalid-email":
      return "Enter a valid email address.";
    case "auth/weak-password":
      return "Use a password with at least 8 characters.";
    case "auth/too-many-requests":
      return "Too many attempts. Wait a few minutes and try again.";
    case "auth/popup-closed-by-user":
    case "auth/cancelled-popup-request":
      return "The Google sign-in window was closed before finishing.";
    case "auth/popup-blocked":
      return "Your browser blocked the Google sign-in window. Allow pop-ups for this site and try again.";
    case "auth/network-request-failed":
      return "Network problem. Check your connection and try again.";
    case "auth/unauthorized-domain":
      return "This website is not yet allowed to sign in with Firebase. Add it under Authentication > Settings > Authorized domains.";
    case "auth/operation-not-allowed":
      return "This sign-in method is not turned on for the Firebase project.";
    default:
      return err instanceof Error ? err.message : "Something went wrong. Please try again.";
  }
}
