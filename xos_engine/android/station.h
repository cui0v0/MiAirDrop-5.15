/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Firmware peer (station) management: tells the Wonder driver about AWDL
 * peers and their HT/VHT/HE capabilities so unicast frames reach them.
 */
#ifndef XOS_STATION_H
#define XOS_STATION_H

#include <netinet/ether.h>
#include <stdint.h>

#include "state.h"
#include "wire.h"

void station_reset(int wlan_ifindex);
/* awdl_tlv_cb: collects capabilities and service records per peer. */
void station_tlv_cb(struct awdl_peer *peer, uint8_t type, const struct buf *val,
                    struct awdl_state *state, void *arg);
/* Called before sending a host frame to a known unicast AWDL peer. */
void station_note_unicast(const struct ether_addr *dst, const struct buf *frame);
/* A-MSDU payload accepted by an active peer. Zero if unknown. */
int station_amsdu_limit(const struct ether_addr *addr);
void station_peer_removed(const struct ether_addr *addr);
/* Sends DEL for every peer still known to the firmware. */
void station_clear(void);

#endif
