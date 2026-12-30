import ipaddress
import os
from pathlib import Path
from urllib.parse import urlparse

from homecycle.settings import *  # noqa: F401,F403
from homecycle.settings import BASE_DIR

DEV_SECRET_KEY = "homecycle-development-key-change-before-deploy"
LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}

DEBUG = False

SECRET_KEY = os.environ.get("SECRET_KEY", "")
if (
    len(SECRET_KEY) < 50
    or SECRET_KEY == DEV_SECRET_KEY
    or "CHANGE_ME" in SECRET_KEY
    or SECRET_KEY.startswith("django-insecure-")
    or len(set(SECRET_KEY)) < 5
):
    raise RuntimeError(
        "SECRET_KEY must be set explicitly to a strong value of at least 50 characters with sufficient character variety."
    )

def _valid_hostname(hostname):
    if not hostname or hostname.startswith(".") or hostname.endswith("."):
        return False
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127
        for character in hostname
    ):
        return False
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        return True
    labels = hostname.split(".")
    if any(not label or len(label) > 63 for label in labels):
        return False
    for label in labels:
        if label.startswith("-") or label.endswith("-"):
            return False
        if not all(character.isalnum() or character == "-" for character in label):
            return False
    return True


def _valid_allowed_host(host):
    if (
        not host
        or "*" in host
        or "/" in host
        or "://" in host
        or host.startswith(".")
        or host.endswith(".")
        or any(
            character.isspace() or ord(character) < 32 or ord(character) == 127
            for character in host
        )
    ):
        return False
    candidate = host
    if candidate.startswith("[") or candidate.endswith("]"):
        if not (candidate.startswith("[") and candidate.endswith("]")):
            return False
        candidate = candidate[1:-1]
    return _valid_hostname(candidate)


ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("ALLOWED_HOSTS", "").split(",")
    if host.strip()
]
if not ALLOWED_HOSTS:
    raise RuntimeError("ALLOWED_HOSTS must be set explicitly in production.")
if any(not _valid_allowed_host(host) for host in ALLOWED_HOSTS):
    raise RuntimeError(
        "ALLOWED_HOSTS must contain explicit hostnames without wildcards, ports, whitespace, or leading/trailing dots."
    )

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
if not CSRF_TRUSTED_ORIGINS:
    raise RuntimeError(
        "CSRF_TRUSTED_ORIGINS must be set explicitly to HTTPS origins in production."
    )
for origin in CSRF_TRUSTED_ORIGINS:
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127
        for character in origin
    ):
        raise RuntimeError(
            "CSRF_TRUSTED_ORIGINS entries must not contain whitespace or control characters."
        )
    parsed = urlparse(origin)
    try:
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError(
            "CSRF_TRUSTED_ORIGINS entries must be plain https:// origins with a valid host and port."
        ) from exc
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or not hostname
        or not _valid_hostname(hostname)
        or parsed.path
        or parsed.params
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
        or "*" in parsed.netloc
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise RuntimeError(
            "CSRF_TRUSTED_ORIGINS entries must be plain https:// origins without paths or wildcards."
        )

raw_database_path = os.environ.get("DATABASE_PATH", "").strip()
if not raw_database_path:
    raise RuntimeError("DATABASE_PATH must be set explicitly in production.")
database_path = Path(raw_database_path)
if not database_path.is_absolute():
    raise RuntimeError("DATABASE_PATH must be an absolute path.")
try:
    database_path.resolve().relative_to(BASE_DIR.resolve())
except ValueError:
    pass
else:
    raise RuntimeError("DATABASE_PATH must point outside the application directory.")
DATABASES = {
    **DATABASES,  # noqa: F405
    "default": {
        **DATABASES["default"],  # noqa: F405
        "NAME": str(database_path),
    },
}

STATIC_ROOT = Path(
    os.environ.get("STATIC_ROOT", "/opt/homecycle/staticfiles").strip()
    or "/opt/homecycle/staticfiles"
)
if not STATIC_ROOT.is_absolute():
    raise RuntimeError("STATIC_ROOT must be an absolute path.")

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").strip().upper() or "INFO"
if LOG_LEVEL not in LOG_LEVELS:
    raise RuntimeError(
        "LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR or CRITICAL."
    )

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "redact_invitation_tokens": {
            "()": "homecycle.log_filters.RedactInvitationTokensFilter",
        },
    },
    "formatters": {
        "standard": {
            "()": "homecycle.log_filters.RedactingFormatter",
            "fmt": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["redact_invitation_tokens"],
            "formatter": "standard",
            "stream": "ext://sys.stderr",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": LOG_LEVEL,
            "propagate": False,
        },
    },
}
