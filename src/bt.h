//
// Created by awalol on 2026/3/4.
//

#ifndef DS5_BRIDGE_BT_H
#define DS5_BRIDGE_BT_H

#include <cstdint>
#include <vector>

enum CHANNEL_TYPE {
    INTERRUPT,
    CONTROL
};

typedef void (*bt_data_callback_t)(CHANNEL_TYPE channel, uint8_t *data, uint16_t len);

int bt_init();
void bt_register_data_callback(bt_data_callback_t callback);
void controller_input_on_disconnect();
void bt_send_packet(uint8_t *data, uint16_t len);
void bt_send_control(uint8_t *data, uint16_t len);
void bt_power_off_controller();
void bt_macro_power_off_task(bool requested);
bool bt_disconnect();
void bt_rollback_pending_pairing();
void bt_note_gyro_activity();
void bt_hold_dock_disconnect();
bool bt_dock_disconnect_held();
bool bt_is_connected();
bool bt_is_ready();
void bt_scan_monitor(bool enable);
void bt_scan_snapshot(uint8_t *out);
bool bt_edge_connected();
bool bt_usb_features_pending();
void bt_usb_identity_task();
void bt_set_scan_idle();
void bt_set_scan_active();
void dse_unlock_task();
bool bt_dse_profiles_ready();
constexpr unsigned BT_INTERRUPT_PAYLOAD_MAX = 398;
bool bt_link_health_task(uint32_t now);
bool bt_input_stale();
bool bt_input_seen();
bool bt_radio_unresponsive(uint32_t now, bool paused);
void bt_write(const uint8_t *data, uint16_t len);
void bt_get_signal_strength(int8_t *rssi);
bool bt_signal_valid();
// A null destination only schedules the usual Bluetooth refresh, if needed.
uint16_t get_feature_data(uint8_t reportId, uint16_t len, uint8_t *buffer = nullptr);
void init_feature();
bool set_feature_data(uint8_t reportId, uint8_t* data,uint16_t len);
void bt_inquiring_led();
// BOOTSEL button actions, dispatched from button_functions.cpp.
void bt_bootsel_click_action();
void bt_bootsel_hold_action();
void bt_blacklist_persist_if_dirty();

#endif //DS5_BRIDGE_BT_H

// Core0 only: invalidate audio belonging to a closed stream.
void bt_discard_audio();
void bt_discard_speaker_audio();

bool bt_control_send(const uint8_t *data, uint16_t len);
void bt_control_snapshot(uint8_t *data);
void bt_diagnostic_snapshot(uint8_t *data); // 54 bytes at offset 9 of diagnostic page 1
