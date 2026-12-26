#include "link.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "driver/uart.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/ringbuf.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define LINK_UART UART_NUM_0
#define UPLINK_RB_SIZE (16 * 1024)   // 0.5 s at 16 kHz, 1 s at 8 kHz
#define UPLINK_CHUNK 320             // 10 ms at 16 kHz, 20 ms at 8 kHz

static SemaphoreHandle_t s_tx_lock;
static RingbufHandle_t s_uplink;
static link_command_cb_t s_on_command;
static link_audio_cb_t s_on_audio;

void link_send(uint8_t type, const void *payload, size_t len)
{
    if (len > LINK_MAX_PAYLOAD) {
        len = LINK_MAX_PAYLOAD;
    }
    uint8_t head[5] = {0xA5, 0x5A, type, (uint8_t)(len & 0xFF), (uint8_t)(len >> 8)};
    uint8_t sum = head[2] ^ head[3] ^ head[4];
    const uint8_t *p = payload;
    for (size_t i = 0; i < len; i++) {
        sum ^= p[i];
    }
    xSemaphoreTake(s_tx_lock, portMAX_DELAY);
    uart_write_bytes(LINK_UART, head, sizeof(head));
    if (len) {
        uart_write_bytes(LINK_UART, payload, len);
    }
    uart_write_bytes(LINK_UART, &sum, 1);
    xSemaphoreGive(s_tx_lock);
}

void link_event(const char *fmt, ...)
{
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n > 0) {
        link_send(FRAME_EVENT, buf, n < (int)sizeof(buf) ? (size_t)n : sizeof(buf) - 1);
    }
}

static int log_to_link(const char *fmt, va_list ap)
{
    char buf[200];
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    if (n > 0 && s_tx_lock) {
        link_send(FRAME_LOG, buf, n < (int)sizeof(buf) ? (size_t)n : sizeof(buf) - 1);
    }
    return n;
}

void link_queue_uplink(const uint8_t *pcm, size_t len)
{
    if (s_uplink) {
        // Drop rather than stall the Bluetooth stack if the app is not reading.
        xRingbufferSend(s_uplink, pcm, len, 0);
    }
}

void link_reset_uplink(void)
{
    size_t n;
    void *p;
    while ((p = xRingbufferReceiveUpTo(s_uplink, &n, 0, UPLINK_RB_SIZE)) != NULL) {
        vRingbufferReturnItem(s_uplink, p);
    }
}

static void uplink_task(void *arg)
{
    uint8_t chunk[UPLINK_CHUNK];
    size_t have = 0;
    for (;;) {
        size_t n = 0;
        uint8_t *p = xRingbufferReceiveUpTo(s_uplink, &n, pdMS_TO_TICKS(50), UPLINK_CHUNK - have);
        if (p) {
            memcpy(chunk + have, p, n);
            vRingbufferReturnItem(s_uplink, p);
            have += n;
        }
        if (have == UPLINK_CHUNK || (have > 0 && !p)) {
            link_send(FRAME_AUDIO_UP, chunk, have);
            have = 0;
        }
    }
}

static void rx_task(void *arg)
{
    static uint8_t payload[LINK_MAX_PAYLOAD + 1];
    enum { SYNC1, SYNC2, TYPE, LEN1, LEN2, BODY, SUM } st = SYNC1;
    uint8_t type = 0, sum = 0;
    size_t len = 0, got = 0;
    uint8_t buf[256];
    for (;;) {
        int n = uart_read_bytes(LINK_UART, buf, sizeof(buf), pdMS_TO_TICKS(100));
        for (int i = 0; i < n; i++) {
            uint8_t b = buf[i];
            switch (st) {
            case SYNC1: st = (b == 0xA5) ? SYNC2 : SYNC1; break;
            case SYNC2: st = (b == 0x5A) ? TYPE : (b == 0xA5 ? SYNC2 : SYNC1); break;
            case TYPE: type = b; sum = b; st = LEN1; break;
            case LEN1: len = b; sum ^= b; st = LEN2; break;
            case LEN2:
                len |= (size_t)b << 8; sum ^= b; got = 0;
                st = len > LINK_MAX_PAYLOAD ? SYNC1 : (len ? BODY : SUM);
                break;
            case BODY:
                payload[got++] = b; sum ^= b;
                if (got == len) st = SUM;
                break;
            case SUM:
                if (b == sum) {
                    if (type == FRAME_AUDIO_DOWN && s_on_audio) {
                        s_on_audio(payload, len);
                    } else if (type == FRAME_COMMAND && s_on_command) {
                        payload[len] = 0;
                        s_on_command((const char *)payload);
                    }
                }
                st = SYNC1;
                break;
            }
        }
    }
}

void link_init(link_command_cb_t on_command, link_audio_cb_t on_audio)
{
    s_on_command = on_command;
    s_on_audio = on_audio;
    uart_config_t cfg = {
        .baud_rate = LINK_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_ERROR_CHECK(uart_driver_install(LINK_UART, 8192, 8192, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(LINK_UART, &cfg));
    s_tx_lock = xSemaphoreCreateMutex();
    s_uplink = xRingbufferCreate(UPLINK_RB_SIZE, RINGBUF_TYPE_BYTEBUF);
    esp_log_set_vprintf(log_to_link);
    xTaskCreatePinnedToCore(rx_task, "link_rx", 4096, NULL, 10, NULL, 1);
    xTaskCreatePinnedToCore(uplink_task, "link_up", 4096, NULL, 11, NULL, 1);
}
