#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# A private mailbox for this rbp launch. No USB handles held while idle.
module_begin overcue-live oc_live

oc_live_skip()
{
    say "OverCue Live: $1"
    echo "Disabled: $1" >> "$oc_root/session.log" 2>/dev/null || :
    module_inactive overcue-live
}

oc_live_prepare()
{
    oc_box=
    oc_root="$OUT/oc-live"
    mkdir -p "$oc_root" || { oc_live_skip "runtime unavailable"; return 0; }
    if [ -f "$oc_root/session.log" ]; then
        mv -f "$oc_root/session.log" "$oc_root/session-previous.log" || :
    fi
    echo "Preparing OverCue Live" > "$oc_root/session.log" || {
        oc_live_skip "cannot write session log"; return 0
    }
    if module_disabled_by_switch overcue-live; then
        echo "Disabled by switch" >> "$oc_root/session.log"
        return 0
    fi
    [ "$STEMS_READY" = 1 ] || { oc_live_skip "STEMS not active"; return 0; }
    mkdir -p "$oc_root/cache" || { oc_live_skip "cache unavailable"; return 0; }
    # RX3 1.20 mounts /tmp on the 512 KiB rwfs shared with /var.
    # The codec alone is over 2 MiB. Only use the separate executable tmpfs.
    awk '$2=="/dev/shm" {fs=$3; opts=$4}
         END {exit !(fs=="tmpfs" && opts !~ /(^|,)noexec(,|$)/)}' /proc/mounts ||
        { oc_live_skip "no executable /dev/shm tmpfs"; return 0; }
    oc_box=$(mktemp -d /dev/shm/oclive.XXXXXX) ||
        { oc_live_skip "cannot create RAM session"; return 0; }
    module_export RX3_OC_SESSION "$oc_box" OverCue || :
    echo "Mailbox prepared, waiting for player launch" >> "$oc_root/session.log" || :
}

oc_live_current()
{
    [ -d "/proc/$NEW" ] && [ -d "$oc_root/cache" ] &&
        [ "$(cat "$OC_REQUEST" 2>/dev/null)" = "$OC_TICKET" ]
}

# Use only the RX3 rear USB interface. Its peer can have a new address on
# every insertion. Never fall back to a routed network or a remembered IP.
oc_live_link()
{
    echo "Waiting for USB Ethernet on eth0"
    oc_wait=0
    while oc_live_current && [ "$oc_wait" -lt 45 ]; do
        oc_ip=$(ifconfig eth0 2>/dev/null | awk '
            { ip=""; mask=""
              for(i=1;i<=NF;i++) {
                  if($i=="inet") { ip=$(i+1); sub(/^addr:/,"",ip) }
                  if($i=="netmask") mask=$(i+1)
                  if($i~/^Mask:/) { mask=$i; sub(/^Mask:/,"",mask) }
              }
              if(ip~/^169\.254\.[0-9]+\.[0-9]+$/ && mask=="255.255.0.0") { found++; addr=ip }
            }
            END { if(found==1) print addr }')
        if [ -n "$oc_ip" ]; then
            oc_mac=$(cat /sys/class/net/eth0/address) && {
                echo "USB Ethernet ready"
                return 0
            }
        fi
        sleep 1
        oc_wait=$((oc_wait+1))
    done
    echo "No USB link or request superseded"
    return 1
}

oc_live_cleanup()
{
    # Only known worker outputs in the private job, even after a failure.
    for oc_sub in capture.part capture; do
        for oc_pcm in vocal.pcm drums.pcm full-mix.pcm frames.be; do
            rm -f "$oc_sub/$oc_pcm"
        done
        rmdir "$oc_sub" 2>/dev/null || :
    done
    rm -f source.m4a source.info anchor.sha reference.pcm stems.part
    cd / && rmdir "$oc_job" 2>/dev/null
}

oc_live_phone_available()
{
    if [ -n "$RX3_AUDIO_DIR" ] && [ -f "$RX3_AUDIO_DIR/active" ]; then
        echo "PC master stream active, skipping phone conversion"
        return 1
    fi
    return 0
}

oc_live_transfer()
(
    oc_live_phone_available || exit 1
    oc_live_link || exit 1
    oc_job=$(mktemp -d "$oc_root/job.XXXXXX") || exit 1
    cd "$oc_job" || exit 1
    trap oc_live_cleanup 0
    if [ "$OC_DIRECT" != 1 ]; then
        cp "$oc_input.info" source.info && cp "$oc_input.aacbin" source.m4a || exit 1
    fi
    printf '%s' "$oc_hash" > anchor.sha || exit 1
    oc_live_current || exit 1
    oc_live_phone_available || exit 1
    "$oc_box/player" "$oc_ip" auto "$oc_mac" "$1" || exit 1
    oc_live_current && [ -s stems.part ] && [ ! -e "$oc_cache" ] &&
        mv stems.part "$oc_cache" || exit 1
    echo "Cache published"
)

# The only writer is this serial supervisor. The other deck either has a
# just-published file open or owns its entire resident copy in anonymous RAM.
# Reconcile a missed rename after power loss, never traverse RX3_STEMS.
oc_live_touch()
(
    cd "$oc_root/cache" || exit 1
    [ -f recent ] || : > recent || exit 1
    {
        printf '%s\n' "$oc_hash"
        cat recent
        for oc_file in oc-*.pkg; do
            [ -f "$oc_file" ] || continue
            oc_key=${oc_file#oc-}
            printf '%s\n' "${oc_key%.pkg}"
        done
    } | awk 'length($0)==64 && /^[0-9a-f]+$/ && !seen[$0]++' > "$oc_box/order" || exit 1
    : > recent.tmp || exit 1
    oc_count=0
    while IFS= read -r oc_key; do
        case "$oc_key" in *[!0-9a-f]*) exit 1;; esac
        [ "${#oc_key}" -eq 64 ] || exit 1
        oc_file="oc-$oc_key.pkg"
        [ -f "$oc_file" ] || continue
        oc_count=$((oc_count+1))
        if [ "$oc_count" -le 16 ]; then
            printf '%s\n' "$oc_key" >> recent.tmp || exit 1
        else
            rm -f "$oc_file" || exit 1
            echo "Evicted oldest live package"
        fi
    done < "$oc_box/order"
    [ -s recent.tmp ] && mv recent.tmp recent
)

oc_live_process()
{
    OC_DIRECT=0
    OC_ORIGINAL=
    OC_CODEC="$oc_box/ffmpeg"
    export OC_ANCHOR OC_REQUEST OC_TICKET OC_DIRECT OC_ORIGINAL OC_CODEC
    echo "LOAD deck $1 generation $oc_gen"
    oc_hash=$(cat "$oc_box/identity$1") || return 1
    case "$oc_hash" in *[!0-9a-f]*) return 1;; esac
    [ "${#oc_hash}" -eq 64 ] || return 1
    if [ "$oc_label" = '@file' ]; then
        OC_DIRECT=1
        OC_ORIGINAL=$(cat "$oc_box/path$1") || return 1
        case "$OC_ORIGINAL" in
            */../*|*/./*|*//*) return 1;;
            /media/usb1/*|/media/usb2/*) ;;
            *) return 1;;
        esac
        [ -f "$OC_ORIGINAL" ] || return 1
    else
        oc_input="$oc_root/$oc_label"
        OC_ANCHOR="$USB/OC LINK/$oc_label.wav"
        [ -f "$OC_ANCHOR" ] && [ -f "$oc_input.sha" ] &&
            [ "$(wc -c < "$oc_input.sha")" -eq 64 ] &&
            [ "$(cat "$oc_input.sha")" = "$oc_hash" ] ||
            { echo "Loaded WAV differs from linked input"; return 1; }
    fi
    oc_live_current || return 1
    oc_cache="$oc_root/cache/oc-$oc_hash.pkg"
    if [ -s "$oc_cache" ]; then
        echo "Cache hit"
    else
        oc_live_transfer "$1" || return 1
    fi
    oc_live_touch && oc_live_current && rm -f "$oc_box/ready$1" &&
        ln -s "$oc_cache" "$oc_box/ready$1"
}

oc_live_poll()
{
    OC_REQUEST="$oc_box/request$1"
    [ -s "$OC_REQUEST" ] || return 0
    OC_TICKET=$(cat "$OC_REQUEST") || return 0
    oc_label=${OC_TICKET#* }
    oc_gen=${OC_TICKET%% *}
    case "$oc_label" in '@file') ;; ''|*[!a-zA-Z0-9_-]*) return 0;; esac
    case "$oc_gen" in *[!0-9a-f]*) return 0;; esac
    [ "${#oc_label}" -le 48 ] && [ "${#oc_gen}" -eq 8 ] &&
        [ "$OC_TICKET" = "$oc_gen $oc_label" ] || return 0
    case "$(cat "$oc_box/done$1" 2>/dev/null)" in
        "$OC_TICKET"|"!$OC_TICKET") return 0;;
    esac
    oc_reply=$OC_TICKET
    if [ -f "$oc_root/session.log" ] && [ "$(wc -c < "$oc_root/session.log")" -ge 65536 ]; then
        mv -f "$oc_root/session.log" "$oc_root/session-previous.log" || :
    fi
    if ! oc_live_process "$1" >> "$oc_root/session.log" 2>&1; then
        oc_reply="!$OC_TICKET"
    fi
    oc_live_current || return 0
    echo "Deck $1 generation $oc_gen finished (${oc_reply%% *})" >> "$oc_root/session.log"
    printf '%s' "$oc_reply" > "$oc_box/next$1" && mv "$oc_box/next$1" "$oc_box/done$1"
}

oc_live_launch()
{
    [ -n "$oc_box" ] || return 0
    {
        echo "Staging worker and codec for player pid $NEW"
        cp /mnt/iso/modules/overcue-live/oc-player "$oc_box/player" &&
            cp /mnt/iso/modules/overcue-live/ffmpeg "$oc_box/ffmpeg" &&
            chmod 700 "$oc_box/player" "$oc_box/ffmpeg"
    } >> "$oc_root/session.log" 2>&1 || {
        rm -f "$oc_box/player" "$oc_box/ffmpeg"
        echo "Failed to stage worker or codec" >> "$oc_root/session.log" || :
        return 1
    }
    (
        trap '' HUP
        cd / || exit 1
        umask 077
        echo "OverCue Live listening for LOAD (local USB without prepared stems)" >> "$oc_root/session.log"
        while [ -d "/proc/$NEW" ] && [ -d "$oc_root/cache" ]; do
            oc_live_poll 1
            oc_live_poll 2
            sleep 1
        done
        rm -f "$oc_box/player" "$oc_box/ffmpeg"
        if [ -d "$oc_root/cache" ]; then
            echo "Player pid $NEW stopped" >> "$oc_root/session.log"
        fi
    ) </dev/null >/dev/null 2>&1 &
    say "OverCue Live: LOAD a local USB track on either deck"
    return 0
}

register_prepare_hook oc_live_prepare
register_post_launch_hook oc_live_launch
