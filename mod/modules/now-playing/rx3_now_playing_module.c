/* SPDX-License-Identifier: MPL-2.0 */
#include "../core/api/rx3_module_api.h"
#include "rx3_now_playing_decl.h"
static const struct rx3_services *framework;

#include "rx3_now_playing_feature.h"
static int start(const struct rx3_services *services)
{
    framework = services;
    return now_playing_feature_install();
}
const struct rx3_module rx3_now_playing_module = {
    .version = RX3_MODULE_API_VERSION, .size = sizeof(struct rx3_module),
    .name = "now-playing", .configured = now_playing_feature_configured,
    .start = start, .stop = now_playing_feature_remove,
    .track_did_load = now_playing_feature_track_did_load,
    .track_will_load = now_playing_feature_track_will_load
};
