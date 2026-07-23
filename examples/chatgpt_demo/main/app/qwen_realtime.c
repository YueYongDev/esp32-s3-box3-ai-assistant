#include <stdlib.h>
#include <string.h>
#include "cJSON.h"
#include "esp_crt_bundle.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_websocket_client.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/base64.h"
#include "qwen_realtime.h"

#define QWEN_MODEL "qwen3.5-omni-plus-realtime"
#define QWEN_URI_MAX 256
#define QWEN_HEADER_MAX 224

static const char *TAG = "qwen_realtime";
static esp_websocket_client_handle_t s_client;
static qwen_realtime_callbacks_t s_callbacks;
static char s_uri[QWEN_URI_MAX];
static char s_auth_header[QWEN_HEADER_MAX];
static char *s_rx;
static size_t s_rx_size;
static size_t s_rx_used;
static volatile bool s_connected;

static void set_state(qwen_realtime_state_t state, int detail)
{
    if (s_callbacks.on_state) {
        s_callbacks.on_state(state, detail);
    }
}

static esp_err_t build_realtime_uri(const char *base_url)
{
    if (!strncmp(base_url, "ws://", 5) || !strncmp(base_url, "wss://", 6)) {
        if (strlen(base_url) >= sizeof(s_uri)) {
            return ESP_ERR_INVALID_SIZE;
        }
        strlcpy(s_uri, base_url, sizeof(s_uri));
        return ESP_OK;
    }
    const char *scheme = strstr(base_url, "://");
    if (!scheme) {
        return ESP_ERR_INVALID_ARG;
    }
    const char *host = scheme + 3;
    const char *slash = strchr(host, '/');
    size_t host_len = slash ? (size_t)(slash - host) : strlen(host);
    if (!host_len || host_len > 160) {
        return ESP_ERR_INVALID_ARG;
    }
    int written = snprintf(s_uri, sizeof(s_uri),
                           "wss://%.*s/api-ws/v1/realtime?model=%s",
                           (int)host_len, host, QWEN_MODEL);
    return written > 0 && written < sizeof(s_uri) ? ESP_OK : ESP_ERR_INVALID_SIZE;
}

static esp_err_t send_text(const char *text)
{
    if (!s_client || !esp_websocket_client_is_connected(s_client)) {
        return ESP_ERR_INVALID_STATE;
    }
    int sent = esp_websocket_client_send_text(s_client, text, strlen(text), pdMS_TO_TICKS(5000));
    return sent >= 0 ? ESP_OK : ESP_FAIL;
}

static void send_session_config(void)
{
    static const char config[] =
        "{\"type\":\"session.update\",\"session\":{"
        "\"modalities\":[\"text\",\"audio\"],"
        "\"voice\":\"Tina\","
        "\"instructions\":\"你是一个反应迅速的中文桌面语音助手。只给最终答案，绝不展示思考、推理、分析过程或中间步骤。默认最多三句话、80个汉字，除非用户明确要求详细回答。表达自然、口语化、有温度。\","
        "\"max_tokens\":160,"
        "\"input_audio_format\":\"pcm\",\"output_audio_format\":\"pcm\"," 
        "\"input_audio_transcription\":{\"model\":\"qwen3-asr-flash-realtime\",\"language\":\"zh\"},"
        "\"enable_search\":true,"
        "\"search_options\":{\"enable_source\":true},"
        "\"turn_detection\":null}}";
    esp_err_t err = send_text(config);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "Failed to send session.update: %s", esp_err_to_name(err));
    }
}

static void parse_server_event(char *json_text)
{
    cJSON *root = cJSON_Parse(json_text);
    cJSON *type = root ? cJSON_GetObjectItemCaseSensitive(root, "type") : NULL;
    if (!cJSON_IsString(type)) {
        cJSON_Delete(root);
        return;
    }

    if (!strcmp(type->valuestring, "session.updated")) {
        ESP_LOGI(TAG, "Session updated: multi-turn context active, web search enabled");
    } else if (!strcmp(type->valuestring, "response.created")) {
        set_state(QWEN_REALTIME_RESPONDING, 0);
    } else if (!strcmp(type->valuestring, "input_audio_buffer.committed")) {
        /* Manual mode requires an explicit response.create only after the
         * server has acknowledged the committed user audio. */
        esp_err_t err = send_text("{\"type\":\"response.create\"}");
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "Failed to send response.create: %s", esp_err_to_name(err));
            set_state(QWEN_REALTIME_ERROR, err);
        }
    } else if (!strcmp(type->valuestring, "response.audio.delta")) {
        cJSON *delta = cJSON_GetObjectItemCaseSensitive(root, "delta");
        if (cJSON_IsString(delta) && s_callbacks.on_audio) {
            size_t input_len = strlen(delta->valuestring);
            size_t capacity = input_len * 3 / 4 + 4;
            uint8_t *audio = heap_caps_malloc(capacity, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
            size_t audio_len = 0;
            if (audio && mbedtls_base64_decode(audio, capacity, &audio_len,
                                               (const unsigned char *)delta->valuestring,
                                               input_len) == 0) {
                s_callbacks.on_audio(audio, audio_len);
            }
            free(audio);
        }
    } else if (!strcmp(type->valuestring, "conversation.item.input_audio_transcription.delta")) {
        cJSON *text = cJSON_GetObjectItemCaseSensitive(root, "text");
        if (cJSON_IsString(text) && s_callbacks.on_user_text) {
            s_callbacks.on_user_text(text->valuestring, false);
        }
    } else if (!strcmp(type->valuestring, "conversation.item.input_audio_transcription.completed")) {
        cJSON *transcript = cJSON_GetObjectItemCaseSensitive(root, "transcript");
        if (cJSON_IsString(transcript) && s_callbacks.on_user_text) {
            s_callbacks.on_user_text(transcript->valuestring, true);
        }
    } else if (!strcmp(type->valuestring, "response.audio_transcript.delta")) {
        cJSON *delta = cJSON_GetObjectItemCaseSensitive(root, "delta");
        if (cJSON_IsString(delta) && s_callbacks.on_assistant_text) {
            s_callbacks.on_assistant_text(delta->valuestring, false);
        }
    } else if (!strcmp(type->valuestring, "response.audio_transcript.done")) {
        cJSON *transcript = cJSON_GetObjectItemCaseSensitive(root, "transcript");
        if (cJSON_IsString(transcript) && s_callbacks.on_assistant_text) {
            s_callbacks.on_assistant_text(transcript->valuestring, true);
        }
    } else if (!strcmp(type->valuestring, "response.done")) {
        cJSON *response = cJSON_GetObjectItemCaseSensitive(root, "response");
        cJSON *usage = response ? cJSON_GetObjectItemCaseSensitive(response, "usage") : NULL;
        cJSON *plugins = usage ? cJSON_GetObjectItemCaseSensitive(usage, "plugins") : NULL;
        cJSON *search = plugins ? cJSON_GetObjectItemCaseSensitive(plugins, "search") : NULL;
        cJSON *count = search ? cJSON_GetObjectItemCaseSensitive(search, "count") : NULL;
        if (cJSON_IsNumber(count)) {
            ESP_LOGI(TAG, "Web search used: %d request(s)", count->valueint);
        }
        set_state(QWEN_REALTIME_CONNECTED, 0);
    } else if (!strcmp(type->valuestring, "error")) {
        cJSON *error = cJSON_GetObjectItemCaseSensitive(root, "error");
        cJSON *code = error ? cJSON_GetObjectItemCaseSensitive(error, "code") : NULL;
        cJSON *message = error ? cJSON_GetObjectItemCaseSensitive(error, "message") : NULL;
        cJSON *param = error ? cJSON_GetObjectItemCaseSensitive(error, "param") : NULL;
        ESP_LOGE(TAG, "Server error code=%s param=%s message=%s",
                 cJSON_IsString(code) ? code->valuestring : "unknown",
                 cJSON_IsString(param) ? param->valuestring : "none",
                 cJSON_IsString(message) ? message->valuestring : "none");
        set_state(QWEN_REALTIME_ERROR, ESP_ERR_INVALID_RESPONSE);
    }
    cJSON_Delete(root);
}

static void websocket_event(void *arg, esp_event_base_t base, int32_t event_id, void *event_data)
{
    (void)arg;
    (void)base;
    esp_websocket_event_data_t *event = event_data;
    if (event_id == WEBSOCKET_EVENT_CONNECTED) {
        s_connected = true;
        ESP_LOGI(TAG, "Realtime WebSocket connected");
        set_state(QWEN_REALTIME_CONNECTED, 0);
        send_session_config();
    } else if (event_id == WEBSOCKET_EVENT_DATA && event->op_code == 0x1) {
        if (event->payload_offset == 0) {
            free(s_rx);
            s_rx_size = event->payload_len + 1;
            s_rx = heap_caps_malloc(s_rx_size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
            s_rx_used = 0;
        }
        if (s_rx && s_rx_used + event->data_len < s_rx_size) {
            memcpy(s_rx + s_rx_used, event->data_ptr, event->data_len);
            s_rx_used += event->data_len;
            if (s_rx_used == event->payload_len) {
                s_rx[s_rx_used] = '\0';
                parse_server_event(s_rx);
                free(s_rx);
                s_rx = NULL;
                s_rx_size = s_rx_used = 0;
            }
        }
    } else if (event_id == WEBSOCKET_EVENT_ERROR) {
        int status = event ? event->error_handle.esp_ws_handshake_status_code : 0;
        ESP_LOGE(TAG, "WebSocket error, handshake HTTP status=%d", status);
        set_state(QWEN_REALTIME_ERROR, status);
    } else if (event_id == WEBSOCKET_EVENT_DISCONNECTED || event_id == WEBSOCKET_EVENT_CLOSED) {
        s_connected = false;
        set_state(QWEN_REALTIME_DISCONNECTED, 0);
    }
}

esp_err_t qwen_realtime_init(const char *base_url, const char *api_key,
                             const qwen_realtime_callbacks_t *callbacks)
{
    if (!base_url || !api_key || !callbacks || strncmp(api_key, "sk-", 3)) {
        return ESP_ERR_INVALID_ARG;
    }
    esp_err_t err = build_realtime_uri(base_url);
    if (err != ESP_OK) {
        return err;
    }
    s_callbacks = *callbacks;
    int written = snprintf(s_auth_header, sizeof(s_auth_header), "Authorization: Bearer %s\r\n", api_key);
    if (written <= 0 || written >= sizeof(s_auth_header)) {
        return ESP_ERR_INVALID_SIZE;
    }
    return ESP_OK;
}

esp_err_t qwen_realtime_start(void)
{
    if (s_client) {
        return ESP_ERR_INVALID_STATE;
    }
    esp_websocket_client_config_t config = {
        .uri = s_uri,
        .headers = s_auth_header,
        .crt_bundle_attach = esp_crt_bundle_attach,
        .buffer_size = 8192,
        .task_stack = 8192,
        .network_timeout_ms = 15000,
        .reconnect_timeout_ms = 3000,
        .ping_interval_sec = 10,
    };
    s_client = esp_websocket_client_init(&config);
    if (!s_client) {
        return ESP_ERR_NO_MEM;
    }
    esp_websocket_register_events(s_client, WEBSOCKET_EVENT_ANY, websocket_event, NULL);
    set_state(QWEN_REALTIME_CONNECTING, 0);
    return esp_websocket_client_start(s_client);
}

esp_err_t qwen_realtime_wait_connected(uint32_t timeout_ms)
{
    const TickType_t interval = pdMS_TO_TICKS(50);
    TickType_t remaining = pdMS_TO_TICKS(timeout_ms);
    while (!s_connected && remaining > 0) {
        vTaskDelay(interval);
        remaining = remaining > interval ? remaining - interval : 0;
    }
    return s_connected ? ESP_OK : ESP_ERR_TIMEOUT;
}

bool qwen_realtime_is_connected(void)
{
    return s_connected && s_client && esp_websocket_client_is_connected(s_client);
}

esp_err_t qwen_realtime_append_pcm16k(const uint8_t *pcm, size_t length)
{
    if (!pcm || !length || !s_client || !esp_websocket_client_is_connected(s_client)) {
        return ESP_ERR_INVALID_STATE;
    }
    size_t encoded_capacity = 4 * ((length + 2) / 3) + 1;
    unsigned char *encoded = heap_caps_malloc(encoded_capacity, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    size_t encoded_len = 0;
    if (!encoded) {
        return ESP_ERR_NO_MEM;
    }
    int rc = mbedtls_base64_encode(encoded, encoded_capacity, &encoded_len, pcm, length);
    cJSON *event = NULL;
    char *json = NULL;
    if (rc == 0) {
        encoded[encoded_len] = '\0';
        event = cJSON_CreateObject();
        cJSON_AddStringToObject(event, "type", "input_audio_buffer.append");
        cJSON_AddStringToObject(event, "audio", (char *)encoded);
        json = cJSON_PrintUnformatted(event);
    }
    free(encoded);
    cJSON_Delete(event);
    if (!json) {
        return ESP_ERR_NO_MEM;
    }
    esp_err_t err = send_text(json);
    free(json);
    return err;
}

esp_err_t qwen_realtime_commit(void)
{
    return send_text("{\"type\":\"input_audio_buffer.commit\"}");
}

esp_err_t qwen_realtime_cancel(void)
{
    return send_text("{\"type\":\"response.cancel\"}");
}

esp_err_t qwen_realtime_stop(void)
{
    if (!s_client) {
        return ESP_OK;
    }
    esp_websocket_client_stop(s_client);
    esp_websocket_client_destroy(s_client);
    s_client = NULL;
    s_connected = false;
    memset(s_auth_header, 0, sizeof(s_auth_header));
    free(s_rx);
    s_rx = NULL;
    set_state(QWEN_REALTIME_DISCONNECTED, 0);
    return ESP_OK;
}
