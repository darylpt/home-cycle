import logging
import re

INVITATION_PATH_PATTERN = re.compile(r"(/invitations/)([^/\s?#&\"'%]+)")
ENCODED_INVITATION_PATH_PATTERN = re.compile(
    r"(%2finvitations%2f)([^%/\s?#&\"']+)(?=%2f|[?#\s&\"']|$)",
    re.IGNORECASE,
)
REDACTED = "<redacted>"


def redact_invitation_tokens(value):
    if not isinstance(value, str):
        return value
    value = INVITATION_PATH_PATTERN.sub(rf"\1{REDACTED}", value)
    return ENCODED_INVITATION_PATH_PATTERN.sub(rf"\1{REDACTED}", value)


class RedactInvitationTokensFilter(logging.Filter):
    """Keep private invitation tokens out of application log records."""

    def filter(self, record):
        record.msg = redact_invitation_tokens(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact_invitation_tokens(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {
                key: redact_invitation_tokens(value)
                for key, value in record.args.items()
            }
        return True


class RedactingFormatter(logging.Formatter):
    """Redact invitation tokens from the fully rendered log output."""

    def format(self, record):
        return redact_invitation_tokens(super().format(record))
