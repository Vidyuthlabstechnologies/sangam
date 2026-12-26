#pragma once
#include <stddef.h>
#include <stdint.h>

void hf_start(void);
void hf_handle_command(const char *cmd);
void hf_push_downlink(const uint8_t *pcm, size_t len);
// Snapshot for the LED and the HELLO frame.
int hf_state(void);   // 0 waiting for phone, 1 phone connected, 2 call audio flowing
void hf_send_status(void);
