"""Public smoke tests for IMAP IDLE mailbox resync."""

from __future__ import annotations

import json

import pytest

from imapidle import (
    assess_mailbox,
    canonical_mailbox,
    check_message,
    mailbox_limits,
    merge_mailboxes,
    message_digest,
    parse_mailbox,
    resolve_message,
)

UID_MAX = 4294967295


def msg(uid, flags=(), modseq=1, size=1000):
    return {"uid": uid, "flags": list(flags), "modseq": modseq, "size": size}


def mailbox(messages, uidvalidity=7):
    return json.dumps({"uidvalidity": uidvalidity, "messages": messages})


def test_limits_follow_the_profile() -> None:
    live = mailbox_limits()
    assert live["profile"] == "live"
    assert (live["max_messages"], live["max_flags"]) == (32, 8)
    assert mailbox_limits("archive")["max_messages"] == 256
    assert mailbox_limits("replay")["max_flags"] == 4
    assert mailbox_limits("replay")["uid_range"] == (1, UID_MAX)
    for bad in ("Live", "", "sync"):
        with pytest.raises(ValueError):
            mailbox_limits(bad)


def test_snapshot_is_ordered_and_the_digest_is_stable() -> None:
    body = mailbox(
        [
            msg(102, ["\\Seen"], 3, 2000),
            msg(101, ["\\Seen", "\\Answered"], 5, 1000),
        ]
    )
    loaded = assess_mailbox(body)
    assert loaded["state"] == "synced"
    assert loaded["stage"] == "settle"
    assert loaded["stages"] == ["parse", "canonical", "flags", "uidvalidity", "policy", "settle"]
    assert [item["uid"] for item in loaded["messages"]] == [101, 102]
    assert loaded["messages"][0]["flags"] == ["\\Answered", "\\Seen"]
    assert len(loaded["digest"]) == 64
    reordered = mailbox(
        [
            msg(101, ["\\Answered", "\\Seen"], 5, 1000),
            msg(102, ["\\Seen"], 3, 2000),
        ]
    )
    assert assess_mailbox(reordered)["digest"] == loaded["digest"]
    assert message_digest(msg(101, ["\\Seen"], 5, 1000)) != message_digest(msg(101, ["\\Seen"], 6, 1000))
    assert canonical_mailbox(parse_mailbox(mailbox([msg(101, ["\\Seen", "\\Answered"])])))["messages"][0][
        "flags"
    ] == ["\\Answered", "\\Seen"]
    assert assess_mailbox(mailbox([msg(UID_MAX, ["\\Seen"])]))["state"] == "synced"
    with pytest.raises(ValueError):
        parse_mailbox(mailbox([msg(UID_MAX + 1, ["\\Seen"])]))


def test_duplicate_uids_fold_and_conflicts_are_refused() -> None:
    same = mailbox([msg(101, ["\\Seen"], 4, 1000), msg(101, ["\\Seen"], 4, 1000)])
    folded = assess_mailbox(same)
    assert folded["state"] == "synced"
    assert len(folded["messages"]) == 1
    conflict = mailbox([msg(101, ["\\Seen"], 4, 1000), msg(101, ["\\Seen"], 5, 1000)])
    refused = assess_mailbox(conflict)
    assert refused["state"] == "rejected"
    assert refused["stage"] == "canonical"
    assert refused["reason"] == "noncanonical_mailbox"
    assert refused["stages"] == ["parse", "canonical"]
    assert refused["messages"] is None
    assert refused["digest"] is None
    with pytest.raises(ValueError):
        canonical_mailbox(parse_mailbox(conflict))


def test_flags_uidvalidity_and_count_follow_the_profile() -> None:
    nine = mailbox([msg(101 + index, ["\\Seen"], index, 100) for index in range(9)])
    assert assess_mailbox(nine)["state"] == "synced"
    refused = assess_mailbox(nine, profile="replay")
    assert refused["stage"] == "policy"
    assert refused["reason"] == "too_many_messages"
    assert refused["stages"] == ["parse", "canonical", "flags", "uidvalidity", "policy"]
    unknown = assess_mailbox(mailbox([msg(101, ["\\Unknown"])]))
    assert unknown["stage"] == "flags"
    assert unknown["reason"] == "unknown_flag"
    stale = assess_mailbox(mailbox([msg(101, ["\\Seen"])]), previous_uidvalidity=9)
    assert stale["stage"] == "uidvalidity"
    assert stale["reason"] == "uidvalidity_regressed"
    assert check_message(msg(101, ["\\Seen"], 1, 100))["uid"] == 101


def test_lookup_is_exact_and_merge_keeps_the_higher_modseq() -> None:
    left = parse_mailbox(mailbox([msg(105, ["\\Draft"], 9, 1050), msg(102, ["\\Seen"], 5, 200)]))
    right = parse_mailbox(mailbox([msg(102, ["\\Seen"], 3, 300), msg(101, ["\\Recent"], 1, 100)]))
    merged = merge_mailboxes(left, right)
    assert [item["uid"] for item in merged["messages"]] == [101, 102, 105]
    assert resolve_message(merged, 102)["modseq"] == 5
    assert resolve_message(merged, 102)["size"] == 200
    assert resolve_message(merged, 101)["modseq"] == 1
    for shorter in (10, 1, 1050):
        with pytest.raises(KeyError):
            resolve_message(merged, shorter)
    assert merge_mailboxes(merged, right)["messages"] == merged["messages"]