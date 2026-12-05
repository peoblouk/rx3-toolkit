<!-- SPDX-License-Identifier: MPL-2.0 -->
# SEARCH One-bar Beat Jump

This optional module changes the physical SEARCH buttons:

- SEARCH left jumps back four beats.
- SEARCH right jumps forward four beats.
- Only the initial press is handled. Hold and release events are suppressed,
  so they do not start the stock track-scrubbing action.

Enable **SEARCH One-bar Beat Jump** in Modules. The player process
must restart for the setting to take effect; turning the module off also
requests a restart when the running player still has the feature enabled.
Beat Jump pads, Quantize and other controls are unchanged.

The native hooks are guarded by their expected function prologues and are
installed as a pair. A rejected guard disables this feature without rejecting
the other modules. The hook addresses, prologues, channel encoding and Beat
Jump enum values were checked against the firmware 1.20 `rbp` binary with
SHA-1 `3513d34b7ff7ae7b29e3041c6f44116ff2741f90`, matching the running
player's diagnostic log. The handlers are `onKey_SearchRev/Fwd`, distinct
from the `onEv_TrackSearch` event. `EnPlayerChannel` is zero-based: deck 1 is
0 and deck 2 is 1; Beat Jump types 7 and 8 are -4 and +4 beats. The earlier
hardware log confirmed hook installation but not a physical jump; retest the
button behavior after this channel-index correction.
