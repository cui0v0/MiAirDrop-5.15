# Upstream sources

Imported from MiAirDrop commit c5d819358bfa85d155f3940bdaecff317ae0126b.
The 6.6 port configures the channel 6 TX rate, uses HT/VHT/HE station capabilities,
and releases the engine's peer table and pending frames after each session.
The receive path treats radiotap signal and Flags as optional. When Flags are
absent, a matching CRC32 identifies an unmarked FCS to strip.
The 6.6 port also uses Xiaomi's QoS data header and adapts the firmware
schedule and roam handling from MiAirDrop 2026.12.06.3. [Upstream scheduler](https://github.com/wxxsfxyzm/MiAirDrop/blob/3e128bec79ef35b830273f6357a7a006c054ea86/xos_engine/android/hopping.c)

For a known peer sending to the phone without an AirDrop service response, the
engine can submit its advertised HT/VHT/HE capabilities when the local host
first sends unicast IPv6 TCP to that peer. The WLAN provider uses its AST
entry for the replies.

For 5 GHz sessions with the 4 KiB WLAN receive buffer configured, dada
advertises two HT/VHT streams and a 3895-byte maximum VHT MPDU. [Upstream buffer change](https://github.com/wxxsfxyzm/MiAirDrop/commit/d083f00974e937f38a00039860833ab08bb22936)

TX A-MSDU adapts the upstream frame format to two queued, large IPv6 TCP
packets with matching Ethernet endpoints. It is enabled for 5 GHz sessions
with an active peer, uses the peer's advertised limit within a 3000-byte
MPDU, and falls back to single frames after an injection error. [Upstream TX A-MSDU](https://github.com/wxxsfxyzm/MiAirDrop/commit/9b1c686c5cd64480311f5dedbffc8dd526201910)

| Directory | Upstream | Version | License |
| --- | --- | --- | --- |
| `owl/` | https://github.com/seemoo-lab/owl `src/` | `0ee3263f944ea721c355f826aa90d636d012a512` | GPL-3.0-or-later |
| `radiotap/` | https://github.com/radiotap/radiotap-library (OWL submodule) | `94984dd829a605a2d7af55241145c159607f3b30` | ISC |
| `libev/` | http://dist.schmorp.de/libev/Attic/libev-4.33.tar.gz (sha256 `507eb7b8d1015fbec5b935f34ebed15bf346bed04a11ab82b8eee848c4205aea`) | 4.33 | BSD-2-Clause or GPL-2.0-or-later |

`radiotap/` is unmodified. Android-specific code lives in `android/`.

## Changes to OWL (`owl/`)

| File | Change | Why |
| --- | --- | --- |
| `rx.c` (`awdl_rx_action`) | Trailing bytes after the last TLV are logged instead of rejecting the frame | The Wonder driver delivers frames with an FCS that radiotap does not flag; Xiaomi's library accepts them the same way |
| `tx.c` (`ieee80211_init_awdl_data_hdr`) | Use QoS data with TID 0 and normal acknowledgment | Matches the Xiaomi AWDL data header |
