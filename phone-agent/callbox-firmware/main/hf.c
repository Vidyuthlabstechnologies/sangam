// Bluetooth side of the call box: pairs with the business phone as a
// hands-free headset (HFP HF role), reports call events, and moves call audio
// between the phone (SCO link) and the app (serial link).
#include "hf.h"

#include <ctype.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "esp_bt.h"
#include "esp_bt_device.h"
#include "esp_bt_main.h"
#include "esp_gap_bt_api.h"
#include "esp_hf_client_api.h"
#include "esp_hf_client_legacy_api.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/ringbuf.h"
#include "link.h"
#include "nvs.h"

#define TAG "callbox"
#define DEVICE_NAME "Sangam Call Box"
#define DOWNLINK_RB_SIZE (16 * 1024)
#define NVS_NS "callbox"
#define NVS_PEER "peer"

static esp_bd_addr_t s_peer;
static bool s_have_peer;
static volatile bool s_slc;          // service level connection with the phone
static volatile int s_audio_rate;    // 0 = no call audio, else 8000 or 16000
static volatile int s_call_active;
static volatile int s_call_setup;
static RingbufHandle_t s_downlink;
static uint32_t s_under_runs;

static const char *setup_name(int s)
{
    switch (s) {
    case ESP_HF_CALL_SETUP_STATUS_INCOMING: return "incoming";
    case ESP_HF_CALL_SETUP_STATUS_OUTGOING_DIALING: return "dialing";
    case ESP_HF_CALL_SETUP_STATUS_OUTGOING_ALERTING: return "alerting";
    default: return "idle";
    }
}

static void bda_str(const esp_bd_addr_t bda, char *out)
{
    sprintf(out, "%02x:%02x:%02x:%02x:%02x:%02x", bda[0], bda[1], bda[2], bda[3], bda[4], bda[5]);
}

static void save_peer(const esp_bd_addr_t bda)
{
    nvs_handle_t h;
    if (nvs_open(NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
        nvs_set_blob(h, NVS_PEER, bda, ESP_BD_ADDR_LEN);
        nvs_commit(h);
        nvs_close(h);
    }
}

static void load_peer(void)
{
    nvs_handle_t h;
    size_t len = ESP_BD_ADDR_LEN;
    if (nvs_open(NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        s_have_peer = nvs_get_blob(h, NVS_PEER, s_peer, &len) == ESP_OK && len == ESP_BD_ADDR_LEN;
        nvs_close(h);
    }
}

int hf_state(void)
{
    if (s_audio_rate) return 2;
    return s_slc ? 1 : 0;
}

void hf_send_status(void)
{
    char peer[18] = "";
    if (s_have_peer) bda_str(s_peer, peer);
    link_event("{\"e\":\"status\",\"phone\":%s,\"peer\":\"%s\",\"call\":%d,\"setup\":\"%s\",\"rate\":%d,\"underruns\":%" PRIu32 "}",
               s_slc ? "true" : "false", peer, s_call_active, setup_name(s_call_setup), s_audio_rate, s_under_runs);
}

// ---- audio: phone -> app (uplink) and app -> phone (downlink) ----

static void incoming_cb(const uint8_t *buf, uint32_t len)
{
    link_queue_uplink(buf, len);
    // Ask the stack to pull the next block of agent speech.
    esp_hf_client_outgoing_data_ready();
}

static uint32_t outgoing_cb(uint8_t *buf, uint32_t len)
{
    size_t got = 0;
    while (got < len) {
        size_t n = 0;
        uint8_t *p = xRingbufferReceiveUpTo(s_downlink, &n, 0, len - got);
        if (!p) break;
        memcpy(buf + got, p, n);
        vRingbufferReturnItem(s_downlink, p);
        got += n;
    }
    if (got < len) {
        // Nothing to say right now: keep the line open with silence.
        if (got) s_under_runs++;
        memset(buf + got, 0, len - got);
    }
    return len;
}

void hf_push_downlink(const uint8_t *pcm, size_t len)
{
    if (s_audio_rate && s_downlink) {
        xRingbufferSend(s_downlink, pcm, len, 0);
    }
}

static void flush_downlink(void)
{
    size_t n;
    void *p;
    while ((p = xRingbufferReceiveUpTo(s_downlink, &n, 0, DOWNLINK_RB_SIZE)) != NULL) {
        vRingbufferReturnItem(s_downlink, p);
    }
}

// ---- commands from the app ----

void hf_handle_command(const char *cmd)
{
    esp_err_t err = ESP_OK;
    if (strcmp(cmd, "status") == 0) {
        hf_send_status();
        return;
    } else if (strcmp(cmd, "answer") == 0) {
        err = esp_hf_client_answer_call();
    } else if (strcmp(cmd, "hangup") == 0) {
        err = esp_hf_client_reject_call();   // AT+CHUP: ends a ringing or active call
    } else if (strncmp(cmd, "dial ", 5) == 0) {
        char num[24];
        size_t j = 0;
        for (const char *p = cmd + 5; *p && j < sizeof(num) - 1; p++) {
            if (isdigit((unsigned char)*p) || (*p == '+' && j == 0)) num[j++] = *p;
        }
        num[j] = 0;
        err = j >= 3 ? esp_hf_client_dial(num) : ESP_ERR_INVALID_ARG;
    } else if (strncmp(cmd, "dtmf ", 5) == 0) {
        err = esp_hf_client_send_dtmf(cmd[5]);
    } else if (strcmp(cmd, "audio_on") == 0) {
        err = s_have_peer ? esp_hf_client_connect_audio(s_peer) : ESP_ERR_INVALID_STATE;
    } else if (strcmp(cmd, "audio_off") == 0) {
        err = s_have_peer ? esp_hf_client_disconnect_audio(s_peer) : ESP_ERR_INVALID_STATE;
    } else if (strcmp(cmd, "connect") == 0) {
        err = s_have_peer ? esp_hf_client_connect(s_peer) : ESP_ERR_INVALID_STATE;
    } else if (strcmp(cmd, "forget") == 0) {
        int count = esp_bt_gap_get_bond_device_num();
        if (count > 0) {
            esp_bd_addr_t list[8];
            if (count > 8) count = 8;
            esp_bt_gap_get_bond_device_list(&count, list);
            for (int i = 0; i < count; i++) esp_bt_gap_remove_bond_device(list[i]);
        }
        nvs_handle_t h;
        if (nvs_open(NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
            nvs_erase_key(h, NVS_PEER);
            nvs_commit(h);
            nvs_close(h);
        }
        s_have_peer = false;
    } else {
        err = ESP_ERR_NOT_SUPPORTED;
    }
    link_event("{\"e\":\"ack\",\"cmd\":\"%.16s\",\"ok\":%s}", cmd, err == ESP_OK ? "true" : "false");
}

// ---- Bluetooth callbacks ----

static void gap_cb(esp_bt_gap_cb_event_t event, esp_bt_gap_cb_param_t *param)
{
    switch (event) {
    case ESP_BT_GAP_AUTH_CMPL_EVT:
        if (param->auth_cmpl.stat == ESP_BT_STATUS_SUCCESS) {
            ESP_LOGI(TAG, "paired with %s", param->auth_cmpl.device_name);
            link_event("{\"e\":\"paired\",\"name\":\"%.40s\"}", (char *)param->auth_cmpl.device_name);
        } else {
            link_event("{\"e\":\"pair_failed\",\"status\":%d}", param->auth_cmpl.stat);
        }
        break;
    case ESP_BT_GAP_CFM_REQ_EVT:
        // The box has no screen: accept the number the phone shows.
        esp_bt_gap_ssp_confirm_reply(param->cfm_req.bda, true);
        break;
    default:
        break;
    }
}

static void hf_cb(esp_hf_client_cb_event_t event, esp_hf_client_cb_param_t *param)
{
    char peer[18];
    switch (event) {
    case ESP_HF_CLIENT_CONNECTION_STATE_EVT: {
        int st = param->conn_stat.state;
        bda_str(param->conn_stat.remote_bda, peer);
        if (st == ESP_HF_CLIENT_CONNECTION_STATE_SLC_CONNECTED) {
            s_slc = true;
            memcpy(s_peer, param->conn_stat.remote_bda, ESP_BD_ADDR_LEN);
            s_have_peer = true;
            save_peer(s_peer);
        } else if (st == ESP_HF_CLIENT_CONNECTION_STATE_DISCONNECTED) {
            s_slc = false;
            s_call_active = 0;
            s_call_setup = 0;
        }
        static const char *names[] = {"disconnected", "connecting", "connected", "slc", "disconnecting"};
        link_event("{\"e\":\"bt\",\"state\":\"%s\",\"peer\":\"%s\"}", st >= 0 && st <= 4 ? names[st] : "unknown", peer);
        break;
    }
    case ESP_HF_CLIENT_AUDIO_STATE_EVT: {
        int st = param->audio_stat.state;
        if (st == ESP_HF_CLIENT_AUDIO_STATE_CONNECTED || st == ESP_HF_CLIENT_AUDIO_STATE_CONNECTED_MSBC) {
            flush_downlink();
            link_reset_uplink();
            s_under_runs = 0;
            s_audio_rate = st == ESP_HF_CLIENT_AUDIO_STATE_CONNECTED_MSBC ? 16000 : 8000;
            esp_hf_client_register_data_callback(incoming_cb, outgoing_cb);
            // Keep the radio for the call: stop being discoverable.
            esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE, ESP_BT_NON_DISCOVERABLE);
        } else if (st == ESP_HF_CLIENT_AUDIO_STATE_DISCONNECTED) {
            s_audio_rate = 0;
            flush_downlink();
            esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE, ESP_BT_GENERAL_DISCOVERABLE);
        }
        if (st != ESP_HF_CLIENT_AUDIO_STATE_CONNECTING) {
            link_event("{\"e\":\"audio\",\"state\":\"%s\",\"rate\":%d}", s_audio_rate ? "on" : "off", s_audio_rate);
        }
        break;
    }
    case ESP_HF_CLIENT_CIND_CALL_EVT:
        s_call_active = param->call.status;
        link_event("{\"e\":\"call\",\"active\":%d}", s_call_active);
        break;
    case ESP_HF_CLIENT_CIND_CALL_SETUP_EVT:
        s_call_setup = param->call_setup.status;
        link_event("{\"e\":\"setup\",\"state\":\"%s\"}", setup_name(s_call_setup));
        break;
    case ESP_HF_CLIENT_CLIP_EVT:
        link_event("{\"e\":\"clip\",\"number\":\"%.24s\"}", param->clip.number ? param->clip.number : "");
        break;
    case ESP_HF_CLIENT_RING_IND_EVT:
        link_event("{\"e\":\"ring\"}");
        break;
    case ESP_HF_CLIENT_AT_RESPONSE_EVT:
        link_event("{\"e\":\"at\",\"code\":%d,\"cme\":%d}", param->at_response.code, param->at_response.cme);
        break;
    default:
        break;
    }
}

void hf_start(void)
{
    s_downlink = xRingbufferCreate(DOWNLINK_RB_SIZE, RINGBUF_TYPE_BYTEBUF);
    load_peer();

    ESP_ERROR_CHECK(esp_bt_controller_mem_release(ESP_BT_MODE_BLE));
    esp_bt_controller_config_t bt_cfg = BT_CONTROLLER_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_bt_controller_init(&bt_cfg));
    ESP_ERROR_CHECK(esp_bt_controller_enable(ESP_BT_MODE_CLASSIC_BT));
    ESP_ERROR_CHECK(esp_bluedroid_init());
    ESP_ERROR_CHECK(esp_bluedroid_enable());

    esp_bt_gap_set_device_name(DEVICE_NAME);
    esp_bt_gap_register_callback(gap_cb);

    // Look like a hands-free kit so the phone sends call audio to us.
    esp_bt_cod_t cod = {0};
    cod.major = ESP_BT_COD_MAJOR_DEV_AV;
    cod.minor = 0x02;   // hands-free device
    cod.service = ESP_BT_COD_SRVC_AUDIO | ESP_BT_COD_SRVC_TELEPHONY;
    esp_bt_gap_set_cod(cod, ESP_BT_SET_COD_ALL);

    esp_bt_io_cap_t iocap = ESP_BT_IO_CAP_NONE;
    esp_bt_gap_set_security_param(ESP_BT_SP_IOCAP_MODE, &iocap, sizeof(iocap));
    esp_bt_pin_code_t pin = {'0', '0', '0', '0'};
    esp_bt_gap_set_pin(ESP_BT_PIN_TYPE_FIXED, 4, pin);

    esp_hf_client_register_callback(hf_cb);
    esp_hf_client_init();

    esp_bt_gap_set_scan_mode(ESP_BT_CONNECTABLE, ESP_BT_GENERAL_DISCOVERABLE);
    if (s_have_peer) {
        esp_hf_client_connect(s_peer);   // reconnect to the business phone after a restart
    }
}
