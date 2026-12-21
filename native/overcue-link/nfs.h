/* SPDX-License-Identifier: MPL-2.0 */
#ifndef RX3_OVERCUE_LINK_NFS_H
#define RX3_OVERCUE_LINK_NFS_H

#include <stdint.h>

/* One blocking session per worker. No calls from audio callbacks. The caller
 * initializes Winsock on Windows. The provider must already be verified via
 * OverCue's queue announcement on an isolated local link. */
typedef struct oc_nfs oc_nfs;
typedef struct { uint8_t data[32]; } oc_handle;

oc_nfs *oc_mount(const char *local_ip, const char *provider_ip, unsigned mapper_port);
void oc_unmount(oc_nfs *nfs);
/* All int operations return 0 on success and -1 on failure. Handles are
 * session-specific. Discard partial data after a failed or short read. */
int oc_lookup(oc_nfs *nfs, const char *relative_ascii_path, oc_handle *out);
int oc_size(oc_nfs *nfs, const oc_handle *handle, uint32_t *out);
int oc_read_at(oc_nfs *nfs, const oc_handle *handle, uint32_t offset,
               void *buf, unsigned length);

#endif
