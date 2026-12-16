#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Routes physical SEARCH presses to the native one-bar Beat Jump functions.

module_begin search-beatjump search_beatjump

SEARCH_BEATJUMP_READY=0

search_beatjump_prepare()
{
    [ -r "$CORE_OBJECT" ] || {
        say "SEARCH Beat Jump disabled: the performance core is not selected"
        return 1
    }

    running=$(rbp_environment_value RX3_SEARCH_BEATJUMP)
    if module_disabled_by_switch search-beatjump; then
        module_export RX3_SEARCH_BEATJUMP 0 "SEARCH Beat Jump"
        if [ "$running" = "1" ]; then
            say "SEARCH Beat Jump disable needs an rbp restart"
            request_rbp_restart
        fi
        return 0
    fi

    module_export RX3_SEARCH_BEATJUMP 1 "SEARCH Beat Jump"
    SEARCH_BEATJUMP_READY=1
    if [ "$running" != "1" ]; then
        say "SEARCH Beat Jump needs an rbp restart"
        request_rbp_restart
    fi
    return 0
}

search_beatjump_after_launch()
{
    [ "$SEARCH_BEATJUMP_READY" = "1" ] || return 0
    say "SEARCH buttons: left -4 beats, right +4 beats; hold and release are suppressed"
}

register_prepare_hook search_beatjump_prepare
register_after_launch_hook search_beatjump_after_launch
