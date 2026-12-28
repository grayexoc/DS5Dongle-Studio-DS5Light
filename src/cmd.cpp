//
// Created by awalol on 2026/5/4.
//

#include "cmd.h"
#include "ds5_build_id.h"

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <vector>

#include "bt.h"
#include "config.h"
#include "manual_power.h"
#include "macro.h"
#include "wake.h"
#include "device/usbd.h"
#include "pico/time.h"
#include "pico/bootrom.h"
#include "audio.h"
#include "usb.h"
#include "state_mgr.h"

// spk_active and audio_mic_active() are surfaced in the
// 0xf9 command response so the config UI can display the real gated mic/speaker
// state, reflecting the disable_mic / disable_speaker settings.
static std::vector<uint8_t> pico_portal_reply;
static std::vector<uint8_t> pico_settings_reply;

template<typename T>
static bool read_config_value(T &value, uint8_t const *buffer, uint16_t bufsize) {
    if (bufsize < sizeof(T)) {
        return false;
    }
    memcpy(&value, buffer, sizeof(T));
    return true;
}

// Firmware version, reported via read-only fields 0x7D/0x7E/0x7F so the portal
// can display which build is flashed. Bump on every released build.
constexpr uint8_t FW_VER_MAJOR = 1;
constexpr uint8_t FW_VER_MINOR = 42;
constexpr uint8_t FW_VER_PATCH = 0;

// Width of the value the LAST successful write_config_value() emitted. The bulk
// reader (0x0c) needs a length per field and used to carry its own hand-written
// field-id -> length switch, with a comment saying it "must match the portal
// FIELDS table". It drifted the first time a 4-byte field was added:
// macro_disable (0x6c) fell to the default of 1, so the portal read only its low
// byte - 0xFFFFFFFF arrived as 0x000000FF and showed macros 8-31 as enabled.
// Deriving it from sizeof(T) here means the fact lives in exactly one place and
// any future field of any width is correct on arrival.
static uint8_t g_last_field_len = 1;

template<typename T>
static bool write_config_value(uint8_t *buffer, uint16_t bufsize, T value) {
    if (bufsize < sizeof(T)) {
        return false;
    }
    memcpy(buffer, &value, sizeof(T));
    g_last_field_len = (uint8_t) sizeof(T);
    return true;
}

// Read a single config field from a specific body (definition below); used by the
// slot-backup command before its own definition appears in this file.
static bool get_config_field_from(const Config_body &config, uint8_t field_id, uint8_t *buffer, uint16_t bufsize);

static bool set_field_in(Config_body &new_config, uint8_t field_id, uint8_t const *buffer, uint16_t bufsize) {

    switch (field_id) {
        case 0x01: {
            float value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.haptics_gain = value;
            break;
        }
        case 0x02: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.speaker_volume = value;
            break;
        }
        case 0x03: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.headset_volume = value;
            break;
        }
        case 0x04: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.sync_spk_headset_volume = value;
            break;
        }
        case 0x05: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.speaker_gain = value;
            break;
        }
        case 0x06: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.inactive_time = value;
            break;
        }
        case 0x07: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.disable_inactive_disconnect = value;
            break;
        }
        case 0x08: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.disable_pico_led = value;
            break;
        }
        case 0x09: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.polling_rate_mode = value;
            break;
        }
        case 0x0a: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.audio_buffer_length = value;
            break;
        }
        case 0x0b: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.controller_mode = value;
            break;
        }
        case 0x0c: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.lock_volume = value;
            break;
        }
        case 0xc7: // Legacy profile writes must not alter the device-wide policy.
        case 0xc8:
        case 0x0d: {
            uint8_t value{};
            return read_config_value(value, buffer, bufsize) && value <= 1;
        }
        case 0x0e: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.ps_shortcut_enabled = value;
            break;
        }
        case 0x0f: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.disable_mic = value;
            break;
        }
        case 0x10: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.disable_speaker = value;
            break;
        }
        case 0x11: {
            uint8_t value{};
            if (!read_config_value(value, buffer, bufsize)) return false;
            new_config.enable_wake = value;
            break;
        }
        case 0x12: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.auto_haptics_enable=v; break; }
        case 0x13: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.auto_haptics_gain=v; break; }
        case 0x14: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.auto_haptics_lowpass_hz=v; break; }
        case 0x15: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.auto_mute_replace=v; break; }
        case 0x16: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.auto_mute_mix=v; break; }
        case 0x17: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.auto_haptics_gate=v; break; }
        case 0x18: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.auto_haptics_slope=v; break; }
        case 0x19: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.lightbar_off=v; break; }
        case 0x1a: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.auto_haptics_smooth=v; break; }
        case 0x1b: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.bt_flush_timeout=v; break; }
        case 0x1c: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.bt_qos_latency_us=v; break; }
        case 0x1d: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.rumble_haptic_strength=v; break; }
        case 0x1e: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_volume=v; break; }
        case 0x1f: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_hp_hz=v; break; }
        case 0x23: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_sensitivity=v; break; }
        case 0x24: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_decay=v; break; }
        case 0x25: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_attack=v; break; }
        case 0x26: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_output_hp_hz=v; break; }
        case 0x27: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.r2t_mode=v; break; }
        case 0x28: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.r2t_on_press=v; break; }
        case 0x29: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.r2t_strength=v; break; }
        case 0x2a: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.r2t_frequency=v; break; }
        case 0x2b: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_mode=v; break; }
        case 0x2c: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_strength=v; break; }
        case 0x2d: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_threshold=v; break; }
        case 0x2e: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_start_pos=v; break; }
        case 0x2f: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize) || v > 8)return false; new_config.gyro_mode=v; break; }
        case 0xca: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize) || v > 63)return false; new_config.gyro_buttons=v; break; }
        case 0x30: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_sens=v; break; }
        case 0x31: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_axis=v; break; }
        case 0x32: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_invert=v; break; }
        case 0x33: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.haptics_aa=v; break; }
        case 0x34: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.synth_force=v; break; }
        case 0x39: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_pushback=v; break; }
        case 0x3a: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_pushback_src=v; break; }
        case 0x3b: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_pushback_freq=v; break; }
        case 0x40: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_lp_hz=v; break; }
        case 0x41: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_hold=v; break; }
        case 0x42: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_mode=v; break; }
        case 0x43: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_strength=v; break; }
        case 0x45: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_threshold=v; break; }
        case 0x46: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_start_pos=v; break; }
        case 0x47: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_pushback=v; break; }
        case 0x48: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_pushback_freq=v; break; }
        case 0x49: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_kick_style=v; break; }
        case 0x4a: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ah_xover_hz=v; break; }
        case 0x4b: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ah_low_gain=v; break; }
        case 0x4c: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ah_high_gain=v; break; }
        case 0x4d: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_shape=v; break; }
        case 0x4e: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_strength_b=v; break; }
        case 0x4f: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_detent_pos=v; break; }
        case 0x50: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_shape=v; break; }
        case 0x51: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_strength_b=v; break; }
        case 0x52: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_detent_pos=v; break; }
        case 0x53: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_deadzone=v; break; }
        case 0x54: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_l2_deadzone=v; break; }
        case 0x55: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.mix_native_level=v; break; }
        case 0x63: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.mix_native_filter=v; break; }
        case 0x64: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ah_dsp_source=v; break; }
        case 0x76: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.stick_mouse=v; break; }
        case 0x77: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.stick_mouse_sens=v; break; }
        case 0x78: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.stick_mouse_deadzone=v; break; }
        case 0x79: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.stick_mouse_curve=v; break; }
        case 0x7a: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.stick_mouse_invert=v; break; }
        case 0x66: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.stick_mouse_sens_y=v; break; }
        case 0x80: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_sens_mode=v; break; }
        case 0x8e: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_notify_enable=v; break; }
        case 0xb8: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.flick_angle=v; break; }
        case 0xb9: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.player_led_mode=v; break; }
        case 0xba: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.player_led_bright=v; break; }
        case 0xc0: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.trigger_reduce=v; break; }
        case 0xc1: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize) || v > 1)return false; new_config.lightbar_fixed=v; break; }
        case 0xc3: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize) || v < 100 || v > 200)return false; new_config.rumble_gain=v; break; }
        case 0xc5: { uint8_t mode{}; if (!read_config_value(mode, buffer, bufsize) || mode > 1) return false; new_config.usb_gamepad_mode = mode; break; }
        case 0xc4: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize) || v > 2)return false; new_config.rumble_release=v; break; }
        case 0xc9: { uint8_t v{}; if (!read_config_value(v, buffer, bufsize) || v > 2) return false; new_config.ah_highpass = v; break; }
        case 0xc6: { uint8_t v{}; if (!read_config_value(v, buffer, bufsize) || v > 2) return false; new_config.rumble_mode = v; break; }
        case 0xc2: { // Atomic RGB, u32 little-endian value 0x00RRGGBB.
            uint32_t v{};
            if (!read_config_value(v,buffer,bufsize) || v > 0xffffffu) return false;
            new_config.lightbar_r = (v >> 16) & 0xff;
            new_config.lightbar_g = (v >> 8) & 0xff;
            new_config.lightbar_b = v & 0xff;
            break;
        }
        case 0xb3: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.tilt_steer_y=v; break; }
        case 0xb4: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.tilt_steer_y_amount=v; break; }
        case 0xb5: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.tilt_steer_y_invert=v; break; }
        case 0xab: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.tilt_steer=v; break; }
        case 0xac: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.tilt_steer_range=v; break; }
        case 0xad: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.tilt_steer_amount=v; break; }
        case 0xae: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.tilt_steer_deadzone=v; break; }
        case 0xaf: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.tilt_steer_invert=v; break; }
        case 0xa2: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.touch_mouse=v; break; }
        case 0xa3: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.touch_mouse_sens=v; break; }
        case 0xa4: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.touch_mouse_min=v; break; }
        case 0xa5: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.touch_mouse_invert=v; break; }
        case 0xa6: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.touch_mouse_trackball=v; break; }
        case 0xa7: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.touch_mouse_friction=v; break; }
        case 0x9f: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_on[0]=v; break; }
        case 0xa0: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_on[1]=v; break; }
        case 0xa1: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_on[2]=v; break; }
        // 0x9e is a COMMAND, not a stored field: run a stage's blink now so the
        // colour and count can be judged without draining a controller.
        case 0x9e: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false;
                     extern void battery_notify_test(uint8_t); battery_notify_test(v); break; }
        case 0x8f: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_level[0]=v; break; }
        case 0x90: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_blinks[0]=v; break; }
        case 0x91: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_r[0]=v; break; }
        case 0x92: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_g[0]=v; break; }
        case 0x93: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_b[0]=v; break; }
        case 0x94: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_level[1]=v; break; }
        case 0x95: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_blinks[1]=v; break; }
        case 0x96: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_r[1]=v; break; }
        case 0x97: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_g[1]=v; break; }
        case 0x98: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_b[1]=v; break; }
        case 0x99: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_level[2]=v; break; }
        case 0x9a: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_blinks[2]=v; break; }
        case 0x9b: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_r[2]=v; break; }
        case 0x9c: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_g[2]=v; break; }
        case 0x9d: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.batt_stage_b[2]=v; break; }
        case 0x81: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_natural_x10=v; break; }
        case 0x82: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_natural_y_x10=v; break; }
        case 0x84: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_scale_trim_x100=v; break; }
        case 0x65: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.rstick_invert=v; break; }
        // Macro enable bitmap, stored INVERTED (set bit = disabled) so an old
        // slot's 0xFF tail fill defaults to "no macros". See config.h.
        case 0x6c: { uint32_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.macro_disable=v; break; }
        // Two-stage triggers. NOT enumeration-critical: nothing here touches the
        // USB descriptor, only the outbound report main.cpp already rewrites.
        case 0x6d: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.t2_mode=v; break; }
        case 0x6e: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.t2_pos=v; break; }
        case 0x6f: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.t2_button=v; break; }
        case 0x70: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.t2_l2_mode=v; break; }
        case 0x71: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.t2_l2_pos=v; break; }
        case 0x72: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.t2_l2_button=v; break; }
        case 0x73: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_output=v; break; }
        case 0x74: { uint16_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.flick_counts_360=v; break; }
        case 0x75: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.gyro_sens_y=v; break; }
        case 0x56: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.effect_leak_max_burst=v; break; }
        case 0x57: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_r2_enable=v; break; }
        case 0x58: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_r2_condition=v; break; }
        case 0x59: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_r2_thresh=v; break; }
        case 0x5a: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_r2_rate=v; break; }
        case 0x5b: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_r2_state_count=v; break; }
        case 0x5c: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_l2_enable=v; break; }
        case 0x5d: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_l2_condition=v; break; }
        case 0x5e: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_l2_thresh=v; break; }
        case 0x5f: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_l2_rate=v; break; }
        case 0x60: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_l2_state_count=v; break; }
        case 0x61: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_r2_yield=v; break; }
        case 0x62: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.ce_l2_yield=v; break; }
        case 0x44: { uint8_t v{}; if(!read_config_value(v,buffer,bufsize))return false; new_config.at_kick_style=v; break; }
        default:
            printf("[CMD] Unknown config field id: 0x%02X\n", field_id);
            return false;
    }

    return true;
}

static bool set_config_field(uint8_t field_id, uint8_t const *buffer, uint16_t bufsize) {
    // Calibration is a command with a side effect, never part of a bulk profile write.
    if (field_id == 0x86) {
        uint16_t counts{};
        extern bool gyro_cal_emit(int32_t);
        return read_config_value(counts, buffer, bufsize) && gyro_cal_emit(counts);
    }
    Config_body new_config = get_config();
    if (!set_field_in(new_config, field_id, buffer, bufsize)) return false;
    set_config(reinterpret_cast<const uint8_t *>(&new_config), sizeof(new_config));
    return true;
}

static bool get_config_field_from(const Config_body &config, uint8_t field_id, uint8_t *buffer, uint16_t bufsize) {
    switch (field_id) {
        case 0x00:
            return write_config_value(buffer, bufsize, config.config_version);
        case 0x01:
            return write_config_value(buffer, bufsize, config.haptics_gain);
        case 0x02:
            return write_config_value(buffer, bufsize, config.speaker_volume);
        case 0x03:
            return write_config_value(buffer, bufsize, config.headset_volume);
        case 0x04:
            return write_config_value(buffer, bufsize, config.sync_spk_headset_volume);
        case 0x05:
            return write_config_value(buffer, bufsize, config.speaker_gain);
        case 0x06:
            return write_config_value(buffer, bufsize, config.inactive_time);
        case 0x07:
            return write_config_value(buffer, bufsize, config.disable_inactive_disconnect);
        case 0x08:
            return write_config_value(buffer, bufsize, config.disable_pico_led);
        case 0x09:
            return write_config_value(buffer, bufsize, config.polling_rate_mode);
        case 0x0a:
            return write_config_value(buffer, bufsize, config.audio_buffer_length);
        case 0x0b:
            return write_config_value(buffer, bufsize, config.controller_mode);
        case 0x0c:
            return write_config_value(buffer, bufsize, config.lock_volume);
        case 0xc8:
        case 0xc7:
        case 0x0d:
            return write_config_value(buffer, bufsize, (uint8_t)device_usb_serial_hidden());
        case 0x0e:
            return write_config_value(buffer, bufsize, config.ps_shortcut_enabled);
        case 0x0f:
            return write_config_value(buffer, bufsize, config.disable_mic);
        case 0x10:
            return write_config_value(buffer, bufsize, config.disable_speaker);
        case 0x11:
            return write_config_value(buffer, bufsize, config.enable_wake);
        case 0x12: return write_config_value(buffer, bufsize, config.auto_haptics_enable);
        case 0x13: return write_config_value(buffer, bufsize, config.auto_haptics_gain);
        case 0x14: return write_config_value(buffer, bufsize, config.auto_haptics_lowpass_hz);
        case 0x15: return write_config_value(buffer, bufsize, config.auto_mute_replace);
        case 0x16: return write_config_value(buffer, bufsize, config.auto_mute_mix);
        case 0x6c: return write_config_value(buffer, bufsize, config.macro_disable);
        case 0x6d: return write_config_value(buffer, bufsize, config.t2_mode);
        case 0x6e: return write_config_value(buffer, bufsize, config.t2_pos);
        case 0x6f: return write_config_value(buffer, bufsize, config.t2_button);
        case 0x70: return write_config_value(buffer, bufsize, config.t2_l2_mode);
        case 0x71: return write_config_value(buffer, bufsize, config.t2_l2_pos);
        case 0x72: return write_config_value(buffer, bufsize, config.t2_l2_button);
        case 0x73: return write_config_value(buffer, bufsize, config.gyro_output);
        case 0x74: return write_config_value(buffer, bufsize, config.flick_counts_360);
        case 0x75: return write_config_value(buffer, bufsize, config.gyro_sens_y);
        case 0x76: return write_config_value(buffer, bufsize, config.stick_mouse);
        case 0x77: return write_config_value(buffer, bufsize, config.stick_mouse_sens);
        case 0x78: return write_config_value(buffer, bufsize, config.stick_mouse_deadzone);
        case 0x79: return write_config_value(buffer, bufsize, config.stick_mouse_curve);
        case 0x7a: return write_config_value(buffer, bufsize, config.stick_mouse_invert);
        case 0x66: return write_config_value(buffer, bufsize, config.stick_mouse_sens_y);
        // NOTE: field ids 0x01-0x7F are fully allocated. The field-id space is a
        // plain byte and is SEPARATE from HID report ids, so new settings
        // continue at 0x80 - the collision the compiler caught here was these
        // three landing on existing diagnostics.
        case 0x80: return write_config_value(buffer, bufsize, config.gyro_sens_mode);
        case 0x8e: return write_config_value(buffer, bufsize, config.batt_notify_enable);
        case 0xb8: return write_config_value(buffer, bufsize, config.flick_angle);
        case 0xb9: return write_config_value(buffer, bufsize, config.player_led_mode);
        case 0xba: return write_config_value(buffer, bufsize, config.player_led_bright);
        case 0xc0: return write_config_value(buffer, bufsize, config.trigger_reduce);
        case 0xc1: return write_config_value(buffer, bufsize, uint8_t(config.lightbar_fixed == 1));
        case 0xc3: return write_config_value(buffer, bufsize, config.rumble_gain);
        case 0xc5: return write_config_value(buffer, bufsize, config.usb_gamepad_mode);
        case 0xc4: return write_config_value(buffer, bufsize, config.rumble_release);
        case 0xc6: return write_config_value(buffer, bufsize, config.rumble_mode);
        case 0xc9: return write_config_value(buffer, bufsize, config.ah_highpass);
        case 0xc2: return write_config_value(buffer, bufsize,
            (uint32_t(config.lightbar_r) << 16) | (uint32_t(config.lightbar_g) << 8) | config.lightbar_b);
        case 0xbb: { extern volatile uint8_t g_diag_pled_bits;  return write_config_value(buffer, bufsize, g_diag_pled_bits); }
        case 0xbc: { extern volatile uint8_t g_diag_pled_state; return write_config_value(buffer, bufsize, g_diag_pled_state); }
        case 0xbd: { extern volatile uint8_t  g_diag_pled_mode; return write_config_value(buffer, bufsize, g_diag_pled_mode); }
        case 0xbe: { extern volatile uint16_t g_diag_pled_runs; return write_config_value(buffer, bufsize, g_diag_pled_runs); }
        case 0xbf: { extern volatile uint8_t  g_diag_pled_raw;  return write_config_value(buffer, bufsize, g_diag_pled_raw); }
        case 0xb3: return write_config_value(buffer, bufsize, config.tilt_steer_y);
        case 0xb4: return write_config_value(buffer, bufsize, config.tilt_steer_y_amount);
        case 0xb5: return write_config_value(buffer, bufsize, config.tilt_steer_y_invert);
        case 0xb0: { extern volatile int16_t g_diag_tilt_deg; return write_config_value(buffer, bufsize, (uint16_t) g_diag_tilt_deg); }
        case 0xb1: { extern volatile int16_t g_diag_tilt_add; return write_config_value(buffer, bufsize, (uint16_t) g_diag_tilt_add); }
        case 0xb6: { extern volatile int16_t g_diag_tilt_ydeg; return write_config_value(buffer, bufsize, (uint16_t) g_diag_tilt_ydeg); }
        case 0xb7: { extern volatile int16_t g_diag_tilt_yadd; return write_config_value(buffer, bufsize, (uint16_t) g_diag_tilt_yadd); }
        case 0xb2: { extern volatile uint8_t g_diag_tilt_ran; return write_config_value(buffer, bufsize, g_diag_tilt_ran); }
        case 0xab: return write_config_value(buffer, bufsize, config.tilt_steer);
        case 0xac: return write_config_value(buffer, bufsize, config.tilt_steer_range);
        case 0xad: return write_config_value(buffer, bufsize, config.tilt_steer_amount);
        case 0xae: return write_config_value(buffer, bufsize, config.tilt_steer_deadzone);
        case 0xaf: return write_config_value(buffer, bufsize, config.tilt_steer_invert);
        case 0xa8: { extern volatile int16_t g_diag_ax; return write_config_value(buffer, bufsize, (uint16_t) g_diag_ax); }
        case 0xa9: { extern volatile int16_t g_diag_ay; return write_config_value(buffer, bufsize, (uint16_t) g_diag_ay); }
        case 0xaa: { extern volatile int16_t g_diag_az; return write_config_value(buffer, bufsize, (uint16_t) g_diag_az); }
        case 0xa2: return write_config_value(buffer, bufsize, config.touch_mouse);
        case 0xa3: return write_config_value(buffer, bufsize, config.touch_mouse_sens);
        case 0xa4: return write_config_value(buffer, bufsize, config.touch_mouse_min);
        case 0xa5: return write_config_value(buffer, bufsize, config.touch_mouse_invert);
        case 0xa6: return write_config_value(buffer, bufsize, config.touch_mouse_trackball);
        case 0xa7: return write_config_value(buffer, bufsize, config.touch_mouse_friction);
        case 0x9f: return write_config_value(buffer, bufsize, config.batt_stage_on[0]);
        case 0xa0: return write_config_value(buffer, bufsize, config.batt_stage_on[1]);
        case 0xa1: return write_config_value(buffer, bufsize, config.batt_stage_on[2]);
        case 0x8f: return write_config_value(buffer, bufsize, config.batt_stage_level[0]);
        case 0x90: return write_config_value(buffer, bufsize, config.batt_stage_blinks[0]);
        case 0x91: return write_config_value(buffer, bufsize, config.batt_stage_r[0]);
        case 0x92: return write_config_value(buffer, bufsize, config.batt_stage_g[0]);
        case 0x93: return write_config_value(buffer, bufsize, config.batt_stage_b[0]);
        case 0x94: return write_config_value(buffer, bufsize, config.batt_stage_level[1]);
        case 0x95: return write_config_value(buffer, bufsize, config.batt_stage_blinks[1]);
        case 0x96: return write_config_value(buffer, bufsize, config.batt_stage_r[1]);
        case 0x97: return write_config_value(buffer, bufsize, config.batt_stage_g[1]);
        case 0x98: return write_config_value(buffer, bufsize, config.batt_stage_b[1]);
        case 0x99: return write_config_value(buffer, bufsize, config.batt_stage_level[2]);
        case 0x9a: return write_config_value(buffer, bufsize, config.batt_stage_blinks[2]);
        case 0x9b: return write_config_value(buffer, bufsize, config.batt_stage_r[2]);
        case 0x9c: return write_config_value(buffer, bufsize, config.batt_stage_g[2]);
        case 0x9d: return write_config_value(buffer, bufsize, config.batt_stage_b[2]);
        case 0x81: return write_config_value(buffer, bufsize, config.gyro_natural_x10);
        case 0x82: return write_config_value(buffer, bufsize, config.gyro_natural_y_x10);
        case 0x84: return write_config_value(buffer, bufsize, config.gyro_scale_trim_x100);
        // Gyro sample rate actually observed (Hz), so the report interval is a
        // measurement rather than an assumption.
        case 0x85: { extern uint16_t gyro_natural_rate_hz_read();
                     return write_config_value(buffer, bufsize, gyro_natural_rate_hz_read()); }
        // Non-zero while a calibration burst is still being sent.
        case 0x87: { extern bool gyro_cal_busy(); return write_config_value(buffer, bufsize, (uint8_t) (gyro_cal_busy() ? 1 : 0)); }
        // Live macro output state, for working out WHY a hidden button is still
        // reaching the game: 0x88/0x89 are the low/high halves of the suppress
        // mask (logical BTN_* bits), 0x8a/0x8b the same for the inject mask.
        // Reading these while holding the button says whether the macro engine
        // asked for the hide at all, which separates "the rule never fired"
        // from "the rule fired but the report was not rewritten".
        case 0x88: return write_config_value(buffer, bufsize, (uint16_t) (macro_suppress_mask() & 0xFFFF));
        case 0x89: return write_config_value(buffer, bufsize, (uint16_t) ((macro_suppress_mask() >> 16) & 0xFFFF));
        case 0x8a: return write_config_value(buffer, bufsize, (uint16_t) (macro_inject_mask() & 0xFFFF));
        case 0x8b: return write_config_value(buffer, bufsize, (uint16_t) ((macro_inject_mask() >> 16) & 0xFFFF));
        // Stick suppression and overall activity. A STICK macro does not touch
        // the button suppress mask - it centres the stick through its own
        // flags - so a stick remap looked like "nothing hidden" in the readout
        // above even while it was working correctly.
        //   bit0 left stick centred, bit1 right stick centred,
        //   bit2 macro engine wants the report rewritten this tick
        case 0x8c: { extern bool macro_report_active();
                     const uint8_t v = (uint8_t) ((macro_suppress_stick(false) ? 1 : 0) |
                                                  (macro_suppress_stick(true)  ? 2 : 0) |
                                                  (macro_report_active()       ? 4 : 0));
                     return write_config_value(buffer, bufsize, v); }
        // Keyboard/mouse output right now: keys held, the first key's HID usage,
        // and the mouse button mask.
        case 0x8d: { uint8_t n{}, k{}, mb{}; macro_output_state(n, k, mb);
                     return write_config_value(buffer, bufsize, (uint16_t) (n | (mb << 4) | (k << 8))); }
        // Degrees rotated (x10) since the last read, so 1:1 can be VERIFIED.
        case 0x83: { extern uint32_t gyro_natural_degrees_x10_read();
                     const uint32_t d = gyro_natural_degrees_x10_read();
                     return write_config_value(buffer, bufsize, (uint16_t) (d > 65535 ? 65535 : d)); }
        // Touchpad-click diagnostics (read-only).
        case 0x7b: { uint16_t x{}; uint8_t p{}, l{}; macro_pad_debug(x, p, l); return write_config_value(buffer, bufsize, x); }
        case 0x7c: { uint16_t x{}; uint8_t p{}, l{}; macro_pad_debug(x, p, l);
                     return write_config_value(buffer, bufsize, (uint8_t) ((p << 2) | l)); }
        case 0x17: return write_config_value(buffer, bufsize, config.auto_haptics_gate);
        case 0x18: return write_config_value(buffer, bufsize, config.auto_haptics_slope);
        case 0x19: return write_config_value(buffer, bufsize, config.lightbar_off);
        case 0x1a: return write_config_value(buffer, bufsize, config.auto_haptics_smooth);
        case 0x1b: return write_config_value(buffer, bufsize, config.bt_flush_timeout);
        case 0x1c: return write_config_value(buffer, bufsize, config.bt_qos_latency_us);
        case 0x1d: return write_config_value(buffer, bufsize, config.rumble_haptic_strength);
        case 0x1e: return write_config_value(buffer, bufsize, config.effect_leak_volume);
        case 0x1f: return write_config_value(buffer, bufsize, config.effect_leak_hp_hz);
        case 0x23: return write_config_value(buffer, bufsize, config.effect_leak_sensitivity);
        case 0x24: return write_config_value(buffer, bufsize, config.effect_leak_decay);
        case 0x25: return write_config_value(buffer, bufsize, config.effect_leak_attack);
        case 0x26: return write_config_value(buffer, bufsize, config.effect_leak_output_hp_hz);
        case 0x27: return write_config_value(buffer, bufsize, config.r2t_mode);
        case 0x28: return write_config_value(buffer, bufsize, config.r2t_on_press);
        case 0x29: return write_config_value(buffer, bufsize, config.r2t_strength);
        case 0x2a: return write_config_value(buffer, bufsize, config.r2t_frequency);
        case 0x2b: return write_config_value(buffer, bufsize, config.at_mode);
        case 0x2c: return write_config_value(buffer, bufsize, config.at_strength);
        case 0x2d: return write_config_value(buffer, bufsize, config.at_threshold);
        case 0x2e: return write_config_value(buffer, bufsize, config.at_start_pos);
        case 0x2f: return write_config_value(buffer, bufsize, config.gyro_mode);
        case 0xca: return write_config_value(buffer, bufsize, uint8_t(config.gyro_buttons <= 63 ? config.gyro_buttons : 0));
        case 0x30: return write_config_value(buffer, bufsize, config.gyro_sens);
        case 0x31: return write_config_value(buffer, bufsize, config.gyro_axis);
        case 0x32: return write_config_value(buffer, bufsize, config.gyro_invert);
        case 0x33: return write_config_value(buffer, bufsize, config.haptics_aa);
        case 0x34: return write_config_value(buffer, bufsize, config.synth_force);
        case 0x39: return write_config_value(buffer, bufsize, config.at_pushback);
        case 0x3a: return write_config_value(buffer, bufsize, config.at_pushback_src);
        case 0x3b: return write_config_value(buffer, bufsize, config.at_pushback_freq);
        case 0x40: return write_config_value(buffer, bufsize, config.effect_leak_lp_hz);
        case 0x41: return write_config_value(buffer, bufsize, config.effect_leak_hold);
        case 0x42: return write_config_value(buffer, bufsize, config.at_l2_mode);
        case 0x43: return write_config_value(buffer, bufsize, config.at_l2_strength);
        case 0x45: return write_config_value(buffer, bufsize, config.at_l2_threshold);
        case 0x46: return write_config_value(buffer, bufsize, config.at_l2_start_pos);
        case 0x47: return write_config_value(buffer, bufsize, config.at_l2_pushback);
        case 0x48: return write_config_value(buffer, bufsize, config.at_l2_pushback_freq);
        case 0x49: return write_config_value(buffer, bufsize, config.at_l2_kick_style);
        case 0x4a: return write_config_value(buffer, bufsize, config.ah_xover_hz);
        case 0x4b: return write_config_value(buffer, bufsize, config.ah_low_gain);
        case 0x4c: return write_config_value(buffer, bufsize, config.ah_high_gain);
        case 0x4d: return write_config_value(buffer, bufsize, config.at_shape);
        case 0x4e: return write_config_value(buffer, bufsize, config.at_strength_b);
        case 0x4f: return write_config_value(buffer, bufsize, config.at_detent_pos);
        case 0x50: return write_config_value(buffer, bufsize, config.at_l2_shape);
        case 0x51: return write_config_value(buffer, bufsize, config.at_l2_strength_b);
        case 0x52: return write_config_value(buffer, bufsize, config.at_l2_detent_pos);
        case 0x53: return write_config_value(buffer, bufsize, config.at_deadzone);
        case 0x54: return write_config_value(buffer, bufsize, config.at_l2_deadzone);
        case 0x55: return write_config_value(buffer, bufsize, config.mix_native_level);
        case 0x63: return write_config_value(buffer, bufsize, config.mix_native_filter);
        case 0x64: return write_config_value(buffer, bufsize, config.ah_dsp_source);
        case 0x65: return write_config_value(buffer, bufsize, config.rstick_invert);
        // Read-only diagnostics: the rumble motor values the firmware is
        // currently receiving from the host. Non-zero here while a game
        // vibrates proves the rumble arrives as motor values (and is therefore
        // available to the Mix blend); zero means the game is delivering its
        // vibration some other way - as haptic audio on ch3/4, for instance.
        case 0x3d: { extern volatile uint8_t g_rumble_peak_l; const uint8_t v = g_rumble_peak_l; g_rumble_peak_l = 0; return write_config_value(buffer, bufsize, v); }
        case 0x3e: { extern volatile uint8_t g_rumble_peak_r; const uint8_t v = g_rumble_peak_r; g_rumble_peak_r = 0; return write_config_value(buffer, bufsize, v); }
        // Rumble-related flags the host requested since the last read: bit0
        // EnableRumbleEmulation, bit1 UseRumbleNotHaptics, bit2 Improved.
        case 0x3f: { extern volatile uint8_t g_rumble_flags_seen; const uint8_t v = g_rumble_flags_seen; g_rumble_flags_seen = 0; return write_config_value(buffer, bufsize, v); }
        case 0x56: return write_config_value(buffer, bufsize, config.effect_leak_max_burst);
        case 0x57: return write_config_value(buffer, bufsize, config.ce_r2_enable);
        case 0x58: return write_config_value(buffer, bufsize, config.ce_r2_condition);
        case 0x59: return write_config_value(buffer, bufsize, config.ce_r2_thresh);
        case 0x5a: return write_config_value(buffer, bufsize, config.ce_r2_rate);
        case 0x5b: return write_config_value(buffer, bufsize, config.ce_r2_state_count);
        case 0x5c: return write_config_value(buffer, bufsize, config.ce_l2_enable);
        case 0x5d: return write_config_value(buffer, bufsize, config.ce_l2_condition);
        case 0x5e: return write_config_value(buffer, bufsize, config.ce_l2_thresh);
        case 0x5f: return write_config_value(buffer, bufsize, config.ce_l2_rate);
        case 0x60: return write_config_value(buffer, bufsize, config.ce_l2_state_count);
        case 0x61: return write_config_value(buffer, bufsize, config.ce_r2_yield);
        case 0x62: return write_config_value(buffer, bufsize, config.ce_l2_yield);
        case 0x44: return write_config_value(buffer, bufsize, config.at_kick_style);
        case 0x3c: { extern volatile uint8_t g_diag_at_env; return write_config_value(buffer, bufsize, (uint8_t)g_diag_at_env); }
        case 0x35: { extern volatile uint16_t g_diag_gyro; return write_config_value(buffer, bufsize, (uint16_t)g_diag_gyro); }
        case 0x36: { extern volatile uint8_t g_diag_synth; return write_config_value(buffer, bufsize, (uint8_t)g_diag_synth); }
        case 0x37: { extern volatile uint16_t g_diag_ch01_peak; return write_config_value(buffer, bufsize, (uint16_t)g_diag_ch01_peak); }
        case 0x38: { extern volatile uint16_t g_diag_ch23_peak; return write_config_value(buffer, bufsize, (uint16_t)g_diag_ch23_peak); }
        // DualSense battery, from the controller's input report (byte 52): low
        // nibble = level 0-10, high nibble = charge state (0 discharging, 1
        // charging, 2 full). A live value, not cleared on read; stale while the
        // controller is disconnected, so the portal only shows it when connected.
        case 0x68: { extern uint8_t interrupt_in_data[63]; return write_config_value(buffer, bufsize, (uint8_t)interrupt_in_data[52]); }
        // Auto-haptics activity + level meters (peak-hold, cleared on read):
        //   0x69 frames delivered on the audio-out endpoint (bridge active?)
        //   0x6a derived-haptic OUTPUT peak the DSP is generating (0-255)
        //   0x6b audio INPUT peak on ch0/1, the DSP source (0-255)
        case 0x69: { extern volatile uint16_t g_ah_frames;   const uint16_t v = g_ah_frames;   g_ah_frames = 0;   return write_config_value(buffer, bufsize, v); }
        case 0x6a: { extern volatile uint8_t  g_ah_out_peak; const uint8_t  v = g_ah_out_peak; g_ah_out_peak = 0; return write_config_value(buffer, bufsize, v); }
        case 0x6b: { extern volatile uint8_t  g_ah_in_peak;  const uint8_t  v = g_ah_in_peak;  g_ah_in_peak = 0;  return write_config_value(buffer, bufsize, v); }
        // Read-only firmware version (no write handlers on purpose).
        case 0x7d: return write_config_value(buffer, bufsize, FW_VER_MAJOR);
        case 0x7e: return write_config_value(buffer, bufsize, FW_VER_MINOR);
        case 0x7f: return write_config_value(buffer, bufsize, FW_VER_PATCH);
        case 0x20: { extern volatile uint16_t g_diag_bytes_read; return write_config_value(buffer, bufsize, (uint16_t)g_diag_bytes_read); }
        case 0x21: { extern volatile uint8_t g_diag_actual_ch; return write_config_value(buffer, bufsize, (uint8_t)g_diag_actual_ch); }
        case 0x22: { int8_t rssi = 0; bt_get_signal_strength(&rssi); return write_config_value(buffer, bufsize, (uint8_t)rssi); }
        default:
            printf("[CMD] Unknown config field id: 0x%02X\n", field_id);
            return false;
    }
}

static bool get_config_field(uint8_t field_id, uint8_t *buffer, uint16_t bufsize) {
    return get_config_field_from(get_config(), field_id, buffer, bufsize);
}

// CMD 0x1B has its own namespace; field id 0x1B remains unchanged.
static void pico_power_command(const uint8_t *buffer, uint16_t bufsize) {
    uint8_t reply[63]{};
    reply[0] = 0x66; reply[1] = 0x1b; reply[2] = 0x01;
    reply[3] = buffer && bufsize ? buffer[0] : 0xff;
    reply[4] = 1; // protocol version
    if (buffer && bufsize && buffer[0] == 0) {
        reply[2] = 0; // read-only capability/status query
    } else if (buffer && bufsize >= 3 && buffer[0] == 1 &&
               buffer[1] == 0x53 && buffer[2] == 0x4c) {
        manual_power_request_host_sleep();
        reply[2] = 0; // accepted, not a guarantee that standby has completed
    }
    reply[5] = static_cast<uint8_t>(manual_power_state());
    reply[6] = static_cast<uint8_t>(manual_power_error());
    reply[7] = (bt_is_connected() ? 1 : 0) | (bt_is_ready() ? 2 : 0) |
               (config_activation_save_pending() ? 4 : 0) | 8; // physical-key wake only
    pico_settings_reply.assign(reply, reply + sizeof(reply));
}

static bool profile_save_guard_matches(const uint8_t *guard) {
    uint8_t slot;
    bool edited;
    active_profile_get(slot, edited, nullptr);
    const uint32_t token[] = {config_revision(), config_checksum()};
    return slot == guard[0] && memcmp(guard + 1, token, sizeof(token)) == 0;
}

static void pico_cmd_reply_read(uint8_t report_id, const uint8_t *payload, uint16_t len) {
    if (report_id == 0x84 && payload && len >= 8 && payload[0] == 0x66 &&
        payload[1] == 0x1b && payload[2] == 0 && payload[3] == 1 && payload[4] == 1)
        manual_power_sleep_reply_read();
}

uint16_t pico_cmd_get_reply(uint8_t report_id, uint8_t *buffer, uint16_t reqlen) {
    if (report_id != 0x81 && report_id != 0x84) return 0;
    auto &reply = report_id == 0x81 ? pico_portal_reply : pico_settings_reply;
    const uint16_t n = reply.size() < reqlen ? reply.size() : reqlen;
    if (n == 0) return 0;
    memcpy(buffer, reply.data(), n);
    if (report_id == 0x81) reply.clear();
    pico_cmd_reply_read(report_id, buffer, n);
    return n;
}

static void echo_settings_write_tag(uint8_t *reply, const uint8_t *payload, uint16_t length) {
    if (length >= 61) memcpy(reply + 59, payload + 57, 4);
}

void pico_cmd_set(uint8_t cmd_id, uint8_t const *buffer, uint16_t bufsize) {
    // Writes, capture sessions and deliberate reconnects extend awake time.
    // Read-only polling must not prevent standby forever.
    switch (cmd_id) {
        case 0x01: case 0x02: case 0x03: case 0x07:
        case 0x08: case 0x09: case 0x0b: case 0x0d:
        case 0x11: case 0x13: case 0x18: case 0x19: case 0x1a: case 0x28: case 0x29:
            manual_power_note_activity(60000);
            break;
        default: break;
    }
    // 0x01 update config field in variable: field_id + typed value
    // 0x02 write config to flash
    // 0x03 reconnect tinyusb device;
    // 0x04 query config field: field_id (0x00 = config_version)

    switch (cmd_id) {
        case 0x01: {
#if ENABLE_VERBOSE
            printf("[CMD] Enter config set func\n");
#endif
            bool success = false;
            if (bufsize < 1) {
                printf("[CMD] Config set missing field id\n");
            } else {
                const uint8_t field_id = buffer[0];
                success = set_config_field(field_id, buffer + 1, bufsize - 1);
                if (!success) {
                    printf("[CMD] Config set failed, field id: 0x%02X\n", field_id);
                }
            }
            uint8_t buf[63]{};
            buf[0] = 0x66;
            buf[1] = 0x01;
            buf[2] = success ? 0x00 : 0x01;
            pico_portal_reply.assign(buf, buf + sizeof(buf));
            break;
        }
        case 0x02: {
            // Optional request tag distinguishes this completion from a stale reply.
            uint8_t reply[63]{0x66, 0x02, 0xfe, 1};
            if (bufsize >= 4) memcpy(reply + 4, buffer, 4);
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            const bool guarded = bufsize >= 15 && buffer[4] == 'S' && buffer[5] == '1';
            if (guarded && !profile_save_guard_matches(buffer + 6)) reply[2] = 3;
            else reply[2] = config_save() ? 0 : 2;
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }
        case 0x03: {
            printf("[CMD] Enter tud reconnect func\n");
            // Keep the detach interval while servicing the main loop.
            // 250 ms, matching restore_full_usb_identity() in bt.cpp. v1.18.12
            // found 60 ms sat under the USB 100 ms port debounce and some hosts
            // never registered the disconnect at all; this path was raised only
            // to 150 ms, leaving 50 ms of margin on the one re-enumeration every
            // profile switch uses. When a switch drops an interface - turning
            // gyro-mouse off, or disabling the last mouse macro - a missed
            // disconnect means the host keeps the old descriptor and the mouse
            // lingers until something else forces a real re-enumeration.
            usb_schedule_reconnect();
            break;
        }
        case 0x04: {
            printf("[CMD] get config field\n");
            uint8_t buf[63]{};
            buf[0] = 0x66;
            buf[1] = 0x04;
            if (bufsize < 1) {
                printf("[CMD] Config get missing field id\n");
                buf[2] = 0xff;
            } else {
                const uint8_t field_id = buffer[0];
                buf[2] = field_id;
                if (!get_config_field(field_id, buf + 3, sizeof(buf) - 3)) {
                    buf[2] = 0xff;
                    buf[3] = field_id;
                    buf[4] = 1; // Unsupported field (distinct from a missing ID).
                    printf("[CMD] Config get failed, field id: 0x%02X\n", field_id);
                }
            }
            pico_portal_reply.assign(buf, buf + sizeof(buf));
            break;
        }
        case 0x05: {
            printf("[CMD] get firmware version\n");
            uint8_t buf[63]{};
            buf[0] = 0x66;
            buf[1] = 0x05;
            const auto len = std::min(strlen(PICO_PROGRAM_VERSION_STRING), sizeof(buf) - 2);
            memcpy(buf + 2, PICO_PROGRAM_VERSION_STRING, len);
            constexpr char build[] = "ID1" DS5_BUILD_ID;
            static_assert(sizeof(build) <= 31);
            if (len < 30) memcpy(buf + 32, build, sizeof(build));
            pico_portal_reply.assign(buf, buf + sizeof(buf));
            break;
        }
        case 0x06: {
            printf("[CMD] get signal strength\n");
            uint8_t buf[63]{};
            buf[0] = 0x66;
            buf[1] = 0x06;
            // [-128,0]
            int8_t rssi = 0;
            bt_get_signal_strength(&rssi);
            buf[2] = rssi;
            // byte 3: real audio gating state, for the config UI to display.
            //   bit7 = valid marker
            //   bit0 = controller mic actually streaming (host opened it AND !disable_mic)
            //   bit1 = controller speaker actually driven (host opened it AND !disable_speaker)
            uint8_t flags = 0x80;
            if (audio_mic_active()) flags |= 0x01;
            if (spk_active && !get_config().disable_speaker) flags |= 0x02;
            buf[3] = flags;
            pico_portal_reply.assign(buf, buf + sizeof(buf));
            break;
        }
        case 0x07: {
            // Reboot into BOOTSEL (USB mass-storage bootloader) so the dongle can be
            // reflashed from the host without the physical BOOTSEL button. The
            // controller's enumeration is unchanged -- this is just a host command.
            // (awalol ships this commented out for security; enabled for personal use.)
            printf("[CMD] Reboot to BOOTSEL (USB bootloader)\n");
            sleep_ms(50);
            reset_usb_boot(0, 0); // noreturn
            break;
        }
        case 0x08: {
            // Save current config to profile slot. Payload: [slot_idx, name...(<=16)]
            // A slot save erases+programs a whole flash sector with interrupts
            // disabled, stalling USB for a moment. Post a PENDING reply (status
            // 0xFE) first so the host can never read a stale reply from an
            // earlier command as this one's result; the real reply overwrites
            // it when the work is done.
            printf("[CMD] save profile slot\n");
            { uint8_t pend[63]{}; pend[0]=0x66; pend[1]=0x08; pend[2]=0xFE;
              if (bufsize >= 1) pend[3] = buffer[0];
              echo_settings_write_tag(pend, buffer, bufsize);
              pico_settings_reply.assign(pend, pend + sizeof(pend)); }
            uint8_t buf[63]{};
            buf[0] = 0x66; buf[1] = 0x08; buf[2] = 0x01; // default: fail
            if (bufsize >= 1 && buffer[0] < SLOT_COUNT) {
                const uint8_t idx = buffer[0];
                const uint8_t nlen = (bufsize > 1) ? (uint8_t)std::min<uint16_t>(bufsize - 1, SLOT_NAME_LEN) : 0;
                // Tagged clients may write a slot without selecting it.
                const bool preserve_active = bufsize >= 61 && buffer[17] == 1;
                const bool guarded = bufsize >= 61 && buffer[18] == 'S' && buffer[19] == '1';
                const bool check_catalog = guarded && buffer[29] == 'C' && buffer[30] == '1';
                uint32_t expected_catalog = 0;
                if (check_catalog) memcpy(&expected_catalog, buffer + 31, sizeof(expected_catalog));
                if ((guarded && !profile_save_guard_matches(buffer + 20)) ||
                    (check_catalog && expected_catalog != slot_catalog_revision())) buf[2] = 3;
                else if (slot_save(idx, buffer + 1, nlen, !preserve_active)) buf[2] = 0x00;
                buf[3] = idx;
            }
            echo_settings_write_tag(buf, buffer, bufsize);
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }
        case 0x09: {
            // Activate profile slot. Payload: [slot_idx]
            // Reply: 0x66 0x09 status idx needs_reenum
            // needs_reenum=1 means the caller should send cmd 0x03 (USB reconnect)
            // for descriptor-level settings to take effect.
            printf("[CMD] activate profile slot\n");
            // Slot replies live on report 0x84, NOT 0x81: the config portal (a
            // SEPARATE browser process from the slot-activate page) polls 0x81
            // every second for diagnostics, and each poll consumes the shared
            // 0x81 buffer - clobbering a slot reply before the slot page reads it
            // ("no reply (timeout)" though the activation applied). 0x84 is
            // declared in the HID descriptor (both DS and DSE) and is untouched
            // by DS-native and PS-app profile passthrough, so the portal poll can
            // never collide with it. (0x82 was WRONG: its descriptor size is 9 bytes -> USB buffer overflow on read.)
            { uint8_t pend[63]{}; pend[0]=0x66; pend[1]=0x09; pend[2]=0xFE;
              if (bufsize >= 1) pend[3] = buffer[0];
              pico_settings_reply.assign(pend, pend + sizeof(pend)); }
            uint8_t buf[63]{};
            buf[0] = 0x66; buf[1] = 0x09; buf[2] = 0x01;
            if (bufsize >= 1 && buffer[0] < SLOT_COUNT) {
                bool reenum = false;
                uint8_t stage = 0;
                const uint8_t res = slot_activate(buffer[0], reenum, stage);
                if (res == 1)      buf[2] = 0x00; // activated + persisted
                else if (res == 2) buf[2] = 0x02; // ACTIVATED, persist deferred
                buf[4] = reenum ? 0x01 : 0x00;
                buf[5] = stage; // 0 none, 1 bad idx, 2 slot unreadable, 3 persist failed
                buf[3] = buffer[0];
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf)); // 0x82: collision-free (see above)
            break;
        }
        case 0x0a: {
            // Read profile slot info. Payload: [slot_idx]
            // Reply: 0x66 0x0a status idx valid cfg_version name[16]
            printf("[CMD] read profile slot info\n");
            { uint8_t pend[63]{}; pend[0]=0x66; pend[1]=0x0a; pend[2]=0xFE;
              if (bufsize >= 1) pend[3] = buffer[0];
              pico_settings_reply.assign(pend, pend + sizeof(pend)); }
            uint8_t buf[63]{};
            buf[0] = 0x66; buf[1] = 0x0a; buf[2] = 0x01;
            if (bufsize >= 1 && buffer[0] < SLOT_COUNT) {
                uint8_t valid = 0, ver = 0;
                uint8_t name[SLOT_NAME_LEN]{};
                if (slot_info(buffer[0], name, valid, ver)) {
                    buf[2] = 0x00;
                    buf[4] = valid;
                    buf[5] = ver;
                    memcpy(buf + 6, name, SLOT_NAME_LEN);
                    memcpy(buf + 22, "SLT1", 4);
                    memcpy(buf + 26, "SBR1", 4);
                    const uint32_t revision = slot_catalog_revision();
                    memcpy(buf + 30, &revision, sizeof(revision));
                }
                buf[3] = buffer[0];
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x0d: {
            // READ one field FROM A SLOT (for backup/export). Payload: [slot, fid].
            // Loads the slot body to a scratch config and returns that field via the
            // same getter the live editor uses, so an export reads exactly what a
            // live read would. Reply: 0x66 0x0d status slot fid <value bytes>.
            // status: 0x00 ok, 0x01 empty/unreadable slot, 0x02 bad field.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x0d; buf[2] = 0x01;
            if (bufsize >= 2 && buffer[0] < SLOT_COUNT) {
                buf[3] = buffer[0]; buf[4] = buffer[1];
                Config_body sb{};
                if (slot_load_body(buffer[0], sb)) {
                    uint8_t val[8]{};
                    if (get_config_field_from(sb, buffer[1], val, sizeof(val))) {
                        buf[2] = 0x00;
                        memcpy(buf + 5, val, sizeof(val));
                    } else {
                        buf[2] = 0x02; // unknown field id
                    }
                }
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf)); // 0x84: portal 0x81 poll can't clobber backup reads
            break;
        }

        case 0x0e: {
            // READ effect-capture history (monitor). Payload: [trig, slot].
            // trig 0=R2, 1=L2; slot 0=newest. Reply: 0x66 0x0e status trig slot <11 bytes>.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x0e; buf[2] = 0x01;
            if (bufsize >= 2 && buffer[0] <= 1) {
                buf[3] = buffer[0]; buf[4] = buffer[1];
                uint8_t eff[11]{};
                extern bool get_effect_history(uint8_t trig, uint8_t slot, uint8_t out[11]);
                if (get_effect_history(buffer[0], buffer[1], eff)) {
                    buf[2] = 0x00;
                    memcpy(buf + 5, eff, 11);
                }
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x11: {
            // WRITE a custom-effect state (raw bytes) into the LIVE config.
            // Payload: [trig(0=R2,1=L2), state(0=A,1=B), <11 effect bytes>].
            // Reply: 0x66 0x11 status trig state. Stored verbatim (no decode).
            // Payload: [trig, idx(0..5), <11 bytes>, (optional) dt_lo, dt_hi].
            // dt = per-state hold in ms for TIMELINE replay; absent/0 = rate mode.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x11; buf[2] = 0x01;
            if (bufsize >= 13 && buffer[0] <= 1 && buffer[1] <= 4) {
                Config_body nc = get_config();
                uint8_t *dst = (buffer[0] == 0) ? nc.ce_r2_states[buffer[1]]
                                                : nc.ce_l2_states[buffer[1]];
                memcpy(dst, buffer + 2, 11);
                uint16_t dt = (bufsize >= 15)
                    ? (uint16_t)(buffer[13] | ((uint16_t)buffer[14] << 8)) : 0;
                if (buffer[0] == 0) nc.ce_r2_dt[buffer[1]] = dt;
                else                nc.ce_l2_dt[buffer[1]] = dt;
                set_config(nc);
                buf[2] = 0x00; buf[3] = buffer[0]; buf[4] = buffer[1];
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x12: {
            // READ a custom-effect state (raw bytes) from the LIVE config.
            // Payload: [trig, state]. Reply: 0x66 0x12 status trig state <11 bytes>.
            // Reply: 0x66 0x12 status trig idx <11 bytes> dt_lo dt_hi
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x12; buf[2] = 0x01;
            if (bufsize >= 2 && buffer[0] <= 1 && buffer[1] <= 4) {
                const Config_body &c = get_config();
                const uint8_t *src = (buffer[0] == 0) ? c.ce_r2_states[buffer[1]]
                                                      : c.ce_l2_states[buffer[1]];
                uint16_t dt = (buffer[0] == 0) ? c.ce_r2_dt[buffer[1]] : c.ce_l2_dt[buffer[1]];
                buf[2] = 0x00; buf[3] = buffer[0]; buf[4] = buffer[1];
                memcpy(buf + 5, src, 11);
                buf[16] = (uint8_t)(dt & 0xFF); buf[17] = (uint8_t)(dt >> 8);
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x13: {
            // TIMELINE record arm/stop. Payload: [1=arm, 0=stop]. While armed the
            // firmware logs every trigger-FFB change (incl. Off) with held-durations.
            // Reply: 0x66 0x13 0x00 armed.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x13; buf[2] = 0x00;
            extern void tl_set_armed(bool on);
            const bool arm = (bufsize >= 1 && buffer[0] != 0);
            tl_set_armed(arm);
            buf[3] = arm ? 1 : 0;
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x14: {
            // READ a recorded timeline entry. Payload: [trig, idx].
            // Reply: 0x66 0x14 status trig idx count dt_lo dt_hi <11 bytes>.
            // status 0x01 with count set = idx out of range (use count to iterate).
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x14; buf[2] = 0x01;
            if (bufsize >= 2 && buffer[0] <= 1) {
                extern bool tl_read(uint8_t trig, uint8_t idx, uint8_t out[11],
                                    uint16_t *dt, uint8_t *count);
                uint8_t eff[11]{}; uint16_t dt = 0; uint8_t count = 0;
                const bool ok = tl_read(buffer[0], buffer[1], eff, &dt, &count);
                buf[3] = buffer[0]; buf[4] = buffer[1]; buf[5] = count;
                if (ok) {
                    buf[2] = 0x00;
                    buf[6] = (uint8_t)(dt & 0xFF); buf[7] = (uint8_t)(dt >> 8);
                    memcpy(buf + 8, eff, 11);
                }
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x16: {
            // Read the wake diagnostics counters (RAM only, reset at boot).
            // Reply: 0x66 0x16 0x00 then the counters, little-endian.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x16; buf[2] = 0x00;
            const wake_diag_t &d = g_wake_diag;
            auto put16 = [&](int at, uint16_t v){ buf[at] = (uint8_t)(v & 0xFF); buf[at+1] = (uint8_t)(v >> 8); };
            put16(3,  d.suspend_cb_count);
            put16(5,  d.recovered_suspends);
            put16(7,  d.recovered_resumes);
            put16(9,  d.disconnect_attempts);
            put16(11, d.wake_attempts);
            put16(13, d.dcd_forced);
            put16(20, d.resume_reissues);
            const wake_cycle_t &c = g_wake_cycle;      // last sleep cycle
            buf[22] = c.requests; buf[23] = c.accepted; buf[24] = c.dcd;
            buf[25] = c.reissues; buf[26] = c.resumed;  buf[27] = c.key_sent;
            buf[28] = c.hid_waited; buf[29] = c.hid_timeout; buf[30] = c.end_state;
            buf[15] = d.last_remote_wakeup_en;
            buf[16] = d.last_disconnect_ok;
            buf[17] = d.last_wake_tud_ok;
            buf[18] = d.last_wake_host_suspended;
            buf[19] = wake_host_is_suspended() ? 1 : 0;
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x17: {
            // READ macro entry. Payload: [idx]. Reply: 0x66 0x17 status idx
            // <MacroEntry> <16-byte label>. Sized from sizeof(MacroRecord), so
            // the entry growing for motion gestures needed no change here - but
            // the PORTAL parses by fixed offsets and did.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x17; buf[2] = 0x01;
            MacroRecord rec{};
            if (bufsize >= 1 && buffer[0] == 0xFF) {
                // USED BITMAP. One round trip tells the portal which rows are
                // non-empty; sweeping all 32 entries to find that out cost ~2s
                // of HID traffic and blocked every other read behind it.
                uint32_t used = 0;
                for (uint8_t i2 = 0; i2 < MACRO_COUNT; ++i2) {
                    MacroRecord r2{};
                    if (!macro_get(i2, r2)) continue;
                    const bool empty = (r2.entry.chord == 0) && (r2.entry.gesture == 0) &&
                                       (r2.entry.keys[0] == 0) && (r2.entry.keys[1] == 0) &&
                                       (r2.entry.keys[2] == 0) && (r2.entry.keys[3] == 0);
                    if (!empty) used |= (1u << i2);
                }
                buf[2] = 0x00; buf[3] = 0xFF;
                memcpy(buf + 4, &used, sizeof(used));
                pico_settings_reply.assign(buf, buf + sizeof(buf));
                break;
            }
            if (bufsize >= 1 && macro_get(buffer[0], rec)) {
                buf[2] = 0x00; buf[3] = buffer[0];
                memcpy(buf + 4, &rec, sizeof(rec));
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x18: {
            // WRITE macro entry into the RAM image only. Payload:
            // [idx] <MacroEntry> <16-byte label>. Nothing reaches flash until
            // 0x19, so saving a 32-row list costs ONE erase, not 32.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x18; buf[2] = 0x01;
            if (bufsize >= 1 + sizeof(MacroRecord)) {
                MacroRecord rec{};
                memcpy(&rec, buffer + 1, sizeof(rec));
                if (macro_set_entry(buffer[0], rec)) { buf[2] = 0x00; buf[3] = buffer[0]; }
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x19: {
            // COMMIT the RAM image to the macro sector.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x19;
            buf[2] = macro_commit() ? 0x00 : 0x01;
            echo_settings_write_tag(buf, buffer, bufsize);
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x1a: {
            // SUSPEND/RESUME macro firing for the portal's record mode. Without
            // this, recording a chord that matches an already-enabled macro
            // types its combo into the portal while the user is capturing it.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x1a; buf[2] = 0x00;
            const bool on = (bufsize >= 1) && (buffer[0] != 0);
            if (!macro_suspend_legacy(on)) buf[2] = 1;
            buf[3] = on ? 1 : 0;
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x1b: {
            pico_power_command(buffer, bufsize);
            break;
        }

        case 0x1c: {
            // Device standby policy. [0] reads; [1, mode] writes and saves.
            uint8_t reply[63]{0x66, 0x1c, 1, 1, 0};
            if (bufsize >= 1 && buffer[0] == 0) reply[2] = 0;
            else if (bufsize >= 2 && buffer[0] == 1 && buffer[1] <= 1) {
                reply[2] = device_set_auto_dormant(buffer[1] != 0) ? 0 : 2;
                if (reply[2] == 0) manual_power_note_activity();
                echo_settings_write_tag(reply, buffer, bufsize);
            }
            reply[4] = device_auto_dormant();
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x1e: {
            // Tagged snapshots and a volatile diagnostic lease.
            uint8_t reply[63]{0x66, 0x1e, 1, 1};
            if (bufsize >= 5) {
                reply[4] = buffer[0];
                memcpy(reply + 5, buffer + 1, 4);
                if (buffer[0] == 0) {
                    extern volatile uint16_t g_diag_ch01_peak, g_diag_ch23_peak;
                    extern volatile uint8_t g_diag_actual_ch;
                    reply[2] = 0;
                    reply[9] = (bt_is_connected() ? 1 : 0) | (bt_is_ready() && !bt_input_stale() ? 2 : 0) |
                        (audio_processing_active() ? 4 : 0) | (audio_haptics_stream_active() ? 8 : 0) |
                        (bt_signal_valid() ? 16 : 0);
                    reply[10] = usb_xinput_active();
                    reply[11] = get_config().auto_haptics_enable;
                    reply[12] = g_diag_actual_ch;
                    const uint16_t front = g_diag_ch01_peak, rear = g_diag_ch23_peak;
                    reply[13] = front; reply[14] = front >> 8;
                    reply[15] = rear; reply[16] = rear >> 8;
                    int8_t rssi = 0; bt_get_signal_strength(&rssi); reply[17] = rssi;
                    state_diagnostic_snapshot(reply + 18);
                    const uint32_t now = to_ms_since_boot(get_absolute_time());
                    memcpy(reply + 43, &now, 4);
                    extern uint16_t g_diag_rear_left_peak, g_diag_rear_right_peak;
                    extern uint32_t g_diag_usb_audio_blocks;
                    reply[47] = 1; // optional USB-audio diagnostic fields
                    memcpy(reply + 48, &g_diag_rear_left_peak, 2);
                    memcpy(reply + 50, &g_diag_rear_right_peak, 2);
                    memcpy(reply + 52, &g_diag_usb_audio_blocks, 4);
                    reply[56] = 1; // extended rumble test selectors
#if !DISABLE_SPEAKER_PROC
                    reply[57] = 1; // optional speaker pipeline counters
                    reply[58] = audio_diagnostic_route();
                    const auto &audio_cfg = get_config();
                    const bool mode_muted = (reply[11] == 1 && audio_cfg.auto_mute_mix) ||
                                            (reply[11] == 2 && audio_cfg.auto_mute_replace);
                    reply[9] |= 0x80 | (mute[0] ? 0x20 : 0) | (mode_muted ? 0x40 : 0);
#endif
                    const uint32_t haptics_packet = audio_diagnostic_haptics_packet();
                    reply[59] = 1; // optional quantized haptic packet peaks
                    reply[60] = haptics_packet;
                    reply[61] = haptics_packet >> 8;
                    reply[62] = (haptics_packet >> 16) | 2u; // tagged USB playback observation page
                } else if (buffer[0] == 1) {
                    reply[2] = 0; bt_diagnostic_snapshot(reply + 9);
#if !DISABLE_SPEAKER_PROC
                } else if (buffer[0] == 2) {
                    reply[2] = 0; audio_diagnostic_snapshot(reply + 9);
#endif
                } else if (buffer[0] == 3) {
                    reply[2] = 0; audio_diagnostic_usb_playback(reply + 9);
                } else if (buffer[0] == 6) {
                    reply[2] = 0; macro_snapshot(reply + 9);
                } else if (buffer[0] == 7) {
                    reply[2] = 0; bt_control_snapshot(reply + 9);
                } else if (buffer[0] >= 9 && buffer[0] <= 11) {
                    if (buffer[0] != 9) bt_scan_monitor(buffer[0] == 10);
                    reply[2] = 0; bt_scan_snapshot(reply + 9);
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }
        case 0x1f: {
            // Explicit short output tests; no profile or persistent setting writes.
            uint8_t reply[63]{0x66, 0x1f, 1, 1};
            if (bufsize >= 5) {
                reply[4] = buffer[0]; memcpy(reply + 5, buffer + 1, 4);
                if ((buffer[0] == 0 ||
                     (bt_is_ready() && !audio_processing_active() && get_config().auto_haptics_enable == 0 &&
                      manual_power_state() == ManualPowerState::Idle)) && state_output_test(buffer[0])) {
                    reply[2] = 0;
                    manual_power_note_activity(5000);
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }
        case 0x20: {
            uint8_t reply[63]{0x66, 0x20, 1, 1};
            if (bufsize >= 5) {
                reply[4] = buffer[0]; memcpy(reply + 5, buffer + 1, 4);
                if (buffer[0] == 0) { reply[2] = 0; reply[9] = 0x3f; }
                else if (buffer[0] == 1) {
                    manual_power_note_activity(1000);
                    reply[2] = audio_profile_chime() ? 0 : 2;
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }
        case 0x21: {
            // Device USB identity policy. Writes persist before any USB reconnect.
            uint8_t reply[63]{0x66, 0x21, 1, 1, 0};
            if (bufsize >= 1 && buffer[0] == 0) reply[2] = 0;
            else if (bufsize >= 2 && buffer[0] == 1 && buffer[1] <= 1) {
                reply[2] = device_set_usb_serial_hidden(buffer[1] != 0) ? 0 : 2;
                if (reply[2] == 0) manual_power_note_activity(60000);
                echo_settings_write_tag(reply, buffer, bufsize);
            }
            reply[4] = device_usb_serial_hidden();
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }
        case 0x1d: {
            // Dock disconnect policy. [0] reads; [1, enabled] writes and saves.
            uint8_t reply[63]{0x66, 0x1d, 1, 1, 0};
            if (bufsize >= 1 && buffer[0] == 0) reply[2] = 0;
            else if (bufsize >= 2 && buffer[0] == 1 && buffer[1] <= 1) {
                const bool enabling = buffer[1] != 0 && !device_disconnect_on_dock();
                reply[2] = device_set_disconnect_on_dock(buffer[1] != 0) ? 0 : 2;
                if (enabling && reply[2] == 0) bt_hold_dock_disconnect();
                echo_settings_write_tag(reply, buffer, bufsize);
            }
            reply[4] = device_disconnect_on_dock();
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x22: {
            // Read-only probe for the write-tag layout version.
            uint8_t reply[63]{0x66, 0x22, 0, 1, 15}; // preserve active, guarded saves, delete, catalog guard
            echo_settings_write_tag(reply, buffer, bufsize);
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x23: {
            // Version, operation, owner (LE32), per-request tag (4 bytes).
            uint8_t reply[63]{0x66, 0x23, 1};
            if (bufsize >= 10 && buffer[0] == 1) {
                memcpy(reply + 3, buffer, 10);
                const uint32_t owner = uint32_t(buffer[2]) | (uint32_t(buffer[3]) << 8) |
                                       (uint32_t(buffer[4]) << 16) | (uint32_t(buffer[5]) << 24);
                if (macro_pause_lease(buffer[1], owner)) {
                    reply[2] = 0;
                    if (buffer[1] != 3) manual_power_note_activity(60000);
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x24: {
            // Version, operation, request tag, attempt, revision, link, generation, sequence.
            uint8_t reply[63]{0x66, 0x24, 1};
            if (bufsize >= 26 && buffer[0] == 1) {
                memcpy(reply + 3, buffer, 6);
                uint32_t fields[5];
                memcpy(fields, buffer + 6, sizeof(fields));
                const uint32_t result = audio_rear_request(buffer[1], fields[0], fields[1],
                                                          fields[2], fields[3], fields[4]);
                if (result != 0) {
                    reply[2] = 0;
                    memcpy(reply + 9, &result, sizeof(result));
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x25: {
            // Version, operation, tag, expected revision/checksum, current and target route.
            static uint32_t rollback_token[2]{};
            static uint8_t rollback_route[3]{};
            static bool rollback_available = false;
            uint8_t reply[63]{0x66, 0x25, 1};
            if (bufsize >= 20 && buffer[0] == 1) {
                memcpy(reply + 3, buffer, 6);
                uint32_t expected[2];
                memcpy(expected, buffer + 6, sizeof(expected));
                const auto &cfg = get_config();
                const uint8_t current[] = {cfg.auto_haptics_enable, cfg.ah_dsp_source,
                                           cfg.auto_mute_replace};
                const uint8_t *target = buffer + 17;
                const bool idle = !spk_active && !audio_processing_active() &&
                                  !audio_haptics_stream_active() && bt_is_ready() &&
                                  !usb_xinput_active();
                const bool live_target = target[0] == 2 && target[1] == 1 && target[2] == 1 &&
                                         (current[0] != 1 || cfg.mix_native_level == 0);
                const bool mix_target = current[0] == 1 && cfg.mix_native_level > 0 &&
                                        current[1] == 1 && target[0] == 1 && target[1] == 0 &&
                                        target[2] == current[2];
                const auto operation = buffer[1];
                const bool can_rollback = operation == 2 && rollback_available &&
                    memcmp(expected, rollback_token, sizeof(expected)) == 0 &&
                    memcmp(target, rollback_route, sizeof(rollback_route)) == 0;
                if (idle && expected[0] == config_revision() && expected[1] == config_checksum() &&
                    memcmp(buffer + 14, current, sizeof(current)) == 0 &&
                    target[0] <= 2 && target[1] <= 1 && target[2] <= 1 &&
                    memcmp(current, target, sizeof(current)) != 0 &&
                    (can_rollback || (operation == 1 && (live_target || mix_target)))) {
                    Config_body updated = cfg;
                    updated.auto_haptics_enable = target[0];
                    updated.ah_dsp_source = target[1];
                    updated.auto_mute_replace = target[2];
                    set_config(updated);
                    reply[2] = 0;
                    const uint32_t applied[] = {config_revision(), config_checksum()};
                    rollback_available = operation == 1;
                    if (rollback_available) {
                        memcpy(rollback_token, applied, sizeof(applied));
                        memcpy(rollback_route, current, sizeof(current));
                    }
                    memcpy(reply + 9, applied, sizeof(applied));
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x26: {
            static uint32_t rollback_token[2]{};
            static uint8_t rollback_intensity = 0;
            static bool rollback_available = false;
            uint8_t reply[63]{0x66, 0x26, 1};
            if (bufsize >= 16 && buffer[0] == 1) {
                memcpy(reply + 3, buffer, 6);
                uint32_t expected[2];
                memcpy(expected, buffer + 6, sizeof(expected));
                const auto &cfg = get_config();
                const auto current = cfg.auto_haptics_gain;
                const auto target = buffer[15];
                const auto operation = buffer[1];
                const bool apply = operation == 1 && target < current;
                const bool rollback = operation == 2 && rollback_available &&
                    target == rollback_intensity && memcmp(expected, rollback_token, sizeof(expected)) == 0;
                if ((apply || rollback) && current <= 200 && target <= 200 && target != current &&
                    buffer[14] == current && expected[0] == config_revision() &&
                    expected[1] == config_checksum() && cfg.auto_haptics_enable == 2 &&
                    cfg.ah_dsp_source == 1 && cfg.auto_mute_replace == 1 && !spk_active &&
                    !audio_processing_active() && !audio_haptics_stream_active() && bt_is_ready() &&
                    !usb_xinput_active() && audio_rear_idle_for_settings()) {
                    Config_body updated = cfg;
                    updated.auto_haptics_gain = target;
                    set_config(updated);
                    const uint32_t applied[] = {config_revision(), config_checksum()};
                    rollback_available = apply;
                    if (apply) {
                        rollback_intensity = current;
                        memcpy(rollback_token, applied, sizeof(applied));
                    }
                    reply[2] = 0;
                    memcpy(reply + 9, applied, sizeof(applied));
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x67: {
            // Read the currently-loaded profile (set by slot_activate /
            // slot_save - so it reflects loads from the portal AND the automation).
            // Reply: 0x66 0x67 status active_slot(0xFF=none/unknown) edited name[16]
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x67; buf[2] = 0x00;
            uint8_t slot; bool edited; uint8_t nm[SLOT_NAME_LEN];
            active_profile_get(slot, edited, nm);   // slot=0xFF when nothing tracked
            buf[3] = slot;
            buf[4] = edited ? 1 : 0;
            memcpy(buf + 5, nm, SLOT_NAME_LEN);
            buf[21] = macro_uses_mute_button() ? 2 : 1; // 0 on older firmware (unsupported)
            // Optional state extension. Older clients ignore these trailing bytes.
            memcpy(buf + 22, "SLP2", 4);
            const auto &cfg = get_config();
            buf[26] = cfg.auto_haptics_enable;
            buf[27] = cfg.mix_native_level;
            buf[28] = cfg.ah_dsp_source;
            memcpy(buf + 29, "REV1", 4); // Advertise support even without a token request.
            if (bufsize >= 6 && buffer[0] == 'R' && buffer[1] == '1') {
                const uint32_t revision = config_revision();
                const uint32_t checksum = config_checksum();
                memcpy(buf + 33, &revision, sizeof(revision));
                memcpy(buf + 37, &checksum, sizeof(checksum));
                memcpy(buf + 41, buffer + 2, 4);
            }
            // Optional speaker auto-mute flags. Zero in older firmware means unknown.
            buf[45] = 0xA0 | (cfg.auto_mute_mix ? 1 : 0) | (cfg.auto_mute_replace ? 2 : 0);
            memcpy(buf + 46, "SLT1", 4);
            const uint32_t slot_revision = slot_catalog_revision();
            memcpy(buf + 50, &slot_revision, sizeof(slot_revision));
            memcpy(buf + 54, "BWR1", 4);
            // Keep metadata replies on 0x81; 0x84 carries slot commands.
            pico_portal_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x15: {
            // READ a custom-effect state FROM A SLOT (for backup/export), without
            // activating it. The raw effect bytes live in the slot's Config_body but
            // are arrays, not scalar fields, so the field-by-field export at 0x0d
            // cannot see them - which is why slot backups used to lose every custom
            // effect. Payload: [slot, trig, idx]. Reply:
            //   0x66 0x15 status slot trig idx dt_lo dt_hi <11 bytes>
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x15; buf[2] = 0x01;
            if (bufsize >= 3 && buffer[0] < SLOT_COUNT && buffer[1] <= 1 && buffer[2] <= 4) {
                buf[3] = buffer[0]; buf[4] = buffer[1]; buf[5] = buffer[2];
                Config_body sb{};
                if (slot_load_body(buffer[0], sb)) {
                    const uint8_t *src = (buffer[1] == 0) ? sb.ce_r2_states[buffer[2]]
                                                          : sb.ce_l2_states[buffer[2]];
                    const uint16_t dt = (buffer[1] == 0) ? sb.ce_r2_dt[buffer[2]]
                                                         : sb.ce_l2_dt[buffer[2]];
                    buf[2] = 0x00;
                    buf[6] = (uint8_t)(dt & 0xFF); buf[7] = (uint8_t)(dt >> 8);
                    memcpy(buf + 8, src, 11);
                }
            }
            pico_settings_reply.assign(buf, buf + sizeof(buf));
            break;
        }

        case 0x27: {
            // Read-only catalog page: three [valid, name[16]] rows from one revision.
            uint8_t reply[63]{0x66, 0x27, 1};
            if (bufsize >= 4 && buffer[0] < SLOT_COUNT) {
                const uint8_t start = buffer[0];
                const uint8_t count = std::min<uint8_t>(3, SLOT_COUNT - start);
                const uint32_t revision = slot_catalog_revision();
                reply[2] = 0;
                reply[3] = start;
                reply[4] = count;
                memcpy(reply + 5, &revision, sizeof(revision));
                memcpy(reply + 60, buffer + 1, 3);
                for (uint8_t i = 0; i < count; ++i) {
                    uint8_t version;
                    auto *row = reply + 9 + i * (1 + SLOT_NAME_LEN);
                    if (!slot_info(start + i, row + 1, row[0], version)) {
                        reply[2] = 1;
                        break;
                    }
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x28: {
            uint8_t reply[63]{0x66, 0x28, 1};
            if (bufsize >= 61) {
                const uint8_t idx = buffer[0];
                uint32_t expected_revision;
                memcpy(&expected_revision, buffer + 1, sizeof(expected_revision));
                reply[3] = idx;
                memcpy(reply + 59, buffer + 57, 4);
                if (expected_revision != slot_catalog_revision()) reply[2] = 3;
                else if (slot_delete(idx)) reply[2] = 0;
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x29: {
            // Bulk stored fields: [slot, count, field IDs..., padding, tag[4]].
            // Load once per request and never apply the stored body to live settings.
            uint8_t reply[63]{0x66, 0x29, 1};
            constexpr uint8_t tag_offset = 59;
            if (bufsize >= 61) {
                const uint8_t slot = buffer[0];
                const uint8_t count = buffer[1];
                reply[3] = slot;
                memcpy(reply + tag_offset, buffer + 57, 4);
                Config_body stored{};
                if (count && count <= 55 && slot_load_body(slot, stored)) {
                    const uint32_t revision = slot_catalog_revision();
                    memcpy(reply + 5, &revision, sizeof(revision));
                    size_t out = 9;
                    for (uint8_t i = 0; i < count; ++i) {
                        const uint8_t fid = buffer[2 + i];
                        uint8_t value[8]{};
                        if (!get_config_field_from(stored, fid, value, sizeof(value))) break;
                        const uint8_t len = g_last_field_len;
                        if (out + 2 + len > tag_offset) break;
                        reply[out++] = fid;
                        reply[out++] = len;
                        memcpy(reply + out, value, len);
                        out += len;
                        ++reply[4];
                    }
                    if (reply[4] == count) reply[2] = 0;
                }
            }
            pico_settings_reply.assign(reply, reply + sizeof(reply));
            break;
        }

        case 0x0b: {
            // BULK set config fields. Payload: [n, then n x (fid, len, value_bytes)].
            // All entries land in ONE config copy followed by ONE live apply - a
            // full-profile apply drops from ~60 feature-report round-trips (each a
            // USB transaction + portal-side settle) to a handful of packed chunks.
            // Reply: 0x66 0x0b status applied_count (zero entries on failure).
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x0b; buf[2] = 0x01;
            if (bufsize >= 1) {
                Config_body nc = get_config();
                const bool guarded = (buffer[0] & 0x80) != 0;
                const uint8_t n = buffer[0] & 0x7f;
                uint16_t off = guarded ? 6 : 1;
                bool ok = bufsize >= off;
                if (guarded && ok) {
                    uint8_t slot;
                    bool edited;
                    active_profile_get(slot, edited, nullptr);
                    const uint32_t revision = config_revision();
                    ok = slot == buffer[1] && memcmp(buffer + 2, &revision, sizeof(revision)) == 0;
                    if (!ok) buf[2] = 3;
                }
                for (uint8_t i2 = 0; i2 < n && ok; ++i2) {
                    if ((uint16_t)(off + 2) > bufsize) { ok = false; break; }
                    const uint8_t fid = buffer[off];
                    const uint8_t len = buffer[off + 1];
                    // The LED test has an immediate side effect and stays scalar-only.
                    if (fid == 0x9e || len == 0 || (uint16_t)(off + 2 + len) > bufsize ||
                        !set_field_in(nc, fid, buffer + off + 2, len)) { ok = false; break; }
                    off += 2 + len;
                }
                if (ok) {
                    if (n) set_config(reinterpret_cast<const uint8_t *>(&nc), sizeof(nc));
                    buf[2] = 0x00;
                    buf[3] = n;
                }
            }
            pico_portal_reply.assign(buf, buf + sizeof(buf));
            break;
        }
        case 0x0c: {
            // BULK get config fields. Payload: [n, fid...]. Reply: 0x66 0x0c 0x00 n
            // then n x (fid, len, value_bytes) - the read-side twin of 0x0b, so a
            // full portal read is a few packets instead of ~60.
            uint8_t buf[63]{}; buf[0] = 0x66; buf[1] = 0x0c; buf[2] = 0x01;
            if (bufsize >= 1) {
                const uint8_t n = buffer[0];
                uint16_t out = 4; uint8_t done = 0; bool ok = true;
                for (uint8_t i2 = 0; i2 < n && ok; ++i2) {
                    if ((uint16_t)(1 + i2) >= bufsize) { ok = false; break; }
                    const uint8_t fid = buffer[1 + i2];
                    uint8_t tmp[8]{};
                    if (!get_config_field(fid, tmp, sizeof(tmp))) { ok = false; break; }
                    // Length comes from the type get_config_field actually wrote
                    // (see g_last_field_len). Previously a hand-maintained id ->
                    // length switch lived here and silently truncated any field
                    // whose id had not been added to it.
                    const uint8_t len = g_last_field_len;
                    if ((uint16_t)(out + 2 + len) > sizeof(buf)) { ok = false; break; }
                    buf[out] = fid; buf[out + 1] = len;
                    memcpy(buf + out + 2, tmp, len);
                    out += 2 + len;
                    done++;
                }
                if (ok) buf[2] = 0x00;
                buf[3] = done;
            }
            pico_portal_reply.assign(buf, buf + sizeof(buf));
            break;
        }
    }
}
