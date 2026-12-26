// Framed serial protocol between the call box and the phone agent app.
// See ../../docs/callbox-protocol.md. Every frame:
//   0xA5 0x5A | type (1) | length (2, little endian) | payload | checksum (1)
// checksum = XOR of type, both length bytes and every payload byte.
#pragma once
#include <stddef.h>
#include <stdint.h>

#define LINK_BAUD 921600

enum {
    FRAME_HELLO      = 0x01,  // box -> app, JSON
    FRAME_EVENT      = 0x02,  // box -> app, JSON
    FRAME_LOG        = 0x03,  // box -> app, text
    FRAME_AUDIO_UP   = 0x10,  // box -> app, PCM 16-bit LE mono (what the caller says)
    FRAME_COMMAND    = 0x20,  // app -> box, text command
    FRAME_AUDIO_DOWN = 0x21,  // app -> box, PCM 16-bit LE mono (what the agent says)
};

#define LINK_MAX_PAYLOAD 1024

typedef void (*link_command_cb_t)(const char *cmd);
typedef void (*link_audio_cb_t)(const uint8_t *pcm, size_t len);

void link_init(link_command_cb_t on_command, link_audio_cb_t on_audio);
void link_send(uint8_t type, const void *payload, size_t len);
void link_event(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
// Queue uplink audio from the Bluetooth task; never blocks.
void link_queue_uplink(const uint8_t *pcm, size_t len);
void link_reset_uplink(void);
