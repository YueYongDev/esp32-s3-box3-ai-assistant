/*
 * SPDX-FileCopyrightText: 2015-2025 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: Unlicense OR CC0-1.0
 */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_task_wdt.h"
#include "esp_check.h"
#include "esp_err.h"
#include "esp_log.h"
#include "app_sr.h"
#include "esp_mn_speech_commands.h"
#include "esp_process_sdkconfig.h"
#include "esp_afe_sr_models.h"
#include "esp_mn_models.h"
#include "esp_mn_speech_commands.h"
#include "esp_wn_iface.h"
#include "esp_wn_models.h"
#include "esp_afe_sr_iface.h"
#include "esp_mn_iface.h"
#include "model_path.h"
#include "bsp_board.h"
#include "app_audio.h"
#include "app_wifi.h"

static const char *TAG = "app_sr";

static esp_afe_sr_iface_t *afe_handle = NULL;
static srmodel_list_t *models = NULL;
static bool manul_detect_flag = false;
static volatile bool custom_wake_enabled = false;
static volatile TickType_t followup_timeout_ticks = 0;
static volatile bool cancel_listening_requested = false;

/* The AFE emits roughly 30 ms frames. Waiting for 100 silent frames made
 * every turn feel several seconds late. 26 frames keeps enough tail audio
 * for natural Mandarin while committing in about 0.8 seconds. */
#define VAD_END_SILENCE_FRAMES 26

/* Follow-up mode starts while the room may still contain a short speaker
 * echo, codec switching noise, or an isolated VAD glitch. Do not promote one
 * 32 ms AFE frame into a user turn; require about 190 ms of continuous speech
 * first. The already-buffered leading frames are retained once confirmed. */
#define FOLLOWUP_SPEECH_CONFIRM_FRAMES 6

sr_data_t *g_sr_data = NULL;

#define I2S_CHANNEL_NUM      2

extern bool record_flag;
extern uint32_t record_total_len;

static void audio_feed_task(void *arg)
{
    ESP_LOGI(TAG, "Feed Task");
    size_t bytes_read = 0;
    esp_afe_sr_data_t *afe_data = (esp_afe_sr_data_t *) arg;
    int audio_chunksize = afe_handle->get_feed_chunksize(afe_data);
    int feed_channel = 3;
    ESP_LOGI(TAG, "audio_chunksize=%d, feed_channel=%d", audio_chunksize, feed_channel);

    /* Allocate audio buffer and check for result */
    int16_t *audio_buffer = heap_caps_malloc(audio_chunksize * sizeof(int16_t) * feed_channel, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    assert(audio_buffer);
    g_sr_data->afe_in_buffer = audio_buffer;

    while (true) {
        if (g_sr_data->event_group && xEventGroupGetBits(g_sr_data->event_group)) {
            xEventGroupSetBits(g_sr_data->event_group, FEED_DELETED);
            vTaskDelete(NULL);
        }

        /* Read audio data from I2S bus */
        bsp_i2s_read((char *)audio_buffer, audio_chunksize * I2S_CHANNEL_NUM * sizeof(int16_t), &bytes_read, portMAX_DELAY);

        /* Channel Adjust */
        for (int  i = audio_chunksize - 1; i >= 0; i--) {
            audio_buffer[i * 3 + 2] = 0;
            audio_buffer[i * 3 + 1] = audio_buffer[i * 2 + 1];
            audio_buffer[i * 3 + 0] = audio_buffer[i * 2 + 0];
        }

        /* Checking if WIFI is connected */
        if (WIFI_STATUS_CONNECTED_OK == wifi_connected_already()) {

            /* Feed samples of an audio stream to the AFE_SR */
            afe_handle->feed(afe_data, audio_buffer);
        }
        /* Recording uses the AFE output in audio_detect_task. Saving a fixed
         * raw microphone channel here can be nearly silent when WakeNet has
         * selected the other physical microphone. */
    }
}

static void audio_detect_task(void *arg)
{
    ESP_LOGI(TAG, "Detection task");
    static afe_vad_state_t local_state;
    static uint8_t frame_keep = 0;

    bool detect_flag = false;
    bool speech_started = false;
    bool followup_mode = false;
    uint8_t speech_confirm_frames = 0;
    bool wait_for_question = false;
    TickType_t no_speech_deadline = 0;
    esp_afe_sr_data_t *afe_data = arg;

    while (true) {
        if (NEED_DELETE && xEventGroupGetBits(g_sr_data->event_group)) {
            xEventGroupSetBits(g_sr_data->event_group, DETECT_DELETED);
            vTaskDelete(g_sr_data->handle_task);
            vTaskDelete(NULL);
        }
        afe_fetch_result_t *res = afe_handle->fetch(afe_data);
        if (!res || res->ret_value == ESP_FAIL) {
            continue;
        }
        /* res->data is the single-channel, selected and enhanced AFE signal
         * that WakeNet/VAD actually heard. Use it for cloud transcription. */
        audio_record_save_afe(res->data, (size_t)res->data_size);

        if (cancel_listening_requested) {
            cancel_listening_requested = false;
            manul_detect_flag = false;
            followup_timeout_ticks = 0;
            detect_flag = false;
            speech_started = false;
            followup_mode = false;
            speech_confirm_frames = 0;
            wait_for_question = false;
            no_speech_deadline = 0;
            frame_keep = 0;
            g_sr_data->afe_handle->enable_wakenet(afe_data);
            sr_result_t result = {
                .wakenet_mode = WAKENET_NO_DETECT,
                .state = ESP_MN_STATE_TIMEOUT,
                .command_id = -1,
            };
            xQueueSend(g_sr_data->result_que, &result, 0);
            ESP_LOGI(TAG, "Active/follow-up listening cancelled");
            continue;
        }
        /* "嗨，伊森" is implemented with the local Chinese MultiNet grammar.
         * This is a practical on-device trigger while a trained custom
         * WakeNet coefficient is unavailable. Nothing is sent to the cloud. */
        if (!detect_flag && custom_wake_enabled && g_sr_data->multinet && g_sr_data->model_data) {
            esp_mn_state_t wake_state = g_sr_data->multinet->detect(g_sr_data->model_data, res->data);
            if (ESP_MN_STATE_DETECTED == wake_state) {
                esp_mn_results_t *wake_result = g_sr_data->multinet->get_results(g_sr_data->model_data);
                if (wake_result && wake_result->num > 0 &&
                    (wake_result->command_id[0] == 1 || wake_result->command_id[0] == 2)) {
                    ESP_LOGI(TAG, "Custom local wake phrase detected: id=%d (prob=%.3f)",
                             wake_result->command_id[0], wake_result->prob[0]);
                    custom_wake_enabled = false;
                    g_sr_data->multinet->clean(g_sr_data->model_data);
                    detect_flag = true;
                    speech_started = false;
                    followup_mode = false;
                    speech_confirm_frames = 0;
                    wait_for_question = true;
                    frame_keep = 0;
                    sr_result_t result = {
                        .wakenet_mode = WAKENET_DETECTED,
                        .state = ESP_MN_STATE_DETECTING,
                        .command_id = 0,
                    };
                    xQueueSend(g_sr_data->result_que, &result, 0);
                }
            } else if (ESP_MN_STATE_TIMEOUT == wake_state) {
                /* MultiNet command recognition uses a finite recognition
                 * window. Re-arm it continuously while the assistant is in
                 * standby; otherwise it silently stops listening after the
                 * first window expires. */
                g_sr_data->multinet->clean(g_sr_data->model_data);
            }
        }

        if (res->wakeup_state == WAKENET_DETECTED) {
            ESP_LOGI(TAG,  "wakeword detected");
            sr_result_t result = {
                .wakenet_mode = WAKENET_DETECTED,
                .state = ESP_MN_STATE_DETECTING,
                .command_id = 0,
            };
            xQueueSend(g_sr_data->result_que, &result, 0);
        } else if (res->wakeup_state == WAKENET_CHANNEL_VERIFIED || manul_detect_flag) {
            bool manual_start = manul_detect_flag;
            detect_flag = true;
            speech_started = false;
            followup_mode = false;
            speech_confirm_frames = 0;
            /* For a real WakeNet event, discard the spoken "Hi ESP" before
             * recording the user's question. A touch start has no prefix. */
            wait_for_question = !manual_start;
            custom_wake_enabled = false;
            if (manual_start) {
                manul_detect_flag = false;
                TickType_t timeout = followup_timeout_ticks;
                followup_timeout_ticks = 0;
                no_speech_deadline = timeout ? xTaskGetTickCount() + timeout : 0;
                followup_mode = timeout != 0;
                /* A hands-free follow-up starts immediately after speaker
                 * playback. AFE/VAD can still report the playback tail as
                 * speech for several frames. Wait for its first silence and
                 * discard that tail before accepting the user's next turn. */
                if (timeout) {
                    wait_for_question = true;
                }
                sr_result_t result = {
                    .wakenet_mode = WAKENET_DETECTED,
                    .state = ESP_MN_STATE_DETECTING,
                    .command_id = 0,
                };
                xQueueSend(g_sr_data->result_que, &result, 0);
            }
            frame_keep = 0;
            g_sr_data->afe_handle->disable_wakenet(afe_data);
            ESP_LOGI(TAG,  "AFE_FETCH_CHANNEL_VERIFIED, channel index: %d\n", res->trigger_channel_id);
        }

        if (true == detect_flag) {

            /* Wait until the wake phrase itself has ended, then clear it from
             * the recording so Qwen receives only the user's actual request. */
            if (wait_for_question) {
                if (AFE_VAD_SILENCE == res->vad_state) {
                    wait_for_question = false;
                    audio_record_discard_prefix();
                    ESP_LOGI(TAG, "Wake/playback tail released; waiting for question");
                } else if (no_speech_deadline &&
                           (int32_t)(xTaskGetTickCount() - no_speech_deadline) >= 0) {
                    ESP_LOGI(TAG, "Follow-up playback-release window expired");
                    sr_result_t result = {
                        .wakenet_mode = WAKENET_NO_DETECT,
                        .state = ESP_MN_STATE_TIMEOUT,
                        .command_id = -1,
                    };
                    xQueueSend(g_sr_data->result_que, &result, 0);
                    detect_flag = false;
                    followup_mode = false;
                    speech_confirm_frames = 0;
                    wait_for_question = false;
                    no_speech_deadline = 0;
                }
                continue;
            }

            if (!speech_started && AFE_VAD_SPEECH == res->vad_state) {
                if (speech_confirm_frames < UINT8_MAX) {
                    speech_confirm_frames++;
                }
                if (!followup_mode ||
                    speech_confirm_frames >= FOLLOWUP_SPEECH_CONFIRM_FRAMES) {
                    speech_started = true;
                    no_speech_deadline = 0;
                    ESP_LOGI(TAG, "User speech confirmed after %u VAD frames",
                             (unsigned)speech_confirm_frames);
                }
            } else if (!speech_started && speech_confirm_frames > 0) {
                /* A short burst followed by silence is most likely speaker
                 * tail or room noise. Remove it so it cannot later be sent
                 * together with another transient. */
                ESP_LOGI(TAG, "Ignored short follow-up burst (%u VAD frames)",
                         (unsigned)speech_confirm_frames);
                speech_confirm_frames = 0;
                if (followup_mode) {
                    audio_record_discard_prefix();
                }
            }

            /* Do not time out before the user has actually started talking.
             * This lets hands-free listening remain armed indefinitely. */
            if (!speech_started) {
                if (no_speech_deadline &&
                    (int32_t)(xTaskGetTickCount() - no_speech_deadline) >= 0) {
                    ESP_LOGI(TAG, "Follow-up listening window expired");
                    sr_result_t result = {
                        .wakenet_mode = WAKENET_NO_DETECT,
                        .state = ESP_MN_STATE_TIMEOUT,
                        .command_id = -1,
                    };
                    xQueueSend(g_sr_data->result_que, &result, 0);
                    detect_flag = false;
                    followup_mode = false;
                    speech_confirm_frames = 0;
                    no_speech_deadline = 0;
                    continue;
                }
                frame_keep = 0;
                local_state = res->vad_state;
                continue;
            }

            if (local_state != res->vad_state) {
                local_state = res->vad_state;
                frame_keep = 0;
            } else {
                frame_keep++;
            }

            if ((VAD_END_SILENCE_FRAMES == frame_keep) && (AFE_VAD_SILENCE == res->vad_state)) {
                ESP_LOGI(TAG, "End of speech after %d silent VAD frames", VAD_END_SILENCE_FRAMES);
                sr_result_t result = {
                    .wakenet_mode = WAKENET_NO_DETECT,
                    .state = ESP_MN_STATE_TIMEOUT,
                    .command_id = 0,
                };
                xQueueSend(g_sr_data->result_que, &result, 0);
                detect_flag = false;
                speech_started = false;
                followup_mode = false;
                speech_confirm_frames = 0;
                continue;
            }
        }
    }
    /* Task never returns */
    vTaskDelete(NULL);
}

esp_err_t app_sr_set_language(sr_language_t new_lang)
{
    ESP_RETURN_ON_FALSE(NULL != g_sr_data, ESP_ERR_INVALID_STATE, TAG, "SR is not running");

    if (new_lang == g_sr_data->lang) {
        ESP_LOGW(TAG, "nothing to do");
        return ESP_OK;
    } else {
        g_sr_data->lang = new_lang;
    }
    ESP_LOGI(TAG, "Set language %s", SR_LANG_EN == g_sr_data->lang ? "EN" : "CN");
    if (g_sr_data->model_data) {
        g_sr_data->multinet->destroy(g_sr_data->model_data);
    }
    char *wn_name = esp_srmodel_filter(models, ESP_WN_PREFIX, "");
    ESP_LOGI(TAG, "load wakenet:%s", wn_name);
    g_sr_data->afe_handle->set_wakenet(g_sr_data->afe_data, wn_name);
    return ESP_OK;
}

esp_err_t app_sr_start(bool record_en)
{
    esp_err_t ret = ESP_OK;
    ESP_RETURN_ON_FALSE(NULL == g_sr_data, ESP_ERR_INVALID_STATE, TAG, "SR already running");

    g_sr_data = heap_caps_calloc(1, sizeof(sr_data_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    ESP_RETURN_ON_FALSE(NULL != g_sr_data, ESP_ERR_NO_MEM, TAG, "Failed create sr data");

    g_sr_data->result_que = xQueueCreate(3, sizeof(sr_result_t));
    ESP_GOTO_ON_FALSE(NULL != g_sr_data->result_que, ESP_ERR_NO_MEM, err, TAG, "Failed create result queue");

    g_sr_data->event_group = xEventGroupCreate();
    ESP_GOTO_ON_FALSE(NULL != g_sr_data->event_group, ESP_ERR_NO_MEM, err, TAG, "Failed create event_group");

    BaseType_t ret_val;
    models = esp_srmodel_init("model");
    afe_handle = (esp_afe_sr_iface_t *)&ESP_AFE_SR_HANDLE;
    afe_config_t afe_config = AFE_CONFIG_DEFAULT();

    afe_config.wakenet_model_name = esp_srmodel_filter(models, ESP_WN_PREFIX, NULL);
    afe_config.aec_init = false;

    esp_afe_sr_data_t *afe_data = afe_handle->create_from_config(&afe_config);
    g_sr_data->afe_handle = afe_handle;
    g_sr_data->afe_data = afe_data;

    g_sr_data->lang = SR_LANG_MAX;
    ret = app_sr_set_language(SR_LANG_CN);
    ESP_GOTO_ON_FALSE(ESP_OK == ret, ESP_FAIL, err, TAG,  "Failed to set language");

    /* Use Espressif's factory-trained WakeNet coefficient. Unlike the custom
     * MultiNet experiment, this path is purpose-built for always-on wake-word
     * detection and is the same mechanism used by the original firmware. */
    custom_wake_enabled = false;
    afe_handle->enable_wakenet(afe_data);
    ESP_LOGI(TAG, "Factory WakeNet ready: Hi ESP");

    ret_val = xTaskCreatePinnedToCore(&audio_feed_task, "Feed Task", 8 * 1024, (void *)afe_data, 5, &g_sr_data->feed_task, 0);
    ESP_GOTO_ON_FALSE(pdPASS == ret_val, ESP_FAIL, err, TAG,  "Failed create audio feed task");

    ret_val = xTaskCreatePinnedToCore(&audio_detect_task, "Detect Task", 10 * 1024, (void *)afe_data, 5, &g_sr_data->detect_task, 1);
    ESP_GOTO_ON_FALSE(pdPASS == ret_val, ESP_FAIL, err, TAG,  "Failed create audio detect task");

    ret_val = xTaskCreatePinnedToCore(&sr_handler_task, "SR Handler Task", 8 * 1024, NULL, 5, &g_sr_data->handle_task, 0);
    ESP_GOTO_ON_FALSE(pdPASS == ret_val, ESP_FAIL, err, TAG,  "Failed create audio handler task");

    audio_record_init();

    return ESP_OK;
err:
    app_sr_stop();
    return ret;
}

esp_err_t app_sr_stop(void)
{
    ESP_RETURN_ON_FALSE(NULL != g_sr_data, ESP_ERR_INVALID_STATE, TAG, "SR is not running");
    xEventGroupSetBits(g_sr_data->event_group, NEED_DELETE);
    xEventGroupWaitBits(g_sr_data->event_group, NEED_DELETE | FEED_DELETED | DETECT_DELETED | HANDLE_DELETED, 1, 1, portMAX_DELAY);

    if (g_sr_data->result_que) {
        vQueueDelete(g_sr_data->result_que);
        g_sr_data->result_que = NULL;
    }

    if (g_sr_data->event_group) {
        vEventGroupDelete(g_sr_data->event_group);
        g_sr_data->event_group = NULL;
    }

    if (g_sr_data->fp) {
        fclose(g_sr_data->fp);
        g_sr_data->fp = NULL;
    }

    if (g_sr_data->model_data) {
        g_sr_data->multinet->destroy(g_sr_data->model_data);
    }

    if (g_sr_data->afe_data) {
        g_sr_data->afe_handle->destroy(g_sr_data->afe_data);
    }

    if (g_sr_data->afe_in_buffer) {
        heap_caps_free(g_sr_data->afe_in_buffer);
    }

    if (g_sr_data->afe_out_buffer) {
        heap_caps_free(g_sr_data->afe_out_buffer);
    }

    heap_caps_free(g_sr_data);
    g_sr_data = NULL;
    return ESP_OK;
}

esp_err_t app_sr_get_result(sr_result_t *result, TickType_t xTicksToWait)
{
    ESP_RETURN_ON_FALSE(NULL != g_sr_data, ESP_ERR_INVALID_STATE, TAG, "SR is not running");
    xQueueReceive(g_sr_data->result_que, result, xTicksToWait);
    return ESP_OK;
}

esp_err_t app_sr_start_once(void)
{
    ESP_RETURN_ON_FALSE(NULL != g_sr_data, ESP_ERR_INVALID_STATE, TAG, "SR is not running");
    followup_timeout_ticks = 0;
    manul_detect_flag = true;
    return ESP_OK;
}

esp_err_t app_sr_start_followup(uint32_t timeout_ms)
{
    ESP_RETURN_ON_FALSE(NULL != g_sr_data, ESP_ERR_INVALID_STATE, TAG, "SR is not running");
    followup_timeout_ticks = pdMS_TO_TICKS(timeout_ms);
    manul_detect_flag = true;
    return ESP_OK;
}

esp_err_t app_sr_cancel_listening(void)
{
    ESP_RETURN_ON_FALSE(NULL != g_sr_data, ESP_ERR_INVALID_STATE, TAG, "SR is not running");
    cancel_listening_requested = true;
    return ESP_OK;
}

esp_err_t app_sr_set_wakenet_enabled(bool enabled)
{
    ESP_RETURN_ON_FALSE(NULL != g_sr_data && NULL != g_sr_data->afe_data,
                        ESP_ERR_INVALID_STATE, TAG, "SR is not running");
    custom_wake_enabled = false;
    if (enabled) {
        g_sr_data->afe_handle->enable_wakenet(g_sr_data->afe_data);
    } else {
        g_sr_data->afe_handle->disable_wakenet(g_sr_data->afe_data);
    }
    ESP_LOGI(TAG, "Factory Hi ESP WakeNet %s", enabled ? "enabled" : "disabled");
    return ESP_OK;
}

esp_err_t app_sr_set_wake_sensitivity(int level)
{
    ESP_RETURN_ON_FALSE(NULL != g_sr_data, ESP_ERR_INVALID_STATE, TAG, "SR is not running");
    ESP_LOGI(TAG, "Hi ESP uses the factory-trained WakeNet threshold (UI level %d ignored)", level);
    return ESP_OK;
}
