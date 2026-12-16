#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Print deck state and phrase-analysis diagnostics from an RX3.

Plug the computer into the deck's rear USB-B port and run this. Every datagram
the deck sends carries both decks whole, so the output is one JSON line per
state, ready to pipe into an overlay, a VJ tool or a set-list logger:

    python3 scripts/now_playing.py
    python3 scripts/now_playing.py --changes-only | your-overlay

The firewall has to let inbound UDP 50123 through. No dependency beyond the
standard library.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys

PORT = 50123
VERSION = 1


def decode(datagram: bytes) -> dict | None:
    """A validated deck-state, phrase-analysis, or analysis-status datagram."""
    try:
        message = json.loads(datagram.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(message, dict):
        return None
    if message.get("version") != VERSION:
        return None
    kind = message.get("type")
    legacy = (kind in ("now-playing", "track-analysis") and
              "sessionId" not in message and "loadId" not in message)
    if not legacy and kind in ("now-playing", "track-analysis", "analysis-status", "track-position"):
        for field in ("sessionId",):
            value = message.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 0xffffffff:
                return None

    if kind == "now-playing":
        decks = message.get("decks")
        if not isinstance(decks, list) or len(decks) != 2:
            return None
        for deck in decks:
            if not isinstance(deck, dict):
                return None
            if legacy and "loadId" in deck:
                return None
            load_id = 0 if legacy else deck.get("loadId")
            if not isinstance(load_id, int) or isinstance(load_id, bool) or not 0 <= load_id <= 0xffffffff:
                return None
            raw = deck.get("bpmX100") or 0
            if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
                return None
            # Hundredths are what the player stores. None rather than 0.00
            # when nothing is loaded, so consumers cannot mistake it for tempo.
            deck["bpm"] = raw / 100 if deck.get("loaded") and raw else None
        return message

    if kind == "analysis-status":
        deck = message.get("deck")
        sequence = message.get("sequence")
        track_id = message.get("trackId")
        load_id = message.get("loadId")
        status = message.get("status")
        if (not isinstance(deck, int) or isinstance(deck, bool) or deck not in (1, 2) or
                not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0 or
                not isinstance(track_id, int) or isinstance(track_id, bool) or
                not 0 <= track_id <= 0xffffffff or
                not isinstance(load_id, int) or isinstance(load_id, bool) or
                not 0 <= load_id <= 0xffffffff or not isinstance(status, str) or
                status not in {
                    "waiting-for-track-load", "track-loading", "queued",
                    "track-info-unavailable", "loader-unavailable", "track-path-invalid",
                    "job-allocation-failed", "queue-full", "export-pdb-not-found",
                    "track-not-found-in-export-pdb", "analysis-path-unsupported",
                    "ext-file-not-found", "ext-invalid-or-no-pssi", "ready",
                }):
            return None
        return message

    if kind == "track-position":
        deck = message.get("deck")
        sequence = message.get("sequence")
        track_id = message.get("trackId")
        load_id = message.get("loadId")
        valid = message.get("valid")
        if (not isinstance(deck, int) or isinstance(deck, bool) or deck not in (1, 2) or
                not isinstance(sequence, int) or isinstance(sequence, bool) or
                not 0 <= sequence <= 0xffffffff or
                not isinstance(track_id, int) or isinstance(track_id, bool) or
                not 0 <= track_id <= 0xffffffff or
                not isinstance(load_id, int) or isinstance(load_id, bool) or
                not 1 <= load_id <= 0xffffffff or not isinstance(valid, bool)):
            return None
        if valid:
            beat = message.get("beat")
            frame = message.get("positionFrame")
            if (not isinstance(beat, int) or isinstance(beat, bool) or not 1 <= beat <= 0xffff or
                    not isinstance(frame, int) or isinstance(frame, bool) or not 0 <= frame <= 0x7fffffff or
                    message.get("state") not in {"playing", "paused"}):
                return None
        else:
            if message.get("reason") not in {
                "waiting-for-audio-position", "beat-grid-unavailable", "outside-beat-grid"
            } or message.get("state") not in (None, "playing", "paused"):
                return None
        return message

    if kind != "track-analysis":
        return None
    deck = message.get("deck")
    if not isinstance(deck, int) or isinstance(deck, bool) or deck not in (1, 2):
        return None
    sequence = message.get("sequence")
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
        return None
    if not legacy:
        load_id = message.get("loadId")
        if not isinstance(load_id, int) or isinstance(load_id, bool) or not 1 <= load_id <= 0xffffffff:
            return None
    if message.get("available") is False:
        return message
    if message.get("available") is not True:
        return None
    integer_fields = ("sequence", "trackId", "mood", "endBeat",
                      "bank", "phraseCount", "part", "parts")
    if any(not isinstance(message.get(field), int) or
           isinstance(message.get(field), bool) for field in integer_fields):
        return None
    if (not 0 < message["trackId"] <= 0xffffffff or
            message["mood"] not in (1, 2, 3) or not 0 < message["endBeat"] <= 0xffff or
            not 0 < message["phraseCount"] <= 128 or
            not 0 <= message["part"] < message["parts"] <= 8):
        return None
    phrases = message.get("phrases")
    if not isinstance(phrases, list) or len(phrases) > 16:
        return None
    expected = min(16, message["phraseCount"] - message["part"] * 16)
    if len(phrases) != expected:
        return None
    for offset, phrase in enumerate(phrases):
        if (not isinstance(phrase, list) or len(phrase) != 8 or
                any(not isinstance(value, int) or isinstance(value, bool) or
                    not 0 <= value <= 0xffff for value in phrase)):
            return None
        expected_index = message["part"] * 16 + offset + 1
        if (phrase[0] != expected_index or not 0 < phrase[1] < message["endBeat"] or
                not 1 <= phrase[2] <= 10 or phrase[3] > 3):
            return None
    return message


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--changes-only", action="store_true",
                        help="drop heartbeats that repeat the previous state")
    arguments = parser.parse_args(argv)

    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("", arguments.port))
    previous = None
    while True:
        datagram, sender = listener.recvfrom(4096)
        message = decode(datagram)
        if message is None:
            continue
        if arguments.changes_only and message["type"] == "now-playing":
            if message["decks"] == previous:
                continue
            previous = message["decks"]
        message["from"] = sender[0]
        print(json.dumps(message, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        sys.exit(0)
