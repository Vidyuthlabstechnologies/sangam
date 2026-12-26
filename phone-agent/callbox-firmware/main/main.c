// Sangam call box firmware (original ESP32 / ESP32-WROOM-32).
//
// The box pairs with the business phone as a Bluetooth hands-free headset.
// When a call is answered through it, the phone sends the caller's voice to
// the box and plays whatever the box sends back as the business's voice.
// The box passes both directions to the phone agent app over the board's USB
// cable (USB OTG to the same phone), so the AI on the phone does the talking
// on the business's own SIM number. No phone line provider is involved.
#include "driver/gpio.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hf.h"
#include "link.h"
#include "nvs_flash.h"

#define LED_GPIO GPIO_NUM_2   // blue LED on most ESP32 DevKit boards

static void on_command(const char *cmd)
{
    hf_handle_command(cmd);
}

static void on_audio(const uint8_t *pcm, size_t len)
{
    hf_push_downlink(pcm, len);
}

// Slow blink: waiting for the phone. Solid: phone connected. Fast blink: call audio.
static void led_task(void *arg)
{
    gpio_reset_pin(LED_GPIO);
    gpio_set_direction(LED_GPIO, GPIO_MODE_OUTPUT);
    int tick = 0;
    int hello = 0;
    for (;;) {
        int st = hf_state();
        int on = st == 1 ? 1 : (st == 2 ? (tick & 1) : ((tick / 8) & 1));
        gpio_set_level(LED_GPIO, on);
        if (++hello >= 30) {   // every 3 s, so the app finds the box whenever it opens
            hello = 0;
            static const char hello_json[] = "{\"box\":\"sangam-callbox\",\"proto\":1,\"fw\":\"1.0\"}";
            link_send(FRAME_HELLO, hello_json, sizeof(hello_json) - 1);
            hf_send_status();
        }
        tick++;
        vTaskDelay(pdMS_TO_TICKS(100));
    }
}

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    link_init(on_command, on_audio);
    hf_start();
    xTaskCreate(led_task, "led", 3072, NULL, 3, NULL);
}
