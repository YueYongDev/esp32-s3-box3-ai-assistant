/*
 * SPDX-FileCopyrightText: 2023 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: CC0-1.0
 */

#include "esp_log.h"

#include "app_ui_ctrl.h"
#include "app_sr.h"
#include "app_wifi.h"
#include "bsp/esp-bsp.h"
#include "bsp_board.h"

#include "ui_helpers.h"
#include "ui.h"

#define LABEL_WIFI_TEXT                 "正在连接无线网络\n"
#define LABEL_NOT_WIFI_TEXT             "无线网络连接失败\n"
#define LABEL_WIFI_DOT_COUNT_MAX        (10)
#define WIFI_CHECK_TIMER_INTERVAL_S     (1)
#define REPLY_SCROLL_TIMER_INTERVAL_MS  (1000)
#define REPLY_SCROLL_SPEED              (1)

static char *TAG = "ui_ctrl";

static ui_ctrl_panel_t current_panel = UI_CTRL_PANEL_SLEEP;
static lv_timer_t *scroll_timer_handle = NULL;
static bool reply_audio_start = false;
static bool reply_audio_end = false;
static bool reply_content_get = false;
static uint16_t content_height = 0;
static lv_obj_t *control_button = NULL;
static lv_obj_t *control_screen = NULL;
static ui_ctrl_exit_callback_t exit_callback = NULL;

static void set_chinese_font(lv_obj_t *obj, lv_color_t color)
{
    lv_obj_set_style_text_font(obj, &ui_font_KaiTiCN20, 0);
    lv_obj_set_style_text_color(obj, color, 0);
}

static void assistant_add_header(lv_obj_t *parent, const char *status)
{
    lv_obj_t *dot = lv_obj_create(parent);
    lv_obj_set_size(dot, 8, 8);
    lv_obj_set_pos(dot, 15, 16);
    lv_obj_set_style_radius(dot, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(dot, lv_color_hex(0x54F4C7), 0);
    lv_obj_set_style_bg_opa(dot, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(dot, 0, 0);
    lv_obj_add_flag(dot, LV_OBJ_FLAG_EVENT_BUBBLE);

    lv_obj_t *pill = lv_obj_create(parent);
    lv_obj_set_size(pill, 82, 28);
    lv_obj_align(pill, LV_ALIGN_TOP_LEFT, 28, 7);
    lv_obj_set_style_radius(pill, 12, 0);
    lv_obj_set_style_bg_color(pill, lv_color_hex(0x131D33), 0);
    lv_obj_set_style_bg_opa(pill, LV_OPA_COVER, 0);
    lv_obj_set_style_border_color(pill, lv_color_hex(0x293754), 0);
    lv_obj_set_style_border_width(pill, 0, 0);
    lv_obj_set_style_pad_all(pill, 0, 0);
    lv_obj_add_flag(pill, LV_OBJ_FLAG_EVENT_BUBBLE);
    lv_obj_t *pill_text = lv_label_create(pill);
    lv_label_set_text(pill_text, status);
    lv_obj_center(pill_text);
    set_chinese_font(pill_text, lv_color_hex(0xA9B7D2));
    lv_obj_add_flag(pill_text, LV_OBJ_FLAG_EVENT_BUBBLE);
}

static void assistant_add_orb(lv_obj_t *parent, lv_color_t color,
                              const char *title, const char *subtitle)
{
    lv_obj_t *halo = lv_obj_create(parent);
    lv_obj_set_size(halo, 105, 105);
    lv_obj_align(halo, LV_ALIGN_TOP_MID, 0, 38);
    lv_obj_set_style_radius(halo, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(halo, color, 0);
    lv_obj_set_style_bg_opa(halo, 25, 0);
    lv_obj_set_style_border_width(halo, 1, 0);
    lv_obj_set_style_border_color(halo, color, 0);
    lv_obj_set_style_border_opa(halo, 80, 0);
    lv_obj_add_flag(halo, LV_OBJ_FLAG_EVENT_BUBBLE);

    lv_obj_t *orb = lv_obj_create(halo);
    lv_obj_set_size(orb, 74, 74);
    lv_obj_center(orb);
    lv_obj_set_style_radius(orb, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(orb, color, 0);
    lv_obj_set_style_bg_grad_color(orb, lv_color_hex(0x696BFF), 0);
    lv_obj_set_style_bg_grad_dir(orb, LV_GRAD_DIR_VER, 0);
    lv_obj_set_style_border_width(orb, 2, 0);
    lv_obj_set_style_border_color(orb, lv_color_hex(0xDDFEFF), 0);
    lv_obj_set_style_border_opa(orb, 120, 0);
    lv_obj_set_style_shadow_color(orb, color, 0);
    lv_obj_set_style_shadow_width(orb, 24, 0);
    lv_obj_set_style_shadow_opa(orb, 110, 0);
    lv_obj_add_flag(orb, LV_OBJ_FLAG_EVENT_BUBBLE);

    lv_obj_t *core = lv_obj_create(orb);
    lv_obj_set_size(core, 20, 20);
    lv_obj_center(core);
    lv_obj_set_style_radius(core, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(core, lv_color_hex(0xFFFFFF), 0);
    lv_obj_set_style_bg_opa(core, 210, 0);
    lv_obj_set_style_border_width(core, 0, 0);
    lv_obj_add_flag(core, LV_OBJ_FLAG_EVENT_BUBBLE);

    lv_obj_t *title_label = lv_label_create(parent);
    lv_label_set_text(title_label, title);
    lv_obj_set_width(title_label, 300);
    lv_obj_align(title_label, LV_ALIGN_TOP_MID, 0, 147);
    lv_obj_set_style_text_align(title_label, LV_TEXT_ALIGN_CENTER, 0);
    set_chinese_font(title_label, lv_color_hex(0xF4F7FF));
    lv_obj_add_flag(title_label, LV_OBJ_FLAG_EVENT_BUBBLE);

    lv_obj_t *sub_label = lv_label_create(parent);
    lv_label_set_text(sub_label, subtitle);
    lv_obj_set_width(sub_label, 300);
    lv_obj_align(sub_label, LV_ALIGN_TOP_MID, 0, 174);
    lv_obj_set_style_text_align(sub_label, LV_TEXT_ALIGN_CENTER, 0);
    set_chinese_font(sub_label, lv_color_hex(0x7F91B3));
    lv_obj_add_flag(sub_label, LV_OBJ_FLAG_EVENT_BUBBLE);

}

static void control_back_event(lv_event_t *event)
{
    if (lv_event_get_code(event) == LV_EVENT_CLICKED) {
        lv_scr_load(ui_ScreenListen);
    }
}

static void control_open_event(lv_event_t *event)
{
    if (lv_event_get_code(event) == LV_EVENT_CLICKED && control_screen) {
        lv_scr_load(control_screen);
    }
}

static void conversation_exit_event(lv_event_t *event)
{
    if (lv_event_get_code(event) == LV_EVENT_CLICKED && exit_callback) {
        /* The control center is a separate LVGL screen. Always return to the
         * assistant screen before the application restores its standby panel. */
        lv_scr_load(ui_ScreenListen);
        exit_callback();
    }
}

static lv_obj_t *create_exit_button(lv_obj_t *parent, int x, int y)
{
    lv_obj_t *button = lv_btn_create(parent);
    lv_obj_set_size(button, 82, 34);
    lv_obj_set_pos(button, x, y);
    lv_obj_set_style_radius(button, 12, 0);
    lv_obj_set_style_pad_all(button, 0, 0);
    lv_obj_set_style_bg_color(button, lv_color_hex(0x321A28), 0);
    lv_obj_set_style_border_color(button, lv_color_hex(0xD45C82), 0);
    lv_obj_set_style_border_width(button, 1, 0);
    lv_obj_add_event_cb(button, conversation_exit_event, LV_EVENT_CLICKED, NULL);

    lv_obj_t *label = lv_label_create(button);
    lv_label_set_text(label, "结束对话");
    lv_obj_center(label);
    set_chinese_font(label, lv_color_hex(0xFFB4C8));
    return button;
}

static void volume_event(lv_event_t *event)
{
    if (lv_event_get_code(event) == LV_EVENT_VALUE_CHANGED) {
        bsp_codec_volume_set(lv_slider_get_value(lv_event_get_target(event)), NULL);
    }
}

static void create_slider_icon(lv_obj_t *button)
{
    const int ys[2] = { 14, 26 };
    const int knobs[2] = { 25, 13 };
    for (int i = 0; i < 2; ++i) {
        lv_obj_t *line = lv_obj_create(button);
        lv_obj_set_size(line, 26, 3);
        lv_obj_set_pos(line, 8, ys[i]);
        lv_obj_set_style_radius(line, 2, 0);
        lv_obj_set_style_bg_color(line, lv_color_hex(i ? 0x7A72FF : 0x52E4E8), 0);
        lv_obj_set_style_border_width(line, 0, 0);
        lv_obj_clear_flag(line, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_t *knob = lv_obj_create(button);
        lv_obj_set_size(knob, 8, 8);
        lv_obj_set_pos(knob, knobs[i], ys[i] - 3);
        lv_obj_set_style_radius(knob, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(knob, lv_color_hex(0xDDFEFF), 0);
        lv_obj_set_style_border_width(knob, 0, 0);
        lv_obj_clear_flag(knob, LV_OBJ_FLAG_CLICKABLE);
    }
}

static lv_obj_t *create_control_row(lv_obj_t *parent, int y, const char *label)
{
    lv_obj_t *row = lv_obj_create(parent);
    lv_obj_set_size(row, 292, 42);
    lv_obj_set_pos(row, 14, y);
    lv_obj_set_style_radius(row, 12, 0);
    lv_obj_set_style_bg_color(row, lv_color_hex(0x11182A), 0);
    lv_obj_set_style_bg_opa(row, LV_OPA_COVER, 0);
    lv_obj_set_style_border_color(row, lv_color_hex(0x263553), 0);
    lv_obj_set_style_border_width(row, 1, 0);
    lv_obj_set_style_pad_all(row, 0, 0);
    lv_obj_clear_flag(row, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_t *text = lv_label_create(row);
    lv_label_set_text(text, label);
    lv_obj_align(text, LV_ALIGN_LEFT_MID, 12, 0);
    set_chinese_font(text, lv_color_hex(0xF5F7FF));
    return row;
}

static void assistant_create_control_center(void)
{
    control_button = lv_btn_create(ui_ScreenListen);
    lv_obj_set_size(control_button, 40, 40);
    lv_obj_set_pos(control_button, 270, 10);
    lv_obj_set_style_radius(control_button, 13, 0);
    lv_obj_set_style_pad_all(control_button, 0, 0);
    lv_obj_set_style_bg_color(control_button, lv_color_hex(0x11182A), 0);
    lv_obj_set_style_bg_opa(control_button, LV_OPA_COVER, 0);
    lv_obj_set_style_border_color(control_button, lv_color_hex(0x263553), 0);
    lv_obj_set_style_border_width(control_button, 1, 0);
    lv_obj_set_style_shadow_width(control_button, 12, 0);
    lv_obj_set_style_shadow_color(control_button, lv_color_hex(0x3DDCFF), 0);
    lv_obj_set_style_shadow_opa(control_button, 35, 0);
    create_slider_icon(control_button);
    lv_obj_add_event_cb(control_button, control_open_event, LV_EVENT_CLICKED, NULL);

    control_screen = lv_obj_create(NULL);
    lv_obj_clear_flag(control_screen, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_bg_color(control_screen, lv_color_hex(0x070B18), 0);
    lv_obj_set_style_bg_opa(control_screen, LV_OPA_COVER, 0);

    lv_obj_t *back = lv_btn_create(control_screen);
    lv_obj_set_size(back, 38, 38);
    lv_obj_set_pos(back, 12, 10);
    lv_obj_set_style_pad_all(back, 0, 0);
    lv_obj_set_style_radius(back, 13, 0);
    lv_obj_set_style_bg_color(back, lv_color_hex(0x11182A), 0);
    lv_obj_set_style_border_color(back, lv_color_hex(0x263553), 0);
    lv_obj_set_style_border_width(back, 1, 0);
    lv_obj_add_event_cb(back, control_back_event, LV_EVENT_CLICKED, NULL);
    lv_obj_t *back_text = lv_label_create(back);
    lv_label_set_text(back_text, "‹");
    lv_obj_center(back_text);
    set_chinese_font(back_text, lv_color_hex(0xF5F7FF));

    lv_obj_t *title = lv_label_create(control_screen);
    lv_label_set_text(title, "控制中心");
    lv_obj_set_pos(title, 62, 16);
    set_chinese_font(title, lv_color_hex(0xF5F7FF));
    create_exit_button(control_screen, 226, 10);

    lv_obj_t *volume_row = create_control_row(control_screen, 56, "音量");
    lv_obj_t *slider = lv_slider_create(volume_row);
    lv_obj_set_size(slider, 185, 10);
    lv_obj_align(slider, LV_ALIGN_RIGHT_MID, -12, 0);
    lv_slider_set_range(slider, 0, 100);
    lv_slider_set_value(slider, CONFIG_VOLUME_LEVEL, LV_ANIM_OFF);
    lv_obj_set_style_bg_color(slider, lv_color_hex(0x263553), LV_PART_MAIN);
    lv_obj_set_style_bg_color(slider, lv_color_hex(0x3DDCFF), LV_PART_INDICATOR);
    lv_obj_set_style_bg_grad_color(slider, lv_color_hex(0x7A72FF), LV_PART_INDICATOR);
    lv_obj_set_style_bg_grad_dir(slider, LV_GRAD_DIR_HOR, LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(slider, lv_color_hex(0xF5F7FF), LV_PART_KNOB);
    lv_obj_add_event_cb(slider, volume_event, LV_EVENT_VALUE_CHANGED, NULL);

    lv_obj_t *sensitivity_row = create_control_row(control_screen, 100, "唤醒词");
    lv_obj_t *wake_value = lv_label_create(sensitivity_row);
    lv_label_set_text(wake_value, "Hi ESP");
    lv_obj_align(wake_value, LV_ALIGN_RIGHT_MID, -12, 0);
    lv_obj_set_style_text_color(wake_value, lv_color_hex(0x55F2C3), 0);

    lv_obj_t *voice_row = create_control_row(control_screen, 144, "助手声音");
    lv_obj_t *voice_value = lv_label_create(voice_row);
    lv_label_set_text(voice_value, "甜美女声");
    lv_obj_align(voice_value, LV_ALIGN_RIGHT_MID, -12, 0);
    set_chinese_font(voice_value, lv_color_hex(0xA36BFF));

    lv_obj_t *wifi_row = create_control_row(control_screen, 188, "无线网络");
    lv_obj_t *wifi_value = lv_label_create(wifi_row);
    lv_label_set_text(wifi_value, "已连接");
    lv_obj_align(wifi_value, LV_ALIGN_RIGHT_MID, -12, 0);
    set_chinese_font(wifi_value, lv_color_hex(0x55F2C3));
}

static void assistant_apply_theme(void)
{
    lv_obj_set_style_bg_img_src(ui_ScreenListen, NULL, 0);
    lv_obj_set_style_bg_color(ui_ScreenListen, lv_color_hex(0x070B18), 0);
    lv_obj_set_style_bg_opa(ui_ScreenListen, LV_OPA_COVER, 0);

    lv_obj_t *legacy[] = {
        ui_ImageBodyShadow, ui_ImageSleepBody, ui_ContainerBigZ, ui_ContainerSmallZ,
        ui_ImageListenBackGlow, ui_ImageGetBackGlow, ui_ImageReplyBg,
        ui_ImageRelyBody, ui_ImageReplyLogo
    };
    for (size_t i = 0; i < sizeof(legacy) / sizeof(legacy[0]); ++i) {
        lv_obj_add_flag(legacy[i], LV_OBJ_FLAG_HIDDEN);
    }

    assistant_add_orb(ui_PanelSleep, lv_color_hex(0x54F4C7),
                      "Hi ESP", "");
    assistant_add_header(ui_PanelListen, "正在聆听");
    assistant_add_orb(ui_PanelListen, lv_color_hex(0x42D9FF),
                      "我在听", "请直接说出你的问题");
    assistant_add_header(ui_PanelGet, "智能助手");
    assistant_add_orb(ui_PanelGet, lv_color_hex(0x9D7BFF),
                      "正在思考", "马上就好");
    assistant_add_header(ui_PanelReply, "正在回答");

    lv_obj_set_pos(ui_LabelReplyQuestion, 18, 45);
    lv_obj_set_size(ui_LabelReplyQuestion, 284, 25);
    lv_obj_set_align(ui_LabelReplyQuestion, LV_ALIGN_TOP_LEFT);
    lv_label_set_long_mode(ui_LabelReplyQuestion, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_color(ui_LabelReplyQuestion, lv_color_hex(0x7F91B3), 0);
    lv_obj_set_style_text_font(ui_LabelReplyQuestion, &ui_font_KaiTiCN20, 0);

    lv_obj_set_pos(ui_ContainerReplyContent, 12, 78);
    lv_obj_set_size(ui_ContainerReplyContent, 296, 146);
    lv_obj_set_align(ui_ContainerReplyContent, LV_ALIGN_TOP_LEFT);
    lv_obj_set_style_radius(ui_ContainerReplyContent, 18, 0);
    lv_obj_set_style_bg_color(ui_ContainerReplyContent, lv_color_hex(0x111A2F), 0);
    lv_obj_set_style_bg_opa(ui_ContainerReplyContent, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_img_src(ui_ContainerReplyContent, NULL, 0);
    lv_obj_set_style_border_color(ui_ContainerReplyContent, lv_color_hex(0x263553), 0);
    lv_obj_set_style_border_width(ui_ContainerReplyContent, 1, 0);
    lv_obj_set_style_pad_all(ui_ContainerReplyContent, 14, 0);

    lv_obj_set_width(ui_LabelReplyContent, 266);
    lv_obj_set_align(ui_LabelReplyContent, LV_ALIGN_TOP_LEFT);
    lv_obj_set_style_text_color(ui_LabelReplyContent, lv_color_hex(0xF4F7FF), 0);
    lv_obj_set_style_text_line_space(ui_LabelReplyContent, 7, 0);

    /* Voice exit cannot work if a broken response never re-opens the
     * microphone, so the reply panel always keeps a physical escape hatch. */
    create_exit_button(ui_PanelReply, 180, 8);

    lv_obj_add_flag(ui_ImageListenSettings, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(ui_LabelListenSpeak, LV_OBJ_FLAG_HIDDEN);
    assistant_create_control_center();
}

static void reply_content_scroll_timer_handler();
static void wifi_check_timer_handler(lv_timer_t *timer);

void ui_ctrl_init(void)
{
    bsp_display_lock(0);

    ui_init();

    assistant_apply_theme();

    /* The setup screen may only be visible briefly with stored Wi-Fi, but it
     * is still part of the product and must use the same Chinese language. */
    lv_obj_set_style_bg_img_src(ui_ScreenSetup, NULL, 0);
    lv_obj_set_style_bg_color(ui_ScreenSetup, lv_color_hex(0x070B18), 0);
    lv_obj_set_style_bg_opa(ui_ScreenSetup, LV_OPA_COVER, 0);
    lv_obj_add_flag(ui_ImageSetupTextBg, LV_OBJ_FLAG_HIDDEN);
    lv_label_set_text(ui_LabelSetupWifi, "正在连接无线网络");
    set_chinese_font(ui_LabelSetupWifi, lv_color_hex(0xF5F7FF));
    lv_label_set_text(ui_LabelSetupStepTile, "准备完成");
    set_chinese_font(ui_LabelSetupStepTile, lv_color_hex(0xF5F7FF));
    lv_label_set_text(ui_LabelSetupStepContent,
                      "1. 说“Hi ESP”唤醒助手\n2. 唤醒后再说问题\n3. 也可以轻触屏幕唤醒");
    set_chinese_font(ui_LabelSetupStepContent, lv_color_hex(0xA9B7D2));
    lv_label_set_text(ui_LabelSetupBtn, "开始使用");
    set_chinese_font(ui_LabelSetupBtn, lv_color_hex(0x070B18));
    lv_obj_set_size(ui_ButtonSetup, 112, 38);

    /* AI assistant visual theme: keep the original hardware-tested screens,
     * but give every state a clear assistant identity. */
    lv_obj_set_style_bg_color(lv_scr_act(), lv_color_hex(0x070B18), 0);
    lv_obj_set_style_bg_opa(lv_scr_act(), LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(ui_PanelSleep, lv_color_hex(0x070B18), 0);
    lv_obj_set_style_bg_opa(ui_PanelSleep, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(ui_PanelListen, lv_color_hex(0x070B18), 0);
    lv_obj_set_style_bg_opa(ui_PanelListen, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(ui_PanelGet, lv_color_hex(0x070B18), 0);
    lv_obj_set_style_bg_opa(ui_PanelGet, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(ui_PanelReply, lv_color_hex(0x070B18), 0);
    lv_obj_set_style_bg_opa(ui_PanelReply, LV_OPA_COVER, 0);

    scroll_timer_handle = lv_timer_create(reply_content_scroll_timer_handler, REPLY_SCROLL_TIMER_INTERVAL_MS / REPLY_SCROLL_SPEED, NULL);
    lv_timer_pause(scroll_timer_handle);

    lv_timer_create(wifi_check_timer_handler, WIFI_CHECK_TIMER_INTERVAL_S * 1000, NULL);

    bsp_display_unlock();
}

void ui_ctrl_set_exit_callback(ui_ctrl_exit_callback_t callback)
{
    exit_callback = callback;
}

static void wifi_check_timer_handler(lv_timer_t *timer)
{
    if (WIFI_STATUS_CONNECTED_OK == wifi_connected_already()) {
        lv_obj_clear_flag(ui_PanelSetupSteps, LV_OBJ_FLAG_HIDDEN);
        lv_obj_add_flag(ui_PanelSetupWifi, LV_OBJ_FLAG_HIDDEN);
        lv_timer_del(timer);
        if (ui_get_btn_op_group()) {
            lv_group_remove_all_objs(ui_get_btn_op_group());
            lv_group_add_obj(ui_get_btn_op_group(), ui_ButtonSetup);
        }
    } else if (WIFI_STATUS_CONNECTED_FAILED == wifi_connected_already()) {
        lv_label_set_text(ui_LabelSetupWifi, LABEL_NOT_WIFI_TEXT);
    } else {
        if (strlen(lv_label_get_text(ui_LabelSetupWifi)) >= sizeof(LABEL_WIFI_TEXT) + LABEL_WIFI_DOT_COUNT_MAX + 1) {
            lv_label_set_text(ui_LabelSetupWifi, LABEL_WIFI_TEXT);
        } else {
            lv_label_ins_text(ui_LabelSetupWifi, LV_LABEL_POS_LAST, ".");
        }
    }
}

static void show_panel_timer_handler(struct _lv_timer_t *t)
{
    ui_ctrl_panel_t panel = (ui_ctrl_panel_t)t->user_data;
    lv_obj_t *show_panel = NULL;
    lv_obj_t *hide_panel[3] = { NULL };

    switch (panel) {
    case UI_CTRL_PANEL_SLEEP:
        show_panel = ui_PanelSleep;
        hide_panel[0] = ui_PanelListen;
        hide_panel[1] = ui_PanelGet;
        hide_panel[2] = ui_PanelReply;
        lv_obj_clear_flag(control_button, LV_OBJ_FLAG_HIDDEN);
        lv_label_set_text(ui_LabelListenSpeak, " ");
        break;
    case UI_CTRL_PANEL_LISTEN:
        show_panel = ui_PanelListen;
        hide_panel[0] = ui_PanelSleep;
        hide_panel[1] = ui_PanelGet;
        hide_panel[2] = ui_PanelReply;
        lv_obj_add_flag(ui_LabelListenSpeak, LV_OBJ_FLAG_HIDDEN);
        // Reset flags and timer of reply
        reply_content_get = false;
        reply_audio_start = false;
        reply_audio_end = false;
        lv_timer_pause(scroll_timer_handle);
        break;
    case UI_CTRL_PANEL_GET:
        show_panel = ui_PanelGet;
        hide_panel[0] = ui_PanelSleep;
        hide_panel[1] = ui_PanelListen;
        hide_panel[2] = ui_PanelReply;
        lv_obj_add_flag(ui_LabelListenSpeak, LV_OBJ_FLAG_HIDDEN);
        break;
    case UI_CTRL_PANEL_REPLY:
        show_panel = ui_PanelReply;
        hide_panel[0] = ui_PanelSleep;
        hide_panel[1] = ui_PanelListen;
        hide_panel[2] = ui_PanelGet;
        lv_obj_clear_flag(control_button, LV_OBJ_FLAG_HIDDEN);
        lv_obj_add_flag(ui_LabelListenSpeak, LV_OBJ_FLAG_HIDDEN);
        break;
    default:
        break;
    }

    if (panel != UI_CTRL_PANEL_REPLY) {
        lv_obj_clear_flag(control_button, LV_OBJ_FLAG_HIDDEN);
    }

    lv_obj_clear_flag(show_panel, LV_OBJ_FLAG_HIDDEN);
    for (int i = 0; i < sizeof(hide_panel) / sizeof(lv_obj_t *); i++) {
        lv_obj_add_flag(hide_panel[i], LV_OBJ_FLAG_HIDDEN);
    }

    current_panel = panel;

    ESP_LOGI(TAG, "Swich to panel[%d]", panel);
}

void ui_ctrl_show_panel(ui_ctrl_panel_t panel, uint16_t timeout)
{
    bsp_display_lock(0);

    if (timeout) {
        lv_timer_t *timer = lv_timer_create(show_panel_timer_handler, timeout, NULL);
        timer->user_data = (void *)panel;
        lv_timer_set_repeat_count(timer, 1);
        ESP_LOGW(TAG, "Switch panel to [%d] in %dms", panel, timeout);
    } else {
        lv_timer_t timer;
        timer.user_data = (void *)panel;
        show_panel_timer_handler(&timer);
    }

    bsp_display_unlock();
}

static void reply_content_show_text(const char *text)
{
    if (NULL == text) {
        return;
    }

    char *decode = heap_caps_malloc((strlen(text) + 1), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    assert(decode);

    int j = 0;
    for (int i = 0; i < strlen(text);) {
        if ((*(text + i) == '\\') && ((i + 1) < strlen(text)) && (*(text + i + 1) == 'n')) {
            *(decode + j++) = '\n';
            i += 2;
        } else {
            *(decode + j++) = *(text + i);
            i += 1;
        }
    }
    *(decode + j) = '\0';

    ESP_LOGI(TAG, "decode:[%d, %d] %s\r\n", j, strlen(decode), decode);

    lv_label_set_text(ui_LabelReplyContent, decode);
    content_height = lv_obj_get_self_height(ui_LabelReplyContent);
    lv_obj_scroll_to_y(ui_ContainerReplyContent, 0, LV_ANIM_OFF);
    reply_content_get = true;
    lv_timer_resume(scroll_timer_handle);
    ESP_LOGI(TAG, "reply scroll timer start");

    if (decode) {
        free(decode);
    }
}

void ui_ctrl_label_show_text(ui_ctrl_label_t label, const char *text)
{
    bsp_display_lock(0);

    if (text != NULL) {
        switch (label) {
        case UI_CTRL_LABEL_LISTEN_SPEAK:
            ESP_LOGI(TAG, "update listen speak");
            lv_label_set_text(ui_LabelListenSpeak, text);
            break;
        case UI_CTRL_LABEL_REPLY_QUESTION:
            ESP_LOGI(TAG, "update reply question");
            lv_label_set_text(ui_LabelReplyQuestion, text);
            break;
        case UI_CTRL_LABEL_REPLY_CONTENT:
            ESP_LOGI(TAG, "update reply content");
            reply_content_show_text(text);
            break;
        default:
            break;
        }
    }

    bsp_display_unlock();
}

static void anim_callback_set_bg_img_opacity(lv_anim_t *a, int32_t v)
{
    ui_anim_user_data_t *usr = (ui_anim_user_data_t *)a->user_data;
    lv_obj_set_style_bg_img_opa(usr->target, v, 0);
}

static int32_t anim_callback_get_opacity(lv_anim_t *a)
{
    ui_anim_user_data_t *usr = (ui_anim_user_data_t *)a->user_data;
    return lv_obj_get_style_bg_img_opa(usr->target, 0);
}

void ui_sleep_show_animation(void)
{
    bsp_display_lock(0);

    ui_anim_user_data_t *PropertyAnimation_0_user_data = lv_mem_alloc(sizeof(ui_anim_user_data_t));
    PropertyAnimation_0_user_data->target = ui_ContainerBigZ;
    PropertyAnimation_0_user_data->val = -1;
    lv_anim_t PropertyAnimation_0;
    lv_anim_init(&PropertyAnimation_0);
    lv_anim_set_time(&PropertyAnimation_0, 1000);
    lv_anim_set_user_data(&PropertyAnimation_0, PropertyAnimation_0_user_data);
    lv_anim_set_custom_exec_cb(&PropertyAnimation_0, anim_callback_set_bg_img_opacity );
    lv_anim_set_values(&PropertyAnimation_0, 0, 255 );
    lv_anim_set_path_cb( &PropertyAnimation_0, lv_anim_path_linear);
    lv_anim_set_delay( &PropertyAnimation_0, 0 );
    // lv_anim_set_deleted_cb( &PropertyAnimation_0, _ui_anim_callback_free_user_data );
    lv_anim_set_playback_time(&PropertyAnimation_0, 1000);
    lv_anim_set_playback_delay(&PropertyAnimation_0, 0);
    lv_anim_set_repeat_count(&PropertyAnimation_0, LV_ANIM_REPEAT_INFINITE );
    lv_anim_set_repeat_delay(&PropertyAnimation_0, 1000);
    lv_anim_set_early_apply( &PropertyAnimation_0, false );
    lv_anim_set_get_value_cb(&PropertyAnimation_0, &anim_callback_get_opacity );
    lv_anim_start(&PropertyAnimation_0);

    ui_anim_user_data_t *PropertyAnimation_1_user_data = lv_mem_alloc(sizeof(ui_anim_user_data_t));
    PropertyAnimation_1_user_data->target = ui_ContainerSmallZ;
    PropertyAnimation_1_user_data->val = -1;
    lv_anim_t PropertyAnimation_1;
    lv_anim_init(&PropertyAnimation_1);
    lv_anim_set_time(&PropertyAnimation_1, 1000);
    lv_anim_set_user_data(&PropertyAnimation_1, PropertyAnimation_1_user_data);
    lv_anim_set_custom_exec_cb(&PropertyAnimation_1, anim_callback_set_bg_img_opacity );
    lv_anim_set_values(&PropertyAnimation_1, 0, 255 );
    lv_anim_set_path_cb( &PropertyAnimation_1, lv_anim_path_linear);
    lv_anim_set_delay( &PropertyAnimation_1, 1000 );
    // lv_anim_set_deleted_cb( &PropertyAnimation_1, _ui_anim_callback_free_user_data );
    lv_anim_set_playback_time(&PropertyAnimation_1, 1000);
    lv_anim_set_playback_delay(&PropertyAnimation_1, 0);
    lv_anim_set_repeat_count(&PropertyAnimation_1, LV_ANIM_REPEAT_INFINITE );
    lv_anim_set_repeat_delay(&PropertyAnimation_1, 1000);
    lv_anim_set_early_apply( &PropertyAnimation_1, false );
    lv_anim_set_get_value_cb(&PropertyAnimation_1, &anim_callback_get_opacity );
    lv_anim_start(&PropertyAnimation_1);

    bsp_display_unlock();
}

void ui_ctrl_reply_set_audio_start_flag(bool result)
{
    reply_audio_start = result;
}

bool ui_ctrl_reply_get_audio_start_flag(void)
{
    return reply_audio_start;
}

void ui_ctrl_reply_set_audio_end_flag(bool result)
{
    reply_audio_end = result;
}

void ui_ctrl_reply_reset(void)
{
    bsp_display_lock(0);
    reply_content_get = false;
    reply_audio_start = false;
    reply_audio_end = false;
    if (scroll_timer_handle) {
        lv_timer_pause(scroll_timer_handle);
    }
    bsp_display_unlock();
}

static void reply_content_scroll_timer_handler()
{
    lv_coord_t offset = 0;
    const lv_font_t *font = NULL;

    if (reply_content_get && reply_audio_start) {
        font = lv_obj_get_style_text_font(ui_LabelReplyContent, 0);
        offset = lv_obj_get_scroll_y(ui_ContainerReplyContent);
        // ESP_LOGI(TAG, "offset: %d, content_height: %d, font_height: %d", offset, content_height, font->line_height);
        if ((content_height > lv_obj_get_height(ui_ContainerReplyContent)) &&
                (offset < (content_height - lv_obj_get_height(ui_ContainerReplyContent)))) {
            offset += font->line_height / 2;
            lv_obj_scroll_to_y(ui_ContainerReplyContent, offset, LV_ANIM_OFF);
        } else if (reply_audio_end) {
            ESP_LOGI(TAG, "reply scroll timer stop");
            reply_content_get = false;
            reply_audio_start = false;
            reply_audio_end = false;
            lv_timer_pause(scroll_timer_handle);
            ui_ctrl_show_panel(UI_CTRL_PANEL_SLEEP, 1000);
        }
    }
}

void ui_ctrl_guide_jump( void )
{
    lv_obj_t *act_scr = lv_scr_act();
    if (act_scr == ui_ScreenSetup) {
        ESP_LOGI(TAG, "act_scr:%p, ui_ScreenSetup:%p", act_scr, ui_ScreenSetup);
        lv_event_send(ui_ButtonSetup, LV_EVENT_CLICKED, 0);
    }
}
