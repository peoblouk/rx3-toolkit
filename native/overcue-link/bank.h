/* SPDX-License-Identifier: MPL-2.0 */
#ifndef RX3_OVERCUE_LINK_BANK_H
#define RX3_OVERCUE_LINK_BANK_H

#include <stdint.h>

#ifdef OC_LIVE
#ifndef OC_TWO_TRACK
#error "OC_LIVE requires OC_TWO_TRACK"
#endif
#include "live.h"
#define OC_TRANSFER_MS 1200000
#else
#define OC_TRANSFER_MS 240000
#endif

#ifdef OC_TWO_TRACK
#ifdef OC_LIVE
#define OC_MAX_SECONDS 720u
#else
#define OC_MAX_SECONDS 150u
#endif
int oc_render_pair(uint32_t frames);
#else
#define OC_MAX_SECONDS 60u
#endif

/* Worker only. The caller owns a private staging directory as the process cwd
 * and may publish it only on success. Each file is 96 kHz stereo s16le.
 * Returns 0 on success, -1 for I/O or timeout, -2 for invalid provider data. */
int oc_fetch_bank(const char *local_ip, const char *phone_ip, unsigned mapper_port,
                  const char *token_hex, uint32_t frames);

#endif
