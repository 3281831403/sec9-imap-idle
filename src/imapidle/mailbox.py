"""IMAP mailbox snapshots for an IDLE resync.

A snapshot is a JSON object carrying a uidvalidity and a list of messages.
Every message names a uid, a flag set, a modification sequence and a size.
Resync walks parse, canonical, flags, uidvalidity, policy and settle; the
first refusing stage ends the walk, and a refused snapshot reports neither
messages nor a digest.
"""

from __future__ import annotations

import hashlib
import json

ERROR = "invalid mailbox snapshot"
STAGES = ["parse", "canonical", "flags", "uidvalidity", "policy", "settle"]
UID_MAX = 4294967295
MODSEQ_MAX = 9007199254740991
SIZE_MAX = 1000000000
FLAGS = frozenset({"\\Seen", "\\Answered", "\\Flagged", "\\Deleted", "\\Draft", "\\Recent"})
MAX_MESSAGES = 512

PROFILES = {
    "live": {"max_messages": 32, "max_flags": 8, "max_size": 10485760},
    "archive": {"max_messages": 256, "max_flags": 8, "max_size": 104857600},
    "replay": {"max_messages": 8, "max_flags": 4, "max_size": 1048576},
}
DEFAULT_PROFILE = "live"


def mailbox_limits(profile=DEFAULT_PROFILE):
    """Return the caps that a snapshot resynced under this profile must obey."""
    if profile not in PROFILES:
        raise ValueError(ERROR)
    entry = PROFILES[profile]
    return {
        "profile": profile,
        "max_messages": entry["max_messages"],
        "max_flags": entry["max_flags"],
        "max_size": entry["max_size"],
        "uid_range": (1, UID_MAX),
    }


def _uint(value, low, high):
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(ERROR)
    if not low <= value <= high:
        raise ValueError(ERROR)
    return value


def _read_message(item):
    if not isinstance(item, dict):
        raise ValueError(ERROR)
    uid = _uint(item.get("uid"), 1, UID_MAX)
    modseq = _uint(item.get("modseq"), 0, MODSEQ_MAX)
    size = _uint(item.get("size"), 0, SIZE_MAX)
    flags = item.get("flags")
    if not isinstance(flags, list) or len(flags) > 8:
        raise ValueError(ERROR)
    clean = []
    for flag in flags:
        if not isinstance(flag, str):
            raise ValueError(ERROR)
        if not 1 <= len(flag) <= 32 or any(ch.isspace() for ch in flag):
            raise ValueError(ERROR)
        clean.append(flag)
    return {"uid": uid, "flags": clean, "modseq": modseq, "size": size}


def parse_mailbox(document):
    """Read the snapshot without judging its flags or uidvalidity."""
    if isinstance(document, (bytes, bytearray)):
        try:
            text = bytes(document).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(ERROR) from exc
    else:
        text = str(document)
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(ERROR) from exc
    if not isinstance(raw, dict) or "uidvalidity" not in raw or "messages" not in raw:
        raise ValueError(ERROR)
    uidvalidity = _uint(raw["uidvalidity"], 1, UID_MAX)
    items = raw["messages"]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_MESSAGES:
        raise ValueError(ERROR)
    return {"uidvalidity": uidvalidity, "messages": [_read_message(item) for item in items]}


def message_digest(message):
    """A stable fingerprint of one message entry."""
    payload = json.dumps(
        {
            "uid": int(message["uid"]),
            "flags": [str(flag) for flag in message["flags"]],
            "modseq": int(message["modseq"]),
            "size": int(message["size"]),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def canonical_mailbox(record):
    """Order messages by uid, order flag sets and fold repeats."""
    messages = []
    for item in record["messages"]:
        messages.append(
            {
                "uid": int(item["uid"]),
                "flags": sorted(set(item["flags"])),
                "modseq": int(item["modseq"]),
                "size": int(item["size"]),
            }
        )
    messages.sort(key=lambda item: item["uid"])
    folded = []
    for message in messages:
        if folded and folded[-1]["uid"] == message["uid"]:
            if message_digest(folded[-1]) != message_digest(message):
                raise ValueError(ERROR)
            continue
        folded.append(message)
    return {"uidvalidity": record["uidvalidity"], "messages": folded}


def _check_flags(flags, caps):
    if len(flags) > caps["max_flags"]:
        raise ValueError(ERROR)
    for flag in flags:
        if flag not in FLAGS:
            raise ValueError(ERROR)


def check_message(message, profile=DEFAULT_PROFILE):
    """Judge one message against the flag vocabulary and the size cap."""
    caps = mailbox_limits(profile)
    _check_flags(message["flags"], caps)
    if message["size"] > caps["max_size"]:
        raise ValueError(ERROR)
    return {
        "profile": profile,
        "uid": message["uid"],
        "flags": list(message["flags"]),
        "size": message["size"],
    }


def merge_mailboxes(current, incoming):
    """Fold a newer snapshot into an older one; a higher modseq wins per uid."""
    table = {message["uid"]: message for message in current["messages"]}
    for message in incoming["messages"]:
        old = table.get(message["uid"])
        if old is None or message["modseq"] > old["modseq"]:
            table[message["uid"]] = message
    return {
        "uidvalidity": max(current["uidvalidity"], incoming["uidvalidity"]),
        "messages": sorted(table.values(), key=lambda item: item["uid"]),
    }


def resolve_message(record, uid):
    """Look up one message by its exact uid."""
    wanted = int(uid)
    for message in record["messages"]:
        if message["uid"] == wanted:
            return message
    raise KeyError(wanted)


def assess_mailbox(document, previous_uidvalidity=0, profile=DEFAULT_PROFILE):
    """Run the six stage resync and report the first refusing stage."""
    caps = mailbox_limits(profile)
    result = {
        "state": "rejected",
        "stage": "parse",
        "reason": "",
        "stages": [],
        "messages": None,
        "digest": None,
    }
    attempted = ["parse"]
    try:
        record = parse_mailbox(document)
    except ValueError:
        result.update(reason="malformed_mailbox", stages=list(attempted))
        return result
    result["stage"] = "canonical"
    attempted.append("canonical")
    try:
        record = canonical_mailbox(record)
    except ValueError:
        result.update(reason="noncanonical_mailbox", stages=list(attempted))
        return result
    result["stage"] = "flags"
    attempted.append("flags")
    try:
        for item in record["messages"]:
            _check_flags(item["flags"], caps)
    except ValueError:
        result.update(reason="unknown_flag", stages=list(attempted))
        return result
    result["stage"] = "uidvalidity"
    attempted.append("uidvalidity")
    if record["uidvalidity"] < int(previous_uidvalidity):
        result.update(reason="uidvalidity_regressed", stages=list(attempted))
        return result
    result["stage"] = "policy"
    attempted.append("policy")
    if len(record["messages"]) > caps["max_messages"]:
        result.update(reason="too_many_messages", stages=list(attempted))
        return result
    for item in record["messages"]:
        if item["size"] > caps["max_size"]:
            result.update(reason="message_too_large", stages=list(attempted))
            return result
    result["stage"] = "settle"
    attempted.append("settle")
    digest = hashlib.sha256(
        "\n".join(message_digest(item) for item in record["messages"]).encode("utf-8")
    ).hexdigest()
    result.update(
        state="synced",
        reason="",
        stages=list(attempted),
        messages=record["messages"],
        digest=digest,
        profile=profile,
    )
    return result