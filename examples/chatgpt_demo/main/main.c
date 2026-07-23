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
#include "esp_system.h"
#include "esp_log.h"
#include "esp_check.h"
#include "nvs_flash.h"
#include "app_ui_ctrl.h"
#include "OpenAI.h"
#include "audio_player.h"
#include "app_sr.h"
#include "bsp/esp-bsp.h"
#include "bsp_board.h"
#include "app_audio.h"
#include "app_wifi.h"
#include "settings.h"
#include "qwen_realtime.h"

#define SCROLL_START_DELAY_S            (1.5)
#define LISTEN_SPEAK_PANEL_DELAY_MS     2000
#define SERVER_ERROR                    "server_error"
#define INVALID_REQUEST_ERROR           "invalid_request_error"
#define SORRY_CANNOT_UNDERSTAND         "Sorry, I can't understand."
#define API_KEY_NOT_VALID               "API Key is not valid"

static char *TAG = "app_main";
static sys_param_t *sys_param = NULL;
static bool qwen_audio_ready = false;
static QueueHandle_t qwen_audio_queue = NULL;
static volatile bool conversation_exit_requested = false;

typedef struct {
    uint8_t *data;
    size_t length;
} qwen_audio_chunk_t;

#define QWEN_AUDIO_QUEUE_DEPTH 64
#define QWEN_AUDIO_PREBUFFER_CHUNKS 10

static void qwen_audio_finish_playback(void)
{
    vTaskDelay(pdMS_TO_TICKS(60));
    ui_ctrl_reply_set_audio_end_flag(true);
    bsp_codec_set_fs(16000, 16, I2S_SLOT_MODE_STEREO);
    bsp_codec_mute_set(false);
    bsp_codec_volume_set(CONFIG_VOLUME_LEVEL, NULL);
    qwen_audio_ready = false;

    /* Keep the conversation open briefly after every answer. The user can
     * ask a follow-up without repeating Hi ESP; silence returns to WakeNet. */
    app_sr_start_followup(15000);
    ESP_LOGI(TAG, "Qwen audio complete; follow-up listening active for 15 seconds");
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
        esp_err_t err = bsp_i2s_write(chunk.data, chunk.length, &written, portMAX_DELAY);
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
    BaseType_t created = xTaskCreatePinnedToCore(qwen_audio_play_task, "Qwen audio",
                                                5 * 1024, NULL, 6, NULL, 1);
    return created == pdPASS ? ESP_OK : ESP_ERR_NO_MEM;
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
        }
        ui_ctrl_show_panel(UI_CTRL_PANEL_REPLY, 0);
    } else if (state == QWEN_REALTIME_CONNECTED && qwen_audio_ready) {
        qwen_audio_chunk_t end = { 0 };
        xQueueSend(qwen_audio_queue, &end, portMAX_DELAY);
    } else if (state == QWEN_REALTIME_ERROR) {
        ESP_LOGE(TAG, "Qwen realtime error: %d", detail);
        app_sr_set_wakenet_enabled(true);
        ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, "QWEN CONNECTION ERROR");
        ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, 3000);
    }
}

static void exit_conversation_to_standby(void)
{
    conversation_exit_requested = true;
    qwen_realtime_cancel();
    qwen_audio_ready = false;

    /* Discard response audio that may have raced with the final transcript. */
    qwen_audio_chunk_t queued;
    while (qwen_audio_queue && xQueueReceive(qwen_audio_queue, &queued, 0) == pdTRUE) {
        free(queued.data);
    }

    audio_player_stop();
    bsp_codec_set_fs(16000, 16, I2S_SLOT_MODE_STEREO);
    bsp_codec_mute_set(false);
    bsp_codec_volume_set(CONFIG_VOLUME_LEVEL, NULL);
    app_sr_set_wakenet_enabled(true);
    ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, 0);
    ESP_LOGI(TAG, "Exit phrase detected; conversation closed, Hi ESP standby restored");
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
    if (final) {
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

esp_err_t start_openai(uint8_t *audio, int audio_len)
{
    esp_err_t ret = ESP_OK;
    static OpenAI_t *openai = NULL;
    static OpenAI_AudioTranscription_t *audioTranscription = NULL;
    static OpenAI_ChatCompletion_t *chatCompletion = NULL;
    static OpenAI_AudioSpeech_t *audioSpeech = NULL;

    OpenAI_SpeechResponse_t *speechresult = NULL;
    OpenAI_StringResponse_t *result = NULL;
    FILE *fp = NULL;

    conversation_exit_requested = false;

    /* Qwen Omni Realtime path. The legacy OpenAI implementation remains
     * below as a fallback while the new streaming path is exercised. */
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
        const char *ws_url = "wss://llm-e2ls1k6bylm3rfpc.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model=qwen3.5-omni-plus-realtime";
        if (qwen_realtime_init(ws_url, sys_param->key, &callbacks) == ESP_OK &&
                qwen_realtime_start() == ESP_OK &&
                qwen_realtime_wait_connected(15000) == ESP_OK) {
            qwen_ready = true;
        } else {
            qwen_realtime_stop();
            ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, "QWEN CONFIG ERROR");
            return ESP_ERR_INVALID_STATE;
        }
    }

    /* Stop the local waiting prompt before Qwen takes ownership of I2S. */
    audio_player_stop();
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
                ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, "QWEN SEND ERROR");
                return ESP_FAIL;
            }
        }
        return qwen_realtime_commit();
    }
    return ESP_ERR_INVALID_SIZE;

    if (openai == NULL) {
        openai = OpenAICreate(sys_param->key);
        ESP_RETURN_ON_FALSE(NULL != openai, ESP_ERR_INVALID_ARG, TAG, "OpenAICreate faield");

        OpenAIChangeBaseURL(openai, sys_param->url);

        audioTranscription = openai->audioTranscriptionCreate(openai);
        chatCompletion = openai->chatCreate(openai);
        audioSpeech = openai->audioSpeechCreate(openai);

        audioTranscription->setResponseFormat(audioTranscription, OPENAI_AUDIO_RESPONSE_FORMAT_JSON);
        audioTranscription->setLanguage(audioTranscription, "en");
        audioTranscription->setTemperature(audioTranscription, 0.2);

        chatCompletion->setModel(chatCompletion, "gpt-3.5-turbo");
        chatCompletion->setSystem(chatCompletion, "user");
        chatCompletion->setMaxTokens(chatCompletion, CONFIG_MAX_TOKEN);
        chatCompletion->setTemperature(chatCompletion, 0.2);
        chatCompletion->setStop(chatCompletion, "\r");
        chatCompletion->setPresencePenalty(chatCompletion, 0);
        chatCompletion->setFrequencyPenalty(chatCompletion, 0);
        chatCompletion->setUser(chatCompletion, "OpenAI-ESP32");

        audioSpeech->setModel(audioSpeech, "tts-1");
        audioSpeech->setVoice(audioSpeech, "nova");
        audioSpeech->setResponseFormat(audioSpeech, OPENAI_AUDIO_OUTPUT_FORMAT_MP3);
        audioSpeech->setSpeed(audioSpeech, 1.0);
    }

    ui_ctrl_show_panel(UI_CTRL_PANEL_GET, 0);

    // OpenAI Audio Transcription
    char *text = audioTranscription->file(audioTranscription, (uint8_t *)audio, audio_len, OPENAI_AUDIO_INPUT_FORMAT_WAV);

    if (NULL == text) {
        ret = ESP_ERR_INVALID_RESPONSE;
        ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, INVALID_REQUEST_ERROR);
        ESP_GOTO_ON_ERROR(ret, err, TAG, "[audioTranscription]: invalid url");
    }

    if (strstr(text, "\"code\": ")) {
        ret = ESP_ERR_INVALID_RESPONSE;
        ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, text);
        ESP_GOTO_ON_ERROR(ret, err, TAG, "[audioTranscription]: invalid response");
    }

    if (strcmp(text, INVALID_REQUEST_ERROR) == 0 || strcmp(text, SERVER_ERROR) == 0) {
        ret = ESP_ERR_INVALID_RESPONSE;
        ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, SORRY_CANNOT_UNDERSTAND);
        ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, LISTEN_SPEAK_PANEL_DELAY_MS);
        ESP_GOTO_ON_ERROR(ret, err, TAG, "[audioTranscription]: invalid response");
    }

    // UI listen success
    ui_ctrl_label_show_text(UI_CTRL_LABEL_REPLY_QUESTION, text);
    ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, text);

    // OpenAI Chat Completion
    result = chatCompletion->message(chatCompletion, text, false);
    if (NULL == result) {
        ret = ESP_ERR_INVALID_RESPONSE;
        ESP_GOTO_ON_ERROR(ret, err, TAG, "[chatCompletion]: invalid response");
    }

    char *response = result->getData(result, 0);

    if (response != NULL && (strcmp(response, INVALID_REQUEST_ERROR) == 0 || strcmp(response, SERVER_ERROR) == 0)) {
        // UI listen fail
        ret = ESP_ERR_INVALID_RESPONSE;
        ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, SORRY_CANNOT_UNDERSTAND);
        ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, LISTEN_SPEAK_PANEL_DELAY_MS);
        ESP_GOTO_ON_ERROR(ret, err, TAG, "[chatCompletion]: invalid response");
    }

    // UI listen success
    ui_ctrl_label_show_text(UI_CTRL_LABEL_REPLY_QUESTION, text);
    ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, response);

    if (strcmp(response, INVALID_REQUEST_ERROR) == 0) {
        ret = ESP_ERR_INVALID_RESPONSE;
        ui_ctrl_label_show_text(UI_CTRL_LABEL_LISTEN_SPEAK, SORRY_CANNOT_UNDERSTAND);
        ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, LISTEN_SPEAK_PANEL_DELAY_MS);
        ESP_GOTO_ON_ERROR(ret, err, TAG, "[chatCompletion]: invalid response");
    }

    ui_ctrl_label_show_text(UI_CTRL_LABEL_REPLY_CONTENT, response);
    ui_ctrl_show_panel(UI_CTRL_PANEL_REPLY, 0);

    // OpenAI Speech Response
    speechresult = audioSpeech->speech(audioSpeech, response);
    if (NULL == speechresult) {
        ret = ESP_ERR_INVALID_RESPONSE;
        ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, 5 * LISTEN_SPEAK_PANEL_DELAY_MS);
        fp = fopen("/spiffs/tts_failed.mp3", "r");
        if (fp) {
            audio_player_play(fp);
        }
        ESP_GOTO_ON_ERROR(ret, err, TAG, "[audioSpeech]: invalid response");
    }

    uint32_t dataLength = speechresult->getLen(speechresult);
    char *speechptr = speechresult->getData(speechresult);
    esp_err_t status = ESP_FAIL;
    fp = fmemopen((void *)speechptr, dataLength, "rb");
    if (fp) {
        status = audio_player_play(fp);
    }

    if (status != ESP_OK) {
        ESP_LOGE(TAG, "Error creating ChatGPT request: %s\n", esp_err_to_name(status));
        // UI reply audio fail
        ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, 0);
    } else {
        // Wait a moment before starting to scroll the reply content
        vTaskDelay(pdMS_TO_TICKS(SCROLL_START_DELAY_S * 1000));
        ui_ctrl_reply_set_audio_start_flag(true);
    }

err:
    // Clearing resources
    if (speechresult) {
        speechresult->deleteResponse (speechresult);
    }

    if (result) {
        result->deleteResponse (result);
    }

    if (text) {
        free(text);
    }
    return ret;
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
