"""Optional Firebase Authentication + Firestore profile sync for the web admin.

This module is deliberately isolated from the Telegram bot: it never reads or
writes the bot token, bot connection/settings, polling state, wallet, payment
or supplier configuration. Firebase is only an alternative way to prove "this
is the admin" on the website; the existing ADMIN_PASSWORD login always remains
as fallback/recovery.

Security rules enforced here:
- ID tokens are verified server-side with the Firebase Admin SDK. A UID or
  email sent by the frontend alone is never trusted.
- Only verified emails listed in FIREBASE_ADMIN_EMAILS may become admin.
- Firestore (when Admin credentials are configured) stores only a non-secret
  admin profile/setup-status document at users/{uid}. Bot tokens, FamGateway
  or supplier API keys, Gmail/App passwords and wallet/payment secrets are
  never written to Firestore.
"""
import json
import os


class FirebaseAuthError(Exception):
    def __init__(self, message, status_code=401):
        super().__init__(message)
        self.status_code = status_code


def project_id() -> str:
    return os.environ.get("FIREBASE_PROJECT_ID", "kalam-panel-1").strip()


def admin_emails() -> set:
    raw = os.environ.get("FIREBASE_ADMIN_EMAILS", "kalam172010@gmail.com")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def _service_account_info():
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return None
    try:
        info = json.loads(raw)
    except Exception:
        return None
    if isinstance(info, dict) and info.get("private_key"):
        # Render env values often carry literal \n sequences.
        info["private_key"] = info["private_key"].replace("\\n", "\n")
        return info
    return None


def credentials_configured() -> bool:
    return bool(_service_account_info()
                or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip())


def firebase_enabled() -> bool:
    """True when Firebase admin login can actually be used."""
    return bool(project_id() and admin_emails())


def auth_config() -> dict:
    """Public, secret-free config for the login page."""
    return {
        "firebase_enabled": firebase_enabled(),
        "admin_password_login": True,  # always kept as fallback/recovery
        "firestore_sync_enabled": bool(project_id() and credentials_configured()),
    }


_app = None


def _firebase_app():
    global _app
    if _app is not None:
        return _app
    if not project_id():
        raise FirebaseAuthError("Firebase login is not configured", 503)
    try:
        import firebase_admin
        from firebase_admin import credentials
    except ImportError as exc:
        raise FirebaseAuthError("Firebase Admin SDK is not installed", 503) from exc
    try:
        _app = firebase_admin.get_app()
        return _app
    except ValueError:
        pass
    info = _service_account_info()
    cred_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if info:
        cred = credentials.Certificate(info)
    elif cred_path:
        cred = credentials.Certificate(cred_path)
    else:
        # ID-token verification only needs the project ID (Google certs are
        # fetched by the SDK). Firestore sync stays off without credentials.
        cred = None
    options = {"projectId": project_id()}
    _app = firebase_admin.initialize_app(cred, options)
    return _app


def verify_id_token(id_token: str) -> dict:
    """Verify a Firebase ID token server-side; return its claims.

    Raises FirebaseAuthError for missing/invalid/expired tokens or when
    Firebase is not configured. Never trust unverified frontend values.
    """
    if not firebase_enabled():
        raise FirebaseAuthError(
            "Firebase login is not configured. Use the admin password login.", 503)
    if not id_token or not isinstance(id_token, str):
        raise FirebaseAuthError("Firebase ID token required")
    app = _firebase_app()
    try:
        from firebase_admin import auth as firebase_auth_admin
        claims = firebase_auth_admin.verify_id_token(id_token, app=app)
    except FirebaseAuthError:
        raise
    except Exception as exc:
        raise FirebaseAuthError("Invalid or expired Firebase login") from exc
    if not claims.get("uid"):
        raise FirebaseAuthError("Invalid Firebase login")
    return claims


def check_admin_claims(claims: dict) -> tuple:
    """Return (uid, email) only for a verified, allow-listed admin email."""
    uid = str(claims.get("uid") or "")
    email = str(claims.get("email") or "").strip().lower()
    if not uid or not email:
        raise FirebaseAuthError("Firebase account has no email address")
    if not claims.get("email_verified"):
        raise FirebaseAuthError(
            "Verify your Firebase email first, then sign in again.", 403)
    if email not in admin_emails():
        raise FirebaseAuthError(
            "This Firebase account is not an admin for this dashboard.", 403)
    return uid, email


def _firestore_client():
    """Firestore client, or None when Admin credentials are not configured."""
    if not (project_id() and credentials_configured()):
        return None
    try:
        from firebase_admin import firestore
        return firestore.client(app=_firebase_app())
    except Exception:
        return None


# Keys that must never reach Firestore, even if a caller passes them.
_FORBIDDEN_PROFILE_KEYS = (
    "token", "secret", "password", "api_key", "apikey", "key", "credential",
    "chat_id", "wallet", "balance", "upi", "gmail",
)


def safe_profile(profile: dict) -> dict:
    """Drop anything that looks secret before writing to Firestore."""
    out = {}
    for name, value in (profile or {}).items():
        lowered = str(name).lower()
        if any(bad in lowered for bad in _FORBIDDEN_PROFILE_KEYS):
            continue
        if isinstance(value, (str, bool, int, float)) or value is None:
            out[str(name)] = value
    return out


def sync_admin_profile(uid: str, profile: dict) -> bool:
    """Best-effort write of the non-secret admin profile to users/{uid}.

    Returns False (without raising) when Firestore is not configured or the
    write fails, so Firebase login never depends on Firestore availability.
    """
    client = _firestore_client()
    if client is None or not uid:
        return False
    try:
        from firebase_admin import firestore
        data = safe_profile(profile)
        data["updated_at"] = firestore.SERVER_TIMESTAMP
        client.collection("users").document(uid).set(data, merge=True)
        return True
    except Exception:
        return False
