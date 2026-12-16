<!-- SPDX-License-Identifier: MPL-2.0 -->
# Now playing

Sends what each deck is playing to the computer plugged into the rear USB-B port: the title, the track id, the BPM, the tempo and whether the channel is on air. It can also read Rekordbox phrase analysis stored on the USB drive. Use it for a stream overlay, a VJ screen or a set list, while the RX3 plays standalone, with no rekordbox running and no PRO DJ LINK.

Off by default. Tick it on the Modules screen, build, and on the computer run:

    python3 scripts/now_playing.py

Each line it prints is the state of both decks. Allow inbound UDP 50123 through the computer's firewall.

If the audio position observer cannot start, deck state and available phrase analysis continue; track position remains unavailable. The runtime log reports that the observer is unavailable.

## What it sends

One JSON datagram to UDP port 50123, addressed directly to the current PC link-local address (`169.254.186.95`). It goes out when something changes on a deck, and every two seconds anyway, so a listener started mid-set catches up at once. Each datagram carries both decks whole:

    {"type":"now-playing","version":1,"sequence":42,"reason":"change",
     "decks":[{"deck":1,"loaded":true,"onAir":true,"trackId":1234,
               "bpmX100":12800,"tempoRaw":0,"playModeRaw":3,"title":"..."},
              {"deck":2,"loaded":false, ...}]}

`reason` is `start`, `change` or `heartbeat`. `scripts/now_playing.py` adds `bpm` in beats per minute.

When a loaded track has Rekordbox phrase analysis on the USB drive, the module also sends separate `track-analysis` datagrams. A track change first clears the previous map with `"available":false`; after the background reader finds a matching PSSI analysis, it sends the map in parts of at most 16 phrases:

    {"type":"track-analysis","version":1,"sequence":43,"deck":1,
     "available":true,"trackId":1234,"mood":1,"endBeat":257,"bank":0,
     "phraseCount":8,"part":0,"parts":1,
     "phrases":[[1,1,1,1,0,0,0,0], ...]}

Each phrase is `[index,startBeat,kind,variant,beat2,beat3,beat4,fillBeat]`. `part` is zero-based. Phrase kind and variant are the analysis values; consumers can map them to Rekordbox labels such as INTRO or CHORUS. Missing or unsupported PSSI analysis leaves the map unavailable and does not affect the original deck-state datagrams. The listener prints all three packet types as JSON.

The listener also prints `analysis-status` JSON. It reports `waiting-for-track-load` until the module observes a new load, then `queued` and either `ready` or the failed step (`export-pdb-not-found`, `track-not-found-in-export-pdb`, `ext-file-not-found`, or `ext-invalid-or-no-pssi`, among others). Status repeats with the cached-map heartbeat, so a listener started later can still show the last result. To test, start the listener first, then load or reload the track on the RX3.

The sender replays nonempty cached maps about every 10 seconds, after publishing fresh deck state, so a listener joining late or missing a part can recover without another USB read. This does not read tracks that were already loaded before the module first observed their load event; reload the track after the module starts. Legacy v1 still does not identify a firmware session or a specific load of the same track ID.

## What is not established yet

- Phrase lookup and decoding are covered by source-level tests, but the new analysis path has not yet been verified on an RX3 or with a captured USB datagram. The listener's status now distinguishes whether the load callback ran and which lookup/read step failed.
- The event hooks and accessors are checked against the 1.19 player binary, not yet observed on a deck.
- `tempoRaw` and `playModeRaw` are sent as the player stores them. Which values mean playing, paused or cued, and the unit of the tempo, wait for a capture on a deck.
- The artist, the album and the key are not sent: where the standalone player keeps them has not been found.
- `trackId` is the id the player loaded the track with, not yet shown to be stable across exports.
- The datagrams are not authenticated. Anything on the USB link can read them, and anything on it could send look-alikes to a listener.

## If it gets in the way

Create `/tmp/rx3-now-playing.off` on the player and the module stays out from the next insertion until the next power cycle.

## Credits

The event hooks, the accessors and the protocol design come from evanpurkhiser's USB telemetry prototype (#32). The UDP transport over the USB link comes from jacksight's Now Playing export (#20).
