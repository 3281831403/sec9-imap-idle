"""Public interface for the sec9-imap-idle exercise."""

from .mailbox import (
    DEFAULT_PROFILE,
    ERROR,
    PROFILES,
    STAGES,
    assess_mailbox,
    canonical_mailbox,
    check_message,
    mailbox_limits,
    merge_mailboxes,
    message_digest,
    parse_mailbox,
    resolve_message,
)

__all__ = [
    "STAGES",
    "PROFILES",
    "DEFAULT_PROFILE",
    "ERROR",
    "mailbox_limits",
    "parse_mailbox",
    "canonical_mailbox",
    "message_digest",
    "check_message",
    "merge_mailboxes",
    "resolve_message",
    "assess_mailbox",
]