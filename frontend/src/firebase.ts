// Optional Firebase Authentication for the WEBSITE admin login only.
//
// Kalam's public Firebase web config is the default; VITE_FIREBASE_* build-time values can override it.
// The Telegram bot, polling, payments and wallet never use Firebase, and
// the existing admin-password login always remains as fallback/recovery.
// The Firebase web config values are public identifiers, not secrets; the
// service-account JSON must never be put in frontend code or env.
import { initializeApp, type FirebaseApp } from "firebase/app";
import {
  createUserWithEmailAndPassword,
  getAuth,
  GoogleAuthProvider,
  sendEmailVerification,
  signInWithEmailAndPassword,
  signInWithPopup,
  signOut,
  type Auth,
  type User,
} from "firebase/auth";

const config = {
  apiKey: (import.meta.env.VITE_FIREBASE_API_KEY as string | undefined) || "AIzaSyAP6iJfGLKNINz_I1JjcgHL5QJtJa9ycfk",
  authDomain: (import.meta.env.VITE_FIREBASE_AUTH_DOMAIN as string | undefined) || "kalam-panel-1.firebaseapp.com",
  projectId: (import.meta.env.VITE_FIREBASE_PROJECT_ID as string | undefined) || "kalam-panel-1",
  storageBucket: (import.meta.env.VITE_FIREBASE_STORAGE_BUCKET as string | undefined) || "kalam-panel-1.firebasestorage.app",
  messagingSenderId: (import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID as string | undefined) || "497335939477",
  appId: (import.meta.env.VITE_FIREBASE_APP_ID as string | undefined) || "1:497335939477:web:db70d6c6c8cbb55c64c69c",
  databaseURL: "https://kalam-panel-1-default-rtdb.firebaseio.com",
  measurementId: "G-MGM94Q73Z9",
};

export const firebaseEnabled = Boolean(config.apiKey && config.authDomain && config.projectId);

let app: FirebaseApp | null = null;
let auth: Auth | null = null;

function getFirebaseAuth(): Auth {
  if (!firebaseEnabled) throw new Error("Firebase login is not configured.");
  if (!app) app = initializeApp(config);
  if (!auth) auth = getAuth(app);
  return auth;
}

async function idTokenOf(user: User): Promise<string> {
  // The backend verifies this token server-side and checks the verified
  // email against FIREBASE_ADMIN_EMAILS before issuing the admin token.
  return user.getIdToken(true);
}

export async function firebaseEmailLogin(email: string, password: string): Promise<string> {
  const cred = await signInWithEmailAndPassword(getFirebaseAuth(), email.trim(), password);
  return idTokenOf(cred.user);
}

export async function firebaseEmailRegister(email: string, password: string): Promise<string> {
  const cred = await createUserWithEmailAndPassword(getFirebaseAuth(), email.trim(), password);
  // Backend requires a verified email, so ask Firebase to send verification.
  try { await sendEmailVerification(cred.user); } catch { /* user can retry from login */ }
  return idTokenOf(cred.user);
}

export async function firebaseGoogleLogin(): Promise<string> {
  const provider = new GoogleAuthProvider();
  const cred = await signInWithPopup(getFirebaseAuth(), provider);
  return idTokenOf(cred.user);
}

export async function firebaseSignOut(): Promise<void> {
  if (!firebaseEnabled || !auth) return;
  try { await signOut(auth); } catch { /* local admin token is already cleared */ }
}

export function firebaseErrorMessage(err: unknown): string {
  const code = (err as { code?: string })?.code || "";
  const known: Record<string, string> = {
    "auth/invalid-credential": "Wrong Firebase email or password.",
    "auth/user-not-found": "No Firebase account for this email. Create one below or use Google.",
    "auth/wrong-password": "Wrong Firebase password.",
    "auth/email-already-in-use": "This email already has a Firebase account. Sign in instead.",
    "auth/weak-password": "Firebase password must be at least 6 characters.",
    "auth/invalid-email": "Enter a valid email address.",
    "auth/popup-closed-by-user": "Google sign-in was closed before finishing.",
    "auth/unauthorized-domain": "This website domain is not in Firebase Authorized domains yet.",
    "auth/operation-not-allowed": "Enable Email/Password and Google in Firebase Authentication first.",
  };
  return known[code] || (err instanceof Error ? err.message : "Firebase login failed.");
}
