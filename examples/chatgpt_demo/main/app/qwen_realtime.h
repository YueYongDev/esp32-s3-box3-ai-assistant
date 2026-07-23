#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

typedef enum {
    QWEN_REALTIME_DISCONNECTED,
    QWEN_REALTIME_CONNECTING,
    QWEN_REALTIME_CONNECTED,
    QWEN_REALTIME_LISTENING,
    QWEN_REALTIME_RESPONDING,
    QWEN_REALTIME_ERROR,
} qwen_realtime_state_t;

typedef struct {
    void (*on_state)(qwen_realtime_state_t state, int detail);
    void (*on_user_text)(const char *text, bool final);
    void (*on_assistant_text)(const char *text, bool final);
    void (*on_audio)(const uint8_t *pcm24k_mono, size_t length);
} qwen_realtime_callbacks_t;

esp_err_t qwen_realtime_init(const char *compatible_base_url,
                             const char *api_key,
                             const qwen_realtime_callbacks_t *callbacks);
esp_err_t qwen_realtime_start(void);
esp_err_t qwen_realtime_wait_connected(uint32_t timeout_ms);
bool qwen_realtime_is_connected(void);
esp_err_t qwen_realtime_append_pcm16k(const uint8_t *pcm, size_t length);
esp_err_t qwen_realtime_commit(void);
esp_err_t qwen_realtime_cancel(void);
esp_err_t qwen_realtime_stop(void);
