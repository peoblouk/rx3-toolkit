#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Explicit bench builds only. The image pins each supplied AAC by its digest.
module_begin overcue-test oc_test

oc_test_prepare()
{
    OC_TEST_READY=0
    module_disabled_by_switch overcue-test && return 0
    [ -f "$OUT/overcue.once" ] || return 0
    OC_TEST_READY=1
}

# BusyBox ifconfig and net-tools use different labels for the same fields.
oc_test_link()
{
    awk -v report="${1:-0}" '
        /^[^[:space:]]/ {
            dev=$1; sub(/:$/, "",dev)
            if (report && dev ~ /^[a-zA-Z0-9_-]+$/) print "Interface", dev
        }
        {
            ip=""; mask=""
            for (i=1; i<=NF; i++) {
                if ($i=="inet") { ip=$(i+1); sub(/^addr:/,"",ip) }
                if ($i=="netmask") mask=$(i+1)
                if ($i ~ /^Mask:/) { mask=$i; sub(/^Mask:/,"",mask) }
            }
            if (report && ip ~ /^[0-9.]+$/ && mask ~ /^[0-9.]*$/)
                print "IPv4", ip, "mask", mask
            if (ip ~ /^169\.254\.[0-9]+\.[0-9]+$/ && mask=="255.255.0.0" &&
                dev ~ /^[a-zA-Z0-9_-]+$/) { count++; link=dev " " ip }
        }
        END {
            if (report) print "eligible=" (count+0)
            else if (count==1) print link
            else exit 1
        }
    '
}

# The phone and the RX3 acquire their USB addresses independently. Wait in
# the one-shot background job and only log changes in the active interfaces.
oc_test_wait_link()
{
    oc_elapsed=0
    oc_previous=
    oc_pair=
    while :; do
        if oc_net=$(ifconfig 2>/dev/null); then
            if oc_pair=$(printf '%s\n' "$oc_net" | oc_test_link); then
                echo "USB link after ${oc_elapsed}s: $oc_pair"
                return 0
            fi
            oc_summary=$(printf '%s\n' "$oc_net" | oc_test_link 1)
        else
            oc_summary="ifconfig failed"
        fi
        if [ "$oc_previous" != "$oc_summary" ]; then
            echo "USB wait ${oc_elapsed}s: $oc_summary"
            oc_previous=$oc_summary
        fi
        [ "$oc_elapsed" -lt 150 ] || break
        sleep 5
        oc_elapsed=$((oc_elapsed+5))
    done
    echo "No unique link-local /16 interface after ${oc_elapsed}s"
    echo "Interfaces including inactive ones (diagnostic only)"
    ifconfig -a 2>/dev/null | oc_test_link 1
    return 2
}

oc_test_address()
{
    oc_test_wait_link || return 2
    oc_if=${oc_pair% *}
    oc_ip=${oc_pair#* }
    oc_mac=$(cat "/sys/class/net/$oc_if/address") || return 2
    echo "RX3 $oc_if $oc_ip, phone $oc_phone"
    [ "$oc_ip" != "$oc_phone" ] || { echo "Address collision"; return 2; }
}

oc_test_song()
(
    cd "$oc_dir/$1" || exit 1
    oc_name="OC LIVE $1"
    oc_wav="$USB/OC LIVE/$oc_name.wav"
    oc_pkg="$USB/RX3_STEMS/$oc_name.rx3stem"
    [ ! -e "$oc_wav" ] && [ ! -e "$oc_pkg" ] || exit 1
    echo "Starting $oc_name"
    cp "$OUT/oc-input/$1.aacbin" source.m4a || exit 1
    "$oc_tmp/player" "$oc_ip" "$oc_phone" "$oc_mac" "$2" || {
        echo "$oc_name worker exit $?"
        exit 1
    }
    # Both files are closed and synced before publishing. The WAV is the
    # last rename, so a failed second transfer cannot expose a partial pair.
    [ -f mix.part ] && [ -f stems.part ] && [ -d "$USB/OC LIVE" ] &&
        [ -d "$USB/RX3_STEMS" ] && [ ! -e "$oc_pkg" ] && [ ! -e "$oc_wav" ] &&
        mv stems.part "$oc_pkg" && mv mix.part "$oc_wav" || exit 1
    sync
    echo "Published $oc_name"
)

oc_test_run()
{
    echo "OverCue USB bench"
    oc_test_address || return 2
    awk 'NR==1 || /^(MemFree|Cached|Shmem):/' /proc/meminfo
    awk 'FNR>1 && $2 ~ /:C352$/ {print "Control UDP port in use", $2}' /proc/net/udp
    awk 'FNR>1 && $2 ~ /:C353$/ {print "TCP port in use", $2}' /proc/net/tcp
    # The worker requires exclusive binds, enough RAM/disk and a verified source.
    if [ "$oc_music" = B ]; then
        oc_test_song B 2 || return 1
    elif [ "$oc_music" = 1 ]; then
        oc_test_song A 1 || return 1
        sleep 8
        # A previous TCP transfer can still be closing. Never take over a
        # listening socket, only wait out TIME_WAIT on the source port.
        oc_wait=0
        while [ "$oc_wait" -lt 12 ] && awk '$2 ~ /:C353$/ && $4=="06" {found=1}
            END {exit !found}' /proc/net/tcp 2>/dev/null; do
            oc_wait=$((oc_wait+1))
            sleep 5
        done
        # A fresh worker discovers the phone again. Refresh our address too.
        oc_test_address || return 2
        oc_test_song B 2 || return 1
    else
        "$oc_tmp/player" "$oc_ip" "$oc_phone" "$oc_mac" 1
    fi
}

oc_test_launch()
{
    [ "$OC_TEST_READY" = 1 ] || return 0
    oc_src=/mnt/iso/modules/overcue-test
    oc_dir="$OUT/overcue-test"
    # mkdir is the one-shot latch. Preserve even incomplete sessions for inspection.
    mkdir "$oc_dir" 2>/dev/null || return 0
    (
        umask 077
        cd "$oc_dir" || exit 1
        mv "$OUT/overcue.once" started || exit 1
        oc_phone=$(cat "$oc_src/phone.txt") || exit 1
        oc_tmp=$(mktemp -d /tmp/ocbench.XXXXXX) || exit 1
        trap 'rm -f "$oc_tmp/player"; rmdir "$oc_tmp"' 0
        cp "$oc_src/oc-player" "$oc_tmp/player" && chmod 700 "$oc_tmp/player" || exit 1
        oc_music=0
        # A one-byte B marker explicitly retries only the second player.
        # Never interpret marker contents as shell code or a file name.
        if [ -s started ]; then
            [ "$(wc -c < started)" -eq 1 ] && [ "$(cat started)" = B ] &&
                [ -f "$oc_src/B.info" ] || { echo "Invalid bench selection"; exit 1; }
            oc_music=B
            mkdir B && cp "$oc_src/B.info" B/source.info || exit 1
        elif [ -f "$oc_src/A.info" ]; then
            oc_music=1
            mkdir A B && cp "$oc_src/A.info" A/source.info &&
                cp "$oc_src/B.info" B/source.info || exit 1
        else
            cp "$oc_src/source.m4a" "$oc_src/source.info" . || exit 1
        fi
        # The ISO may be unmounted as soon as the hook returns.
        trap - 0
        (
            trap '' HUP
            trap 'rm -f "$oc_tmp/player"; rmdir "$oc_tmp"' 0
            oc_test_run
            echo "Session exit $?"
            sync
        ) </dev/null &
    ) > "$oc_dir/session.log" 2>&1 || say "OverCue USB test setup failed"
    return 0
}

register_prepare_hook oc_test_prepare
register_post_launch_hook oc_test_launch
