/* Replay the experiment's frame builder and the local A-MSDU decoder. */
#include <assert.h>
#include <stdio.h>

#include "core.c"
#include "wonder_nl.h"

static const struct ether_addr receiver = {{0x02, 0, 0, 0, 0, 1}};
static const struct ether_addr sender = {{0x02, 0, 0, 0, 0, 2}};
static uint8_t input[ETHER_MAX_LEN];
static int input_len, reads, socket_calls;
static bool socket_reject;
static uint8_t output[4096];
static int output_len;

int host_recv(const struct io_state *state, uint8_t *buf, int *len) {
	(void) state;
	reads++;
	if (!input_len)
		return -1;
	assert(*len >= input_len);
	memcpy(buf, input, input_len);
	*len = input_len;
	input_len = 0;
	return 0;
}

int wlan_send(const struct io_state *state, const uint8_t *buf, int len) {
	(void) state;
	socket_calls++;
	assert(len > 0 && len <= (int) sizeof(output));
	if (socket_reject)
		return -1;
	memcpy(output, buf, len);
	output_len = len;
	return 0;
}

int log_log(int level, const char *file, int line, const char *fmt, ...) {
	(void) level;
	(void) file;
	(void) line;
	(void) fmt;
	return 0;
}

int wnl_set_station_info(int ifindex, uint32_t action, const struct wnl_station *station) {
	(void) ifindex;
	(void) action;
	(void) station;
	return 0;
}

enum peers_status awdl_peer_get(awdl_peers_t peers, const struct ether_addr *addr, struct awdl_peer **peer) {
	(void) peers;
	(void) peer;
	assert(!memcmp(addr, &sender, sizeof(sender)));
	return PEERS_OK;
}

static void init_frame(uint8_t *frame, int len, uint8_t pattern) {
	memset(frame, pattern, len);
	memcpy(frame, &receiver, sizeof(receiver));
	memcpy(frame + ETHER_SRC_OFFSET, &sender, sizeof(sender));
	frame[12] = 0x86;
	frame[13] = 0xdd;
	frame[14] = 0x60;
	frame[20] = IPPROTO_TCP;
}

static void register_peer(void) {
	struct awdl_peer peer = {.addr = receiver};
	/* VHT capability IE recorded in a Mac AWDL action frame. */
	const uint8_t vht[] = {191, 12, 0x36, 0x00, 0x80, 0x03, 0xfa, 0xff, 0, 0, 0xfa, 0xff, 0, 0};
	const uint8_t service[] = {1};
	station_reset(1);
	const struct buf *tlv = buf_new_const(vht, sizeof(vht));
	station_tlv_cb(&peer, 17, tlv, NULL, NULL);
	buf_free(tlv);
	assert(station_amsdu_limit(&receiver) == 0);
	tlv = buf_new_const(service, sizeof(service));
	station_tlv_cb(&peer, 2, tlv, NULL, NULL);
	buf_free(tlv);
	assert(station_amsdu_limit(&receiver) == 11414);
}

int main(void) {
	uint8_t first[1463], second[1464];
	init_frame(first, sizeof(first), 0x19);
	init_frame(second, sizeof(second), 0x2a);
	struct daemon_state state = {0};
	state.next = (struct buf *) buf_new_const(first, sizeof(first));
	assert(!try_send_amsdu_pair(&state, &receiver) && !reads);
	state.tx_amsdu_enabled = true;
	assert(!try_send_amsdu_pair(&state, &receiver) && !reads);
	register_peer();
	assert(!try_send_amsdu_pair(&state, &receiver) && reads == 1);

	uint8_t ack[74];
	init_frame(ack, sizeof(ack), 0);
	struct buf *saved = state.next;
	state.next = (struct buf *) buf_new_const(ack, sizeof(ack));
	assert(!try_send_amsdu_pair(&state, &receiver) && reads == 1);
	buf_free(state.next);
	state.next = saved;

	memcpy(input, second, sizeof(second));
	input[0] = 0x33;
	input_len = sizeof(second);
	assert(!try_send_amsdu_pair(&state, &receiver) && !socket_calls);
	struct buf *held = read_host_frame(&state);
	assert(buf_data(held)[0] == 0x33 && !state.prefetched);
	buf_free(held);

	init_frame(input, sizeof(input), 0x21);
	input_len = sizeof(input);
	assert(!try_send_amsdu_pair(&state, &receiver) && !socket_calls && state.prefetched);
	buf_free(read_host_frame(&state));

	memcpy(input, second, sizeof(second));
	input_len = sizeof(second);
	assert(try_send_amsdu_pair(&state, &receiver));
	assert(state.tx_amsdu_frames == 1 && state.awdl_state.stats.tx_data == 2 && !state.prefetched);
	assert(output_len == 2995 && output[2] == 9 && output[9 + 24] == 0x80);
	assert(!memcmp(output + 9 + 4, &receiver, sizeof(receiver)));
	const uint8_t *body = output + 9 + 26;
	assert((body[12] << 8 | body[13]) == sizeof(first) + 2);
	assert(body[1479] == 0); /* first subframe's alignment byte */
	assert((body[1480 + 12] << 8 | body[1480 + 13]) == sizeof(second) + 2);
	const struct buf *aggregate = buf_new_const(body, output_len - (body - output));
	struct buf *frames[2], **end = frames;
	assert(awdl_rx_data_amsdu(aggregate, &end, &sender, &receiver, &state.awdl_state) == RX_OK);
	assert(end == frames + 2);
	/* The local decoder retains the capacity of its Ethernet output buffer. */
	assert(buf_len(frames[0]) >= (int) sizeof(first) && !memcmp(buf_data(frames[0]), first, sizeof(first)));
	assert(buf_len(frames[1]) >= (int) sizeof(second) && !memcmp(buf_data(frames[1]), second, sizeof(second)));
	buf_free(aggregate);
	buf_free(frames[0]);
	buf_free(frames[1]);

	socket_reject = true;
	memcpy(input, second, sizeof(second));
	input_len = sizeof(second);
	assert(!try_send_amsdu_pair(&state, &receiver));
	assert(state.tx_amsdu_failed == 1 && !state.tx_amsdu_enabled && state.tx_amsdu_frames == 1);
	held = read_host_frame(&state);
	assert(buf_len(held) == sizeof(second) && !memcmp(buf_data(held), second, sizeof(second)));
	buf_free(held);
	buf_free(state.next);
	puts("PASS: TX A-MSDU encoding, receive round trip, eligibility, queue order and injection fallback");
	return 0;
}
