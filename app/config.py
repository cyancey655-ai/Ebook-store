"""Central configuration. Every secret comes from the environment — never hardcode."""
import os

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FILES_DIR = os.path.join(BASE_DIR, "files")


def _int_env(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


class Config:
    # Flask — also used to sign download tokens, so keep it secret in production.
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")

    # Public base URL of the deployed app, e.g. https://ebook-store-vj3g.onrender.com
    # Used for Stripe success/cancel redirect URLs.
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://localhost:5000").rstrip("/")

    # --- Stripe ---
    STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
    # Her Stripe account has Managed Payments enabled; Checkout product data
    # needs a tax code (same general code her chat app uses).
    STRIPE_TAX_CODE = os.environ.get("STRIPE_TAX_CODE", "txcd_10000000")

    # How long a post-purchase download link stays valid, in seconds (default 24h).
    DOWNLOAD_TOKEN_MAX_AGE = _int_env("DOWNLOAD_TOKEN_MAX_AGE", 86400)

    # --- Admin / permanent storage ---
    # Both credentials must be set in the environment.  There are deliberately
    # no default admin credentials in code.
    ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

    # Postgres/Neon in production.  SQLite URLs work for local dev/tests.
    # If unset, the static storefront still works and /admin explains setup.
    DATABASE_URL = os.environ.get("DATABASE_URL", "")

    # Upload limits.  Dynamic book files/covers are stored as database bytes,
    # so keep these bounded rather than accepting arbitrarily large files into
    # memory.  MP3 audiobooks need more room than PDF ebooks.
    MAX_PDF_UPLOAD_BYTES = _int_env("MAX_PDF_UPLOAD_MB", 25) * 1024 * 1024
    MAX_AUDIO_UPLOAD_BYTES = _int_env("MAX_AUDIO_UPLOAD_MB", 100) * 1024 * 1024
    MAX_COVER_UPLOAD_BYTES = _int_env("MAX_COVER_UPLOAD_MB", 5) * 1024 * 1024
    MAX_CONTENT_LENGTH = _int_env("MAX_UPLOAD_MB", 110) * 1024 * 1024

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SECURE_COOKIES", "0") == "1"

    @property
    def stripe_configured(self):
        return bool(self.STRIPE_SECRET_KEY)
