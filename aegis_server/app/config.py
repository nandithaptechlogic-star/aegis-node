import os
import secrets

ENV = os.getenv("AEGIS_ENV", "development").strip().lower()
IS_PROD = ENV == "production"

DEFAULT_DB = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "aegis.db"))
DATABASE_URL = os.getenv("AEGIS_DATABASE_URL", f"sqlite:///{DEFAULT_DB}")

# PostgreSQL connection pool tuning
DB_POOL_SIZE = int(os.getenv("AEGIS_DB_POOL_SIZE", "10"))
DB_MAX_OVERFLOW = int(os.getenv("AEGIS_DB_MAX_OVERFLOW", "20"))
DB_POOL_TIMEOUT = int(os.getenv("AEGIS_DB_POOL_TIMEOUT", "30"))
DB_POOL_RECYCLE = int(os.getenv("AEGIS_DB_POOL_RECYCLE", "1800"))

KEY_FILE = os.path.join(os.path.dirname(__file__), "..", ".secret_key")
_ENV_SECRET_KEY = os.getenv("AEGIS_SECRET_KEY")
SECRET_KEY = _ENV_SECRET_KEY
_USED_DEV_KEY_FALLBACK = False

if not SECRET_KEY and not IS_PROD:
    if os.path.exists(KEY_FILE):
        try:
            with open(KEY_FILE, "r", encoding="utf-8") as f:
                SECRET_KEY = f.read().strip()
        except Exception:
            pass
    if not SECRET_KEY:
        SECRET_KEY = secrets.token_urlsafe(48)
        _USED_DEV_KEY_FALLBACK = True
        try:
            with open(KEY_FILE, "w", encoding="utf-8") as f:
                f.write(SECRET_KEY)
        except Exception:
            pass
elif not SECRET_KEY:
    SECRET_KEY = ""

ACCESS_TTL_MIN = int(os.getenv("AEGIS_ACCESS_TTL_MIN", "15"))
REFRESH_TTL_DAYS = int(os.getenv("AEGIS_REFRESH_TTL_DAYS", "7"))
WS_TICKET_TTL_SEC = int(os.getenv("AEGIS_WS_TICKET_TTL_SEC", "60"))
BUNDLE_TOKEN_TTL_MIN = int(os.getenv("AEGIS_BUNDLE_TOKEN_TTL_MIN", "30"))
BUNDLE_TOKEN_MAX_USES = int(os.getenv("AEGIS_BUNDLE_TOKEN_MAX_USES", "25"))
PUBLIC_URL = os.getenv("AEGIS_PUBLIC_URL", "").strip().rstrip("/")
SERVER_PORT = int(os.getenv("AEGIS_SERVER_PORT", "8000"))
LOG_DIR = os.getenv("AEGIS_LOG_DIR", os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "logs")))

ADMIN_USER = os.getenv("AEGIS_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.getenv("AEGIS_ADMIN_PASSWORD")
ENROLL_KEY = os.getenv("AEGIS_ENROLL_KEY", "")
DEV_SEED = os.getenv("AEGIS_DEV_SEED", "false").lower() in ("true", "1", "yes")

LOG_FORMAT = os.getenv("AEGIS_LOG_FORMAT", "json" if IS_PROD else "text").strip().lower()

MODEL_PATH = os.getenv("AEGIS_MODEL_PATH", "model/aegis_iforest.joblib")
OFFLINE_AFTER_S = int(os.getenv("AEGIS_OFFLINE_AFTER_S", "60"))
ALERT_WEBHOOK_URL = os.getenv("AEGIS_ALERT_WEBHOOK_URL", "")

# Security & Rate Limiting
LOGIN_MAX_ATTEMPTS = int(os.getenv("AEGIS_LOGIN_MAX_ATTEMPTS", "10"))
LOGIN_WINDOW_S = int(os.getenv("AEGIS_LOGIN_WINDOW_S", "300"))
ALLOW_PRIVATE_WEBHOOKS = os.getenv("AEGIS_ALLOW_PRIVATE_WEBHOOKS", "false").lower() in ("true", "1", "yes")

# Storage Lifecycle & Retention
RETENTION_DAYS = int(os.getenv("AEGIS_RETENTION_DAYS", "30"))
RETENTION_INTERVAL_S = int(os.getenv("AEGIS_RETENTION_INTERVAL_S", "3600"))

# Auto-Retrain & Drift Gating
AUTO_RETRAIN_ENABLED = os.getenv("AEGIS_AUTO_RETRAIN", "true").lower() in ("true", "1", "yes")
AUTO_RETRAIN_INTERVAL_S = int(os.getenv("AEGIS_AUTO_RETRAIN_INTERVAL_S", "3600"))
AUTO_RETRAIN_MIN_SAMPLES = int(os.getenv("AEGIS_AUTO_RETRAIN_MIN_SAMPLES", "300"))
RETRAIN_MAX_EMA = float(os.getenv("AEGIS_RETRAIN_MAX_EMA", "0.50"))
RETRAIN_MAX_PW = float(os.getenv("AEGIS_RETRAIN_MAX_PW", "0.10"))
RETRAIN_MAX_DRIFT = float(os.getenv("AEGIS_RETRAIN_MAX_DRIFT", "0.35"))
RETRAIN_MAX_SLOPE = float(os.getenv("AEGIS_RETRAIN_MAX_SLOPE", "0.50"))

# Feature Engineering & Triage Thresholds (Single Source of Truth)
AMBIENT_TEMP_C = float(os.getenv("AEGIS_AMBIENT_TEMP_C", "25.0"))
SHORT_WINDOW_N = int(os.getenv("AEGIS_SHORT_WINDOW_N", "15"))
LONG_WINDOW_N = int(os.getenv("AEGIS_LONG_WINDOW_N", "450"))
MIN_DRIFT_SAMPLES = int(os.getenv("AEGIS_MIN_DRIFT_SAMPLES", "12"))

TAU = 0.65
WINDOW_K = 20
ALPHA = 0.3
WARN_PW, CRIT_PW, CRIT_EMA = 0.30, 0.70, 0.85
MIN_WINDOW = 5

_WEAK_MARKERS = ("replace-with", "changeme", "placeholder", "example", "default", "secret")


def _looks_placeholder(val: str) -> bool:
    low = val.strip().lower()
    return any(m in low for m in _WEAK_MARKERS)


def validate_production_config():
    """Fail fast in production when required secrets or safe flags are missing/weak."""
    if not IS_PROD:
        return
    if _USED_DEV_KEY_FALLBACK or not _ENV_SECRET_KEY:
        raise RuntimeError("AEGIS_SECRET_KEY must be explicitly set in production (dev fallback is forbidden).")
    if len(_ENV_SECRET_KEY.strip()) < 32 or _looks_placeholder(_ENV_SECRET_KEY):
        raise RuntimeError("AEGIS_SECRET_KEY must be at least 32 random characters and not a placeholder in production.")
    if not ENROLL_KEY or len(ENROLL_KEY.strip()) < 16 or _looks_placeholder(ENROLL_KEY):
        raise RuntimeError("AEGIS_ENROLL_KEY must be set (>= 16 chars, non-placeholder) in production.")
    if DEV_SEED:
        raise RuntimeError("AEGIS_DEV_SEED=true is forbidden when AEGIS_ENV=production.")


validate_production_config()
