"""Production Gunicorn configuration with redacted error logging."""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

bind = "127.0.0.1:8000"
workers = 1
graceful_timeout = 30
accesslog = None
errorlog = "-"
loglevel = "info"

logconfig_dict = {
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
        "level": "INFO",
        "handlers": ["console"],
    },
    "loggers": {
        "gunicorn.error": {
            "level": "INFO",
            "handlers": ["console"],
            "propagate": False,
        },
        "gunicorn.access": {
            "level": "CRITICAL",
            "handlers": [],
            "propagate": False,
        },
    },
}
