/* SPDX-License-Identifier: MPL-2.0 */
#ifndef OC_LIVE_H
#define OC_LIVE_H
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* A LOAD supersedes the ticket, even if it reuses the same reader or file.
 * The request lives outside the job directory (the player changes cwd). */
static int oc_live_current(void)
{
    const char *path = getenv("OC_REQUEST"), *ticket = getenv("OC_TICKET");
    if (!path && !ticket) return 1; /* Offline capture replay. */
    char buf[256];
    if (path && ticket && *ticket && strlen(ticket) < sizeof(buf) && !strpbrk(ticket, "\r\n")) {
        FILE *f = fopen(path, "rb");
        if (f) {
            size_t n = fread(buf, 1, sizeof(buf), f);
            int match = !ferror(f) && n == strlen(ticket) && !memcmp(buf, ticket, n);
            if (!fclose(f) && match) return 1;
        }
    }
    fputs("Live LOAD cancelled or superseded\n", stderr);
    return 0;
}
#endif
