#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Manual, single-player, isolated bench session only. No player restart.
set -eu
[ "$#" = 4 ] || { echo "usage: sh bench.sh RX3_IP PHONE_IP RX3_MAC FREE_PLAYER_NUMBER"; exit 1; }
here=$(pwd -P)
mount=${here%/OCLINK}
case "$mount" in /media/usb[0-9]*/*) ;; *) echo "Use a spare test USB drive"; exit 1 ;; esac
[ "$here" = "$mount/OCLINK" ] && awk -v target="$mount" '$2==target {found++} END {exit found!=1}' /proc/mounts ||
    { echo "Run inside OCLINK on the test drive"; exit 1; }
[ -f source.m4a ] && [ -f source.info ] && [ -f oc-player ] &&
    [ ! -e session.log ] && [ ! -e capture.part ] && [ ! -e capture ] ||
    { echo "Use a fresh kit"; exit 1; }
umask 077
stage=$(mktemp -d /tmp/oclink.XXXXXX)
cp ./oc-player "$stage/player"
chmod 700 "$stage/player"
(
    trap '' HUP
    set -C
    exec >session.log 2>&1
    # Keep the log on the test drive after swapping the rear cable.
    rc=0
    "$stage/player" "$@" || rc=$?
    echo "Session exit $rc"
    exit "$rc"
) </dev/null &
pid=$!
sleep 1
cat session.log
grep -q 'waiting for OverCue' session.log || exit 1
echo "Bench PID $pid. Keep front drive mounted. Connect the phone within 90 seconds."
