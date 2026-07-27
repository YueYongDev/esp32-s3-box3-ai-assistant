/*
 * SPDX-FileCopyrightText: 2023-2024 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: CC0-1.0
 */

#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/event_groups.h"
#include "freertos/queue.h"
#include "freertos/timers.h"
#include "esp_system.h"
#include "esp_log.h"
#include "esp_check.h"
#include "nvs_flash.h"
#include "app_ui_ctrl.h"
#include "audio_player.h"
#include "app_sr.h"
#include "bsp/esp-bsp.h"
#include "bsp_board.h"
#include "app_audio.h"
#include "app_wifi.h"
#include "settings.h"
#include "qwen_realtime.h"

static char *TAG = "app_main";
static sys_param_t *sys_param = NULL;
static bool qwen_audio_ready = false;
static QueueHandle_t qwen_audio_queue = NULL;
static TimerHandle_t qwen_response_timer = NULL;
static volatile bool conversation_exit_requested = false;
static volatile bool qwen_conversation_active = false;
static volatile bool qwen_response_in_progress = false;
static volatile bool qwen_playback_aborted = false;

typedef struct {
    uint8_t *data;
    size_t length;
} qwen_audio_chunk_t;

#define QWEN_AUDIO_QUEUE_DEPTH 768
#define QWEN_AUDIO_PREBUFFER_CHUNKS 10
#define QWEN_RESPONSE_TIMEOUT_MS (360 * 1000)
#define QWEN_I2S_WRITE_TIMEOUT_MS 5000

static void qwen_response_watchdog_stop(void)
{
    if (qwen_response_timer) {
        xTimerStop(qwen_response_timer, 0);
    }
}

static void qwen_response_watchdog_start(void)
{
    qwen_response_in_progress = true;
    if (qwen_response_timer) {
        xTimerReset(qwen_response_timer, 0);
    }
}

static void qwen_audio_queue_clear(void)
{
    qwen_audio_chunk_t queued;
    while (qwen_audio_queue && xQueueReceive(qwen_audio_queue, &queued, 0) == pdTRUE) {
        free(queued.data);
    }
}

static void restore_conversation_to_standby(const char *reason, bool cancel_response)
{
    qwen_response_in_progress = false;
    qwen_conversation_active = false;
    qwen_playback_aborted = true;
    qwen_audio_ready = false;
    qwen_response_watchdog_stop();

    if (cancel_response && qwen_realtime_is_connected()) {
        esp_err_t err = qwen_realtime_cancel();
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "Failed to cancel active response: %s", esp_err_to_name(err));
        }
    }

    qwen_audio_queue_clear();
    audio_player_stop();
    app_sr_cancel_listening();
    bsp_codec_set_fs(16000, 16, I2S_SLOT_MODE_STEREO);
    bsp_codec_mute_set(false);
    bsp_codec_volume_set(CONFIG_VOLUME_LEVEL, NULL);
    app_sr_set_wakenet_enabled(true);
    ui_ctrl_reply_reset();
    ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, 0);
    ESP_LOGW(TAG, "Conversation restored to standby: %s", reason);
}

static void qwen_response_timeout_task(void *arg)
{
    (void)arg;
    if (qwen_response_in_progress) {
        restore_conversation_to_standby("response timeout", true);
    }
    vTaskDelete(NULL);
}

static void qwen_response_timeout_cb(TimerHandle_t timer)
{
    (void)timer;
    if (qwen_response_in_progress &&
        xTaskCreate(qwen_response_timeout_task, "Qwen timeout", 4 * 1024,
                    NULL, 6, NULL) != pdPASS) {
        ESP_LOGE(TAG, "Unable to create response-timeout recovery task");
    }
}

static void qwen_audio_finish_playback(void)
{
    /* Let the physical speaker/reverb and codec DMA tail decay before opening
     * the hands-free follow-up microphone. This prevents the answer itself
     * from becoming a phantom second user turn. */
    vTaskDelay(pdMS_TO_TICKS(220));
    if (qwen_playback_aborted) {
        return;
    }
    ui_ctrl_reply_set_audio_end_flag(true);
    bsp_codec_set_fs(16000, 16, I2S_SLOT_MODE_STEREO);
    bsp_codec_mute_set(false);
    bsp_codec_volume_set(CONFIG_VOLUME_LEVEL, NULL);
    qwen_audio_ready = false;
    qwen_response_in_progress = false;

    /* Keep the conversation open after every answer. Thirty seconds gives a
     * user time to react to a tool result without repeating Hi ESP, while the
     * existing playback-tail gate still prevents self-triggering. */
    app_sr_start_followup(30000);
    ESP_LOGI(TAG, "Qwen audio complete; follow-up listening active for 30 seconds");
}

static void qwen_audio_play_task(void *arg)
{
    (void)arg;
    qwen_audio_chunk_t chunk;
    bool buffering = true;

    while (true) {
        if (xQueueReceive(qwen_audio_queue, &chunk, portMAX_DELAY) != pdTRUE) {
            continue;
        }

        /* A zero-length item marks response.done. FIFO ordering guarantees
         * that every preceding PCM chunk has already been played. */
        if (!chunk.data || !chunk.length) {
            buffering = true;
            qwen_audio_finish_playback();
            continue;
        }

        if (buffering) {
            /* Build a small jitter cushion. This adds only a few hundred ms,
             * but prevents WebSocket scheduling gaps from reaching I2S. */
            for (int i = 0; i < 40 &&
                    uxQueueMessagesWaiting(qwen_audio_queue) < QWEN_AUDIO_PREBUFFER_CHUNKS; ++i) {
                vTaskDelay(pdMS_TO_TICKS(20));
            }
            buffering = false;
        }

        size_t written = 0;
        esp_err_t err = bsp_i2s_write(chunk.data, chunk.length, &written,
                                      pdMS_TO_TICKS(QWEN_I2S_WRITE_TIMEOUT_MS));
        if (err != ESP_OK || written != chunk.length) {
            ESP_LOGE(TAG, "Qwen audio write failed: %s (%u/%u bytes)",
                     esp_err_to_name(err), (unsigned)written, (unsigned)chunk.length);
        }
        free(chunk.data);
    }
}

static esp_err_t qwen_audio_output_init(void)
{
    if (qwen_audio_queue) {
        return ESP_OK;
    }
    qwen_audio_queue = xQueueCreate(QWEN_AUDIO_QUEUE_DEPTH, sizeof(qwen_audio_chunk_t));
    if (!qwen_audio_queue) {
        return ESP_ERR_NO_MEM;
    }
    qwen_response_timer = xTimerCreate("Qwen response timeout",
                                      pdMS_TO_TICKS(QWEN_RESPONSE_TIMEOUT_MS),
                                      pdFALSE, NULL, qwen_response_timeout_cb);
    if (!qwen_response_timer) {
        vQueueDelete(qwen_audio_queue);
        qwen_audio_queue = NULL;
        return ESP_ERR_NO_MEM;
    }
    BaseType_t created = xTaskCreatePinnedToCore(qwen_audio_play_task, "Qwen audio",
                                                5 * 1024, NULL, 6, NULL, 1);
    if (created != pdPASS) {
        xTimerDelete(qwen_response_timer, 0);
        qwen_response_timer = NULL;
        vQueueDelete(qwen_audio_queue);
        qwen_audio_queue = NULL;
        return ESP_ERR_NO_MEM;
    }
    return ESP_OK;
}

static void wake_standby_start_task(void *arg)
{
    (void)arg;
    while (WIFI_STATUS_CONNECTED_OK != wifi_connected_already()) {
        vTaskDelay(pdMS_TO_TICKS(250));
    }
    vTaskDelay(pdMS_TO_TICKS(300));
    ui_ctrl_guide_jump();
    ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, 0);
    ESP_LOGI(TAG, "Wi-Fi ready; factory WakeNet standby active: Hi ESP");
    vTaskDelete(NULL);
}

/* program flow. This function is called in app_audio.c */
static void qwen_state(qwen_realtime_state_t state, int detail)
{
    if (state == QWEN_REALTIME_RESPONDING) {
        if (conversation_exit_requested) {
            qwen_realtime_cancel();
            return;
        }
        /* Qwen streams 24 kHz mono PCM. Configure the codec once for the
         * whole response instead of reopening it for every audio delta. */
        audio_player_stop();
        app_sr_set_wakenet_enabled(false);
        qwen_playback_aborted = false;
        qwen_response_watchdog_start();
        /* Never leave the previous turn visible while the new answer is
         * generated. The NAS sends the current answer text before TTS audio. */
        ui_ctrl_label_show_text(UI_CTRL_LABEL_REPLY_CONTENT, "正在生成回答…");
        esp_err_t err = bsp_codec_set_fs(24000, 16, I2S_SLOT_MODE_MONO);
        if (err == ESP_OK) {
            bsp_codec_mute_set(false);
            bsp_codec_volume_set(CONFIG_VOLUME_LEVEL, NULL);
            vTaskDelay(pdMS_TO_TICKS(50));
            qwen_audio_ready = true;
            ui_ctrl_reply_set_audio_start_flag(true);
            ESP_LOGI(TAG, "Qwen audio playback ready: 24 kHz mono");
        } else {
            ESP_LOGE(TAG, "Failed to prepare Qwen audio: %s", esp_err_to_name(err));
            restore_conversation_to_standby("audio codec setup failed", true);
            return;
        }
        ui_ctrl_show_panel(UI_CTRL_PANEL_REPLY, 0);
    } else if (state == QWEN_REALTIME_CONNECTED && qwen_audio_ready) {
        qwen_response_watchdog_stop();
        qwen_audio_chunk_t end = { 0 };
        if (xQueueSend(qwen_audio_queue, &end, pdMS_TO_TICKS(5000)) != pdTRUE) {
            ESP_LOGE(TAG, "Timed out enqueueing Qwen audio completion marker");
            restore_conversation_to_standby("audio completion queue timeout", false);
        }
    } else if (state == QWEN_REALTIME_ERROR) {
        ESP_LOGE(TAG, "Qwen realtime error: %d", detail);
        restore_conversation_to_standby("realtime error", false);
    } else if (state == QWEN_REALTIME_DISCONNECTED) {
        ESP_LOGW(TAG, "Qwen realtime disconnected");
        if (qwen_conversation_active) {
            restore_conversation_to_standby("realtime disconnected", false);
        }
    }
}

static void exit_conversation_to_standby(void)
{
    conversation_exit_requested = true;
    restore_conversation_to_standby("user requested exit", true);
    ESP_LOGI(TAG, "Exit phrase detected; conversation closed, Hi ESP standby restored");
}

static void ui_exit_conversation_task(void *arg)
{
    (void)arg;
    exit_conversation_to_standby();
    vTaskDelete(NULL);
}

static void ui_exit_conversation(void)
{
    if (conversation_exit_requested) {
        return;
    }
    conversation_exit_requested = true;
    if (xTaskCreate(ui_exit_conversation_task, "Exit conversation",
                    4 * 1024, NULL, 6, NULL) != pdPASS) {
        conversation_exit_requested = false;
        ESP_LOGE(TAG, "Unable to create conversation-exit task");
    }
}

static void qwen_user_text(const char *text, bool final)
{
    /* LVGL updates run synchronously. Updating it for every transcript delta
     * stalls the WebSocket event task and starves audio reception. */
    if (final) {
        if (strstr(text, "退下吧")) {
            exit_conversation_to_standby();
            return;
        }
        ui_ctrl_label_show_text(UI_CTRL_LABEL_REPLY_QUESTION, text);
    }
}

static void qwen_assistant_text(const char *text, bool final)
{
    /* The NAS emits a replace-style transcript delta before it starts TTS, so
     * the display follows the answer being spoken instead of lagging a turn.
     * The final event remains an idempotent last update. */
    if ((final || (text && text[0])) && !conversation_exit_requested) {
        ui_ctrl_label_show_text(UI_CTRL_LABEL_REPLY_CONTENT, text);
    }
}

static void qwen_audio(const uint8_t *pcm, size_t length)
{
    if (!qwen_audio_ready) {
        ESP_LOGW(TAG, "Dropping Qwen audio before codec is ready");
        return;
    }
    qwen_audio_chunk_t chunk = {
        .data = heap_caps_malloc(length, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT),
        .length = length,
    };
    if (!chunk.data) {
        ESP_LOGE(TAG, "No memory for Qwen audio chunk");
        return;
    }
    memcpy(chunk.data, pcm, length);
    if (xQueueSend(qwen_audio_queue, &chunk, pdMS_TO_TICKS(2000)) != pdTRUE) {
        ESP_LOGE(TAG, "Qwen audio queue full");
        free(chunk.data);
    }
}

esp_err_t start_agent(uint8_t *audio, int audio_len)
{
    conversation_exit_requested = false;
    qwen_playback_aborted = false;

    /* The Qwen-compatible protocol is the only cloud path. The endpoint is
     * normally the self-hosted NAS Agent, which owns all model credentials. */
    static bool qwen_ready = false;
    if (qwen_ready && !qwen_realtime_is_connected()) {
        ESP_LOGW(TAG, "Qwen session disconnected; rebuilding realtime session");
        qwen_realtime_stop();
        qwen_ready = false;
    }
    if (!qwen_ready) {
        ESP_RETURN_ON_ERROR(qwen_audio_output_init(), TAG, "Failed to initialize Qwen audio output");
        qwen_realtime_callbacks_t callbacks = {
            .on_state = qwen_state,
            .on_user_text = qwen_user_text,
            .on_assistant_text = qwen_assistant_text,
            .on_audio = qwen_audio,
        };
        /* Base_url is now the device's Agent gateway URL. A ws:// or wss://
         * value is used verbatim, so the backend can move from Qwen Cloud to
         * a self-hosted NAS without rebuilding this application. */
        if (qwen_realtime_init(sys_param->url, sys_param->key, &callbacks) == ESP_OK &&
                qwen_realtime_start() == ESP_OK &&
                qwen_realtime_wait_connected(15000) == ESP_OK) {
            qwen_ready = true;
        } else {
            qwen_realtime_stop();
            ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, "AGENT CONFIG ERROR");
            return ESP_ERR_INVALID_STATE;
        }
    }

    /* Stop the local waiting prompt before Qwen takes ownership of I2S. */
    audio_player_stop();
    qwen_conversation_active = true;
    ui_ctrl_show_panel(UI_CTRL_PANEL_GET, 0);
    const size_t pcm_offset = sizeof(wav_header_t);
    if (audio_len > 0) {
        const uint8_t *pcm = audio + pcm_offset;
        // app_audio passes the PCM payload length while the buffer itself
        // starts with a WAV header.
        size_t pcm_len = (size_t)audio_len;
        /* 400 ms per message substantially reduces JSON/WebSocket overhead
         * compared with the original 100 ms upload fragments. */
        const size_t chunk = 12800;
        for (size_t offset = 0; offset < pcm_len; offset += chunk) {
            size_t len = (pcm_len - offset > chunk) ? chunk : pcm_len - offset;
            if (qwen_realtime_append_pcm16k(pcm + offset, len) != ESP_OK) {
                restore_conversation_to_standby("audio upload failed", false);
                return ESP_FAIL;
            }
        }
        esp_err_t commit_err = qwen_realtime_commit();
        if (commit_err == ESP_OK) {
            qwen_response_watchdog_start();
        } else {
            restore_conversation_to_standby("audio commit failed", false);
        }
        return commit_err;
    }
    return ESP_ERR_INVALID_SIZE;
}

/* play audio function */

static void audio_play_finish_cb(void)
{
    ESP_LOGI(TAG, "replay audio end");
    if (ui_ctrl_reply_get_audio_start_flag()) {
        ui_ctrl_reply_set_audio_end_flag(true);
    }
}

void app_main()
{
    //Initialize NVS
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);
    ESP_ERROR_CHECK(settings_read_parameter_from_nvs());
    sys_param = settings_get_parameter();

    bsp_spiffs_mount();
    bsp_i2c_init();

    bsp_display_cfg_t cfg = {
        .lvgl_port_cfg = ESP_LVGL_PORT_INIT_CONFIG(),
        .buffer_size = BSP_LCD_H_RES * CONFIG_BSP_LCD_DRAW_BUF_HEIGHT,
        .double_buffer = 0,
        .flags = {
            .buff_dma = true,
        }
    };
    bsp_display_start_with_config(&cfg);
    bsp_board_init();

    ESP_LOGI(TAG, "Display LVGL demo");
    bsp_display_backlight_on();
    ui_ctrl_init();
    ui_ctrl_set_exit_callback(ui_exit_conversation);
    app_network_start();

    ESP_LOGI(TAG, "speech recognition start");
    app_sr_start(false);
    audio_register_play_finish_cb(audio_play_finish_cb);
    xTaskCreate(wake_standby_start_task, "Wake standby", 3 * 1024, NULL, 4, NULL);

    while (true) {

        ESP_LOGD(TAG, "\tDescription\tInternal\tSPIRAM");
        ESP_LOGD(TAG, "Current Free Memory\t%d\t\t%d",
                 heap_caps_get_free_size(MALLOC_CAP_8BIT | MALLOC_CAP_INTERNAL),
                 heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
        ESP_LOGD(TAG, "Min. Ever Free Size\t%d\t\t%d",
                 heap_caps_get_minimum_free_size(MALLOC_CAP_8BIT | MALLOC_CAP_INTERNAL),
                 heap_caps_get_minimum_free_size(MALLOC_CAP_SPIRAM));
        vTaskDelay(pdMS_TO_TICKS(5 * 1000));
    }
}
