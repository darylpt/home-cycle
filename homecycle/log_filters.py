import logging
import re

INVITATION_PATH_PATTERN = re.compile(r"(/invitations/)([^/\s?#]+)")
REDACTED = "<redacted>"


def redact_invitation_tokens(value):
    if not isinstance(value, str):
        return value
    return INVITATION_PATH_PATTERN.sub(rf"\1{REDACTED}", value)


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
