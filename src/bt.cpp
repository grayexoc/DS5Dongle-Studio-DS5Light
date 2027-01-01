//
// Created by awalol on 2026/3/4.
//

#include <algorithm>
#include <cstdio>
#include <cstring>
#include "bt.h"
#include "audio.h"
#include <queue>
#include <unordered_map>
#include <vector>
#include "btstack_event.h"
#include "btstack_run_loop.h"
#include "link_health.h"
#include "radio_policy.h"
#include "zero_gate.h"
#include "link_options.h"
#include "scan_probe.h"
#include "btstack_tlv.h"
#include "gap.h"
#include "l2cap.h"
#include "pico/cyw43_arch.h"
#include "utils.h"
#include "bsp/board_api.h"
#include "classic/sdp_server.h"
#include "config.h"
#include "battery_notify.h"
#include "usb.h"
#include "state_mgr.h"
#include "rumble_delivery.h"
#include "dse.h"
#include "wake.h"
#include "manual_power.h"
#include "input_buttons.h"
#include "pico/util/queue.h"
#if ENABLE_BATT_LED
#include "battery_led.h"
#endif
#include "hardware/sync.h"
#include "hardware/structs/ioqspi.h"
#include "hardware/structs/sio.h"
#include "pico/flash.h"
#if PICO_RP2350
#include "hardware/regs/sio.h"
#endif

#define MTU_CONTROL 672
#define MTU_INTERRUPT 672

using std::unordered_map;
using std::vector;
using std::queue;

static void hci_packet_handler(uint8_t packet_type, uint16_t channel, uint8_t *packet, uint16_t size);

static void l2cap_packet_handler(uint8_t packet_type, uint16_t channel, uint8_t *packet, uint16_t size);

static btstack_packet_callback_registration_t hci_event_callback_registration, l2cap_event_callback_registration;
static bd_addr_t current_device_addr;
static bool device_found = false;
struct PairingBackup {
    bd_addr_t address{};
    link_key_t saved{};
    link_key_type_t type{};
    bool valid = false;

    void begin(bd_addr_t peer) {
        bd_addr_copy(address, peer);
        valid = gap_get_link_key_for_bd_addr(peer, saved, &type);
    }
    void clear() {
        valid = false;
        memset(saved, 0, sizeof(saved));
    }
    void rollback() {
        if (!valid) return;
        link_key_t current{};
        link_key_type_t current_type{};
        if (!gap_get_link_key_for_bd_addr(address, current, &current_type) ||
            current_type != type || memcmp(current, saved, sizeof(saved)) != 0)
            gap_store_link_key_for_bd_addr(address, saved, type);
        clear();
    }
};
static PairingBackup pairing_backup;

void bt_rollback_pending_pairing() {
    pairing_backup.rollback();
}

static bool new_pair = false; // Outgoing ACL initiated by discovery.
bool bt_inquiring = false;

// LED triple-flash confirmation state for clear-all action
static int bt_clear_flash_toggles_remaining = 0;
static uint32_t bt_clear_flash_last_toggle_ms = 0;
// Persistent blacklist of controllers cleared by BOOTSEL hold. Survives
// power-cycles via BTstack TLV flash storage. Blocked at CONNECTION_REQUEST
// so PS-only auto-reconnect fails; INQUIRY_RESULT path is still allowed so
// the user can intentionally re-pair the controller in PS+Share mode, which
// removes that MAC from the blacklist on successful pair.
#define BT_BLACKLIST_TLV_TAG  ((uint32_t) 0x424C434B) // ASCII 'BLCK'
static bd_addr_t bt_cleared_addrs[NVM_NUM_LINK_KEYS];
static int bt_cleared_addrs_count = 0;
// Deferred-persist state: bt_blacklist_remove() sets bt_blacklist_dirty
// instead of writing flash inline (flash_safe_execute() blocks ~50ms with
// interrupts disabled and races with multicore + CYW43 SPI bus, breaking
// pair-completion audio and HID init). The main loop calls
// bt_blacklist_persist_if_dirty() once the connection is stable.
static bool bt_blacklist_dirty = false;
static uint32_t bt_blacklist_dirty_ms = 0;
static hci_con_handle_t acl_handle = HCI_CON_HANDLE_INVALID;
static uint16_t hid_control_cid;
static uint16_t hid_interrupt_cid;
static bt_data_callback_t bt_data_callback = nullptr;
static bool check_dse = true;
#if !ENABLE_SERIAL
static constexpr uint32_t usb_feature_wait_ms = 120;
static uint32_t usb_feature_started_ms = 0;
static bool usb_identity_pending = false;
#endif
static LinkHealth health;
static SetupRetry setup_retry;
static RadioWatch radio_watch;
static bool radio_working = false;

bool bt_radio_unresponsive(uint32_t now, bool paused) {
    if (!radio_working) return false;
    const auto action = radio_watch.tick(now, paused);
    if (action == RadioWatch::Action::Query) {
        radio_watch.sent(now);
        if (!hci_can_send_command_packet_now() ||
            hci_send_cmd(&hci_read_local_version_information) != ERROR_CODE_SUCCESS)
            radio_watch.event(now);
    }
    return action == RadioWatch::Action::Recover;
}
static ScanProbe scan_probe;

// HCI controller setting. Keep it across ACL reconnects, reset on stack restart.
struct AfhAssessment {
    enum Phase : uint8_t { Idle, Write, Writing, Read, Reading, VerifiedOff, StillOn, Failed };
    static constexpr uint16_t write_opcode = 0x0c49, read_opcode = 0x0c48;
    Phase phase = Idle;
    uint8_t attempts = 0, status = 0xff;
    uint32_t since = 0;

    void begin(uint32_t now) {
        *this = {};
        phase = Write;
        since = now;
    }
    void complete(uint16_t opcode, uint8_t rc, uint8_t value, uint32_t now) {
        if (!((phase == Writing && opcode == write_opcode) ||
              (phase == Reading && opcode == read_opcode))) return;
        since = now;
        status = rc;
        if (rc) {
            if (attempts >= 3 || rc == 0x01 || rc == 0x11) phase = Failed;
            else phase = phase == Writing ? Write : Read;
        } else if (phase == Writing) {
            phase = Read;
            attempts = 0;
        } else if (value <= 1) {
            phase = value ? StillOn : VerifiedOff;
        } else {
            status = 0xfd;
            phase = Failed;
        }
    }
    void tick(uint32_t now) {
        if (phase == Idle || phase >= VerifiedOff) return;
        // A timed-out command may still reply. Do not reuse its opcode.
        if (now - since >= 2000) {
            status = 0xfe;
            phase = Failed;
            return;
        }
        if ((phase != Write && phase != Read) || !hci_can_send_command_packet_now()) return;
        static const hci_cmd_t disable = {write_opcode, "1"};
        static const hci_cmd_t read = {read_opcode, ""};
        const bool writing = phase == Write;
        phase = writing ? Writing : Reading;
        ++attempts;
        since = now;
        const uint8_t rc = writing ? hci_send_cmd(&disable, 0) : hci_send_cmd(&read);
        if (rc) complete(writing ? write_opcode : read_opcode, rc, 0xff, now);
    }
};
static AfhAssessment afh;
static const hci_cmd_t read_scan_enable = {ScanProbe::opcode, ""};

void bt_scan_monitor(bool enable) {
    if (enable) scan_probe.renew(to_ms_since_boot(get_absolute_time()));
    else scan_probe.stop();
}

void bt_scan_snapshot(uint8_t *out) {
    scan_probe.running(to_ms_since_boot(get_absolute_time()));
    scan_probe.snapshot(out);
    out[52] = 0xa0 | uint8_t(afh.phase);
    out[53] = afh.status;
}

static void scan_probe_task(uint32_t now, bool suspended) {
    if (!scan_probe.running(now)) return;
    if (suspended) {
        scan_probe.have_sample = false;
        return;
    }
    if (!scan_probe.due(now) || !hci_can_send_command_packet_now()) return;
    scan_probe.start(now);
    const uint8_t result = hci_send_cmd(&read_scan_enable);
    if (result != ERROR_CODE_SUCCESS) scan_probe.complete(now, result, 0xff);
}
static int8_t bt_rssi = 0;
static bool bt_rssi_valid = false;

static LinkOptions link_options;

static void link_options_task(uint32_t now) {
    auto &opt = link_options;
    if (!opt.active()) return;
    if (acl_handle != opt.handle) { opt.disconnect(); return; }
    const auto step = opt.next(now, hci_can_send_command_packet_now());
    if (!opt.active()) printf("[HCI] Link options timed out\n");
    if (step == LinkOptions::Idle) return;
    const uint32_t us = opt.latency;
    const uint8_t rc = step == LinkOptions::Flush
        ? hci_send_cmd(&hci_write_automatic_flush_timeout, opt.handle, opt.flush)
        : hci_send_cmd(&hci_qos_setup, opt.handle, 0, 2, 8000u, 8000u, us, us);
    opt.submitted(step, rc);
    if (rc) printf("[HCI] Link option %u send failed 0x%02X\n", unsigned(step), rc);
}

unordered_map<uint8_t, vector<uint8_t> > feature_data;
queue_t send_fifo;
static bool link_encrypted = false;
static bool hid_control_open = false;
static bool hid_interrupt_open = false;
static bool hid_channels_failed = false;
static uint16_t pending_control_cid = 0, pending_interrupt_cid = 0;
static bool peer_opened_control = false;
static bool hid_setup_retiring = false;
static btstack_timer_source_t hid_setup_timer{};
static btstack_timer_source_t interrupt_grace_timer{};
static void finish_hid_setup();
static void cancel_setup_timers() {
    btstack_run_loop_remove_timer(&hid_setup_timer);
    btstack_run_loop_remove_timer(&interrupt_grace_timer);
}

struct send_element {
    uint8_t data[BT_INTERRUPT_PAYLOAD_MAX + 1];
    size_t len;
    uint32_t enqueued_ms;
    bool lightbar_restore;
    bool native_audio;
};
// Keep the failed head separate so a retry never reorders control and audio.
static const uint8_t *output_report_state(const uint8_t *data, size_t size) {
    if (data[0] == 0x31 && size >= 66) return data + 3;
    if (data[0] == 0x32 && size >= 67 && data[3] == 63) return data + 4;
    if (data[0] == 0x36 && size >= 76 && data[12] == 63) return data + 13;
    return nullptr;
}
static send_element pending_send{};
static bool pending_send_valid = false;
static uint8_t pending_send_retries = 0;
static uint32_t pending_send_failed_ms = 0;

// Core0-only diagnostics: count loss by cause, without hot-path logging.
struct AudioTransportStats {
    uint32_t sent = 0, overflow = 0, expired = 0, retry_expired = 0;
    uint32_t retry_exhausted = 0, send_error = 0, max_age_ms = 0, recoveries = 0;
    uint32_t retries = 0;
    uint32_t native_trimmed = 0, ready_rearms = 0, first_stall_ms = 0;
    uint16_t max_native_gap_ms = 0;
    uint32_t controls_sent = 0, lighting_sent = 0, trigger_sent = 0, rumble_sent = 0;
    uint32_t duplicate_controls = 0, merged_lights = 0, control_drops = 0;
    uint32_t reserved_sent = 0, reserved_replaced = 0, starvation_recoveries = 0;
    uint8_t peak_controls = 0;
#ifdef DS5_AUDIO_PACKET_DIAGNOSTICS
    uint32_t sent_142 = 0, sent_398 = 0;
#endif
};
AudioTransportStats g_audio_transport_stats;
void bt_diagnostic_snapshot(uint8_t *data) {
    const auto &s = g_audio_transport_stats;
    const uint32_t values[] = {s.sent, s.overflow, s.expired, s.retry_expired,
        s.retry_exhausted, s.send_error, s.max_age_ms, s.recoveries, s.retries};
    for (unsigned i = 0; i < 9; ++i)
        for (unsigned j = 0; j < 4; ++j) data[i * 4 + j] = values[i] >> (j * 8);
    const unsigned depth = queue_get_level(&send_fifo) + (pending_send_valid ? 1 : 0);
    data[36] = depth; data[37] = depth >> 8;
    // Optional tail of page 1. Preserve the original 38 bytes for older apps.
    data[38] = 1;
    data[39] = 1; // control traffic page 7
    memcpy(data + 40, &s.native_trimmed, 4);
    memcpy(data + 44, &s.ready_rearms, 4);
    memcpy(data + 48, &s.first_stall_ms, 4);
    memcpy(data + 52, &s.max_native_gap_ms, 2);
}
constexpr uint32_t kMixedAudioAgeMs = 48;
constexpr uint32_t kAudioRetryMs = 10, kNativeRetryMs = 20, kControlRetryMs = 40;
constexpr uint32_t kNativeRecoveryMs = 120;
constexpr unsigned kAudioQueueLimit = 8, kSendScanLimit = 11;

static uint32_t native_progress_ms = 0;
static uint32_t interrupt_request_ms = 0;
// Native 0x36 contains no SetStateData. Keep one current frame independently
// of the ten control slots. Mixed reports must remain ordered with controls.
static send_element reserved_audio{};
static bool reserved_valid = false;
static uint8_t consecutive_controls = 0;
static bool pending_reserved = false;
static void rearm_stalled_output(uint32_t now) {
    if (!hid_interrupt_cid || (!pending_send_valid && !reserved_valid && !queue_get_level(&send_fifo)) ||
        now - interrupt_request_ms < 100) return;
    // BTstack may deliver the callback synchronously. Never dequeue from here.
    interrupt_request_ms = now;
    ++g_audio_transport_stats.ready_rearms;
    l2cap_request_can_send_now_event(hid_interrupt_cid);
}
static uint8_t native_queued = 0;
static bool native_audio_waiting() {
    return reserved_valid || native_queued || (pending_send_valid && pending_send.native_audio);
}

// Core0 owns the FIFO. Audio eviction and stripping leave queued 0x31 reports in order.
static uint8_t queued_controls = 0;
static uint16_t last_control_len = 0;
static uint8_t last_control_state[63];

static bool pop_send_fifo(send_element &item) {
    if (!queue_try_remove(&send_fifo, &item)) return false;
    if (item.native_audio) --native_queued;
    if (item.data[1] == 0x31) --queued_controls;
    return true;
}

void bt_control_snapshot(uint8_t *data) {
    const auto &s = g_audio_transport_stats;
    const uint32_t counts[] = {s.controls_sent, s.lighting_sent, s.trigger_sent, s.rumble_sent,
        s.duplicate_controls, s.merged_lights, s.control_drops, s.reserved_sent,
        s.reserved_replaced, s.starvation_recoveries};
    memcpy(data, counts, sizeof(counts));
    data[40] = queued_controls;
    data[41] = native_queued;
    data[42] = reserved_valid;
    data[43] = s.peak_controls;
    data[44] = pending_send_valid ? pending_send.data[1] : 0;
#ifdef DS5_AUDIO_PACKET_DIAGNOSTICS
    data[45] = 0xa1;
    memcpy(data + 46, &s.sent_142, 4);
    memcpy(data + 50, &s.sent_398, 4);
#endif
}

static bool replaceable_lights(const send_element &a, const send_element &b) {
    if (a.len != 79 || b.len != 79 || a.data[1] != 0x31 || b.data[1] != 0x31 ||
        a.lightbar_restore || b.lightbar_restore) return false;
    const auto *x = a.data + 4;
    const auto *y = b.data + 4;
    // Preserve reset, fade, setup, audio, motor, trigger and LED policy transitions.
    return (x[1] & 4) && !(x[1] & 8) && !(x[38] & 2) &&
           !memcmp(x, y, 32) && !memcmp(x + 36, y + 36, 8) &&
           !memcmp(x + 47, y + 47, 16);
}

static bool next_light_supersedes(const send_element &item) {
    static send_element next;
    return item.data[1] == 0x31 && queue_try_peek(&send_fifo, &next) && replaceable_lights(item, next);
}

static bool take_interrupt(send_element &item, uint32_t now, bool releasing) {
    pending_reserved = false;
    if (releasing) reserved_valid = false;
    const bool overdue = now - native_progress_ms >= kNativeRecoveryMs;
    if (reserved_valid && !native_queued &&
        (!queue_get_level(&send_fifo) || (!releasing && consecutive_controls >= (overdue ? 1 : 2)))) {
        item = reserved_audio;
        reserved_valid = false;
        pending_reserved = true;
        if (overdue) ++g_audio_transport_stats.starvation_recoveries;
        return true;
    }
    if (!pop_send_fifo(item)) return false;
    if (!releasing && queued_controls >= 2 && item.data[1] == 0x31) {
        while (queued_controls && next_light_supersedes(item)) {
            pop_send_fifo(item);
            ++g_audio_transport_stats.merged_lights;
        }
    }
    return true;
}

struct ControlSend { uint8_t data[MTU_CONTROL]; uint16_t len; uint8_t retries; };
static queue_t control_fifo;
static bool macro_power_off_pending = false;

static bool control_error_log_due() {
    static uint32_t last_ms = uint32_t{0} - 1000;
    const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
    if (now_ms - last_ms < 1000) return false;
    last_ms = now_ms;
    return true;
}

static void bt_control_send_ready() {
    static ControlSend item;
    if (queue_try_remove(&control_fifo, &item)) {
        const auto status = l2cap_send(hid_control_cid, item.data, item.len);
        if (status == 0) {
            if (item.len >= 2 && item.data[0] == 0x53) dse_on_profile_write(item.data[1]);
        } else if (status == BTSTACK_ACL_BUFFERS_FULL && ++item.retries < 3) {
            // Retain ordering by retrying this item before later commands.
            queue_try_add(&control_fifo, &item);
            const uint count = queue_get_level(&control_fifo);
            for (uint i=1; i<count; ++i) {
                ControlSend next; queue_try_remove(&control_fifo, &next); queue_try_add(&control_fifo, &next);
            }
        } else if (control_error_log_due()) {
            printf("[L2CAP] Control send failed: %u\n", status);
        }
    }
    if (!queue_is_empty(&control_fifo)) l2cap_request_can_send_now_event(hid_control_cid);
}

static absolute_time_t inactive_time = 0;
static uint64_t dock_hold_until_us = 0;
static TouchPoint idle_touch_anchor[2]{};

void bt_note_gyro_activity() { inactive_time = get_absolute_time(); }

void bt_hold_dock_disconnect() {
    dock_hold_until_us = time_us_64() + 3'000'000;
}

bool bt_dock_disconnect_held() {
    return dock_hold_until_us && time_us_64() < dock_hold_until_us;
}

static bool bt_touch_activity(const uint8_t *report, uint16_t size) {
    bool moved = false;
    for (uint8_t finger = 0; finger < 2; ++finger) {
        const auto touch = touch_point(report, size, finger);
        auto &last = idle_touch_anchor[finger];
        if (!touch.down || !last.down) {
            moved |= touch.down;
            last = touch;
        } else if (std::abs(int(touch.x) - last.x) >= 4 || std::abs(int(touch.y) - last.y) >= 4) {
            moved = true;
            last = touch;
        }
    }
    return moved;
}

void bt_register_data_callback(bt_data_callback_t callback) {
    bt_data_callback = callback;
}

void bt_send_packet(uint8_t *data, uint16_t len) {
    if (hid_interrupt_cid != 0) {
        l2cap_send(hid_interrupt_cid, data, len);
    }
}

void bt_send_control(uint8_t *data, uint16_t len) {
    bt_control_send(data, len);
}

bool bt_disconnect() {
    if (acl_handle == HCI_CON_HANDLE_INVALID ||
        gap_get_connection_type(acl_handle) != GAP_CONNECTION_ACL) {
        return false;
    }

    // BTstack queues the disconnect until command credits are available.
    const uint8_t status = gap_disconnect(acl_handle);
    return status == ERROR_CODE_SUCCESS || status == ERROR_CODE_COMMAND_DISALLOWED;
}

bool bt_is_connected() {
    return acl_handle != HCI_CON_HANDLE_INVALID;
}

bool bt_is_ready() {
    return bt_is_connected() && link_encrypted &&
           hid_control_open && hid_interrupt_open;
}

static void reset_disconnected_hid() {
    audio_rear_link_disconnected();
    controller_input_on_disconnect();
    feature_data.clear();
    dse_on_disconnect();
    while (queue_try_remove(&control_fifo, nullptr)) {}
    wake_on_bt_disconnect();
    state_rumble_reset();
}

// All setup events and the one-shot timer run on the BTstack event loop.
// No recurring work is needed once both encrypted HID channels are open.
static void arm_hid_setup_timer();

static void retire_hid_setup() {
    const bool already_retiring = hid_setup_retiring;
    hid_setup_retiring = true;
    link_encrypted = false;
    cancel_setup_timers();
    // Keep one timeout for a missing completion, even when BTstack queued DISCONNECT.
    if (!already_retiring && bt_is_connected()) arm_hid_setup_timer();
    bt_disconnect();
}

static void hid_setup_expired(btstack_timer_source_t *) {
    printf("[BT] HID setup expired (encrypted=%d control=%d interrupt=%d)\n",
           link_encrypted, hid_control_open, hid_interrupt_open);
    retire_hid_setup();
}

static void arm_hid_setup_timer() {
    btstack_run_loop_remove_timer(&hid_setup_timer);
    btstack_run_loop_set_timer_handler(&hid_setup_timer, hid_setup_expired);
    btstack_run_loop_set_timer(&hid_setup_timer, 8000);
    btstack_run_loop_add_timer(&hid_setup_timer);
}

static void open_missing_hid_channel() {
    if (!bt_is_connected() || !link_encrypted || hid_setup_retiring || hid_channels_failed ||
        (!hid_control_open && (!new_pair || peer_opened_control)) || (hid_control_open && hid_interrupt_open)) return;
    uint16_t &pending = hid_control_open ? pending_interrupt_cid : pending_control_cid;
    if (pending) return;
    const uint16_t psm = hid_control_open ? PSM_HID_INTERRUPT : PSM_HID_CONTROL;
    const uint16_t mtu = hid_control_open ? MTU_INTERRUPT : MTU_CONTROL;
    if (l2cap_create_channel(l2cap_packet_handler, current_device_addr, psm, mtu, &pending) != ERROR_CODE_SUCCESS)
        retire_hid_setup();
}

static void advance_hid_setup() {
    if (!link_encrypted || hid_setup_retiring || hid_channels_failed) return;
    if (hid_control_open && hid_interrupt_open) {
        cancel_setup_timers();
        finish_hid_setup();
    } else if (!hid_control_open) {
        open_missing_hid_channel();
    } else if (!pending_interrupt_cid) {
        // Give controllers that initiate Interrupt after our Control open first chance.
        btstack_run_loop_remove_timer(&interrupt_grace_timer);
        btstack_run_loop_set_timer_handler(&interrupt_grace_timer, [](btstack_timer_source_t *) {
            open_missing_hid_channel();
        });
        btstack_run_loop_set_timer(&interrupt_grace_timer, peer_opened_control ? 1500 : (!new_pair ? 750 : 100));
        btstack_run_loop_add_timer(&interrupt_grace_timer);
    }
}

static bool consume_hid_open(uint16_t psm, uint16_t cid) {
    if (psm != PSM_HID_CONTROL && psm != PSM_HID_INTERRUPT) return false;
    uint16_t &pending = psm == PSM_HID_CONTROL ? pending_control_cid : pending_interrupt_cid;
    if (!cid || cid != pending) return false;
    pending = 0;
    return true;
}

bool bt_edge_connected() {
    return bt_is_ready() && !check_dse && is_dse;
}

void bt_get_signal_strength(int8_t *rssi) {
    // gap_read_rssi() completes asynchronously, so this function can only
    // return the last cached RSSI value. Trigger a refresh afterwards so a
    // subsequent call can observe the updated value once the RSSI event arrives.
    if (rssi != nullptr) {
        *rssi = bt_rssi;
    }
    if (bt_is_connected() && health.request_signal(to_ms_since_boot(get_absolute_time()))) {
        gap_read_rssi(acl_handle);
    }
}

bool bt_input_seen() { return health.seen; }

bool bt_input_stale() {
    return bt_is_ready() && health.stale;
}

bool bt_link_health_task(uint32_t now) {
    afh.tick(now);
    link_options_task(now);
    if (!bt_is_ready() || hid_setup_retiring || hid_channels_failed) return false;
    const bool suspended = tud_suspended() || wake_host_is_suspended();
    const auto action = health.check(now, suspended);
    if (action == LinkHealth::None) scan_probe_task(now, suspended);
    if (!suspended && action == LinkHealth::None) rearm_stalled_output(now);
    if (action == LinkHealth::Neutral) {
        controller_input_on_disconnect();
        bt_discard_audio();
        audio_reset_stream();
    }
    if (action == LinkHealth::Disconnect) {
        manual_power_note_activity(30000);
        bt_disconnect();
    } else if (action != LinkHealth::None) {
        bt_get_signal_strength(nullptr);
        btstack_run_loop_poll_data_sources_from_irq();
    }
    return action == LinkHealth::Neutral;
}

bool bt_signal_valid() {
    return bt_rssi_valid;
}

void bt_l2cap_init() {
    l2cap_event_callback_registration.callback = &l2cap_packet_handler;
    l2cap_add_event_handler(&l2cap_event_callback_registration);
    // 修复重连后自动断开的关键点
    sdp_init();
    l2cap_register_service(l2cap_packet_handler, PSM_HID_CONTROL, MTU_CONTROL, LEVEL_2);
    l2cap_register_service(l2cap_packet_handler, PSM_HID_INTERRUPT, MTU_INTERRUPT, LEVEL_2);

    l2cap_init();
}


static uint32_t audio_crc_table[256];

int bt_init() {
    memcpy(audio_crc_table, crc32_lookup_table.data(), sizeof(audio_crc_table));
    queue_init(&send_fifo, sizeof(send_element), 10);
    queue_init(&control_fifo, sizeof(ControlSend), 8);

    bt_l2cap_init();

    // SSP (Secure Simple Pairing)
    gap_ssp_set_enable(true);
    gap_secure_connections_enable(true);
    gap_ssp_set_io_capability(SSP_IO_CAPABILITY_DISPLAY_YES_NO);
    gap_ssp_set_authentication_requirement(SSP_IO_AUTHREQ_MITM_PROTECTION_NOT_REQUIRED_GENERAL_BONDING);

    gap_connectable_control(1);
    gap_discoverable_control(1);

    hci_event_callback_registration.callback = &hci_packet_handler;
    hci_add_event_handler(&hci_event_callback_registration);

    hci_power_control(HCI_POWER_ON);
    return 0;
}

/*int main() {
    stdio_init_all();

    /*while (!stdio_usb_connected()) {
        sleep_ms(100);
    }
    printf("USB Serial connected!\n");#1#

    bt_init();

    while (1) {
        sleep_ms(10);
    }
}*/

// Persist the current bt_cleared_addrs[] blacklist to BTstack TLV flash.
// Empty list -> delete the tag. Called whenever the list changes.
static void bt_blacklist_persist() {
    const btstack_tlv_t *tlv = NULL;
    void *tlv_ctx = NULL;
    btstack_tlv_get_instance(&tlv, &tlv_ctx);
    if (!tlv) {
        printf("[BLACKLIST] No TLV instance available, not persisting\n");
        return;
    }
    if (bt_cleared_addrs_count == 0) {
        tlv->delete_tag(tlv_ctx, BT_BLACKLIST_TLV_TAG);
        printf("[BLACKLIST] Empty, deleted from flash\n");
    } else {
        const uint32_t bytes = bt_cleared_addrs_count * (uint32_t) sizeof(bd_addr_t);
        int rc = tlv->store_tag(tlv_ctx, BT_BLACKLIST_TLV_TAG,
                                (const uint8_t *) bt_cleared_addrs, bytes);
        printf("[BLACKLIST] Persisted %d entries (%lu bytes) to flash, rc=%d\n",
               bt_cleared_addrs_count, static_cast<unsigned long>(bytes), rc);
    }
}

// Load the blacklist from BTstack TLV flash into bt_cleared_addrs[].
// Called once after BTstack reaches HCI_STATE_WORKING.
static void bt_blacklist_load() {
    const btstack_tlv_t *tlv = NULL;
    void *tlv_ctx = NULL;
    btstack_tlv_get_instance(&tlv, &tlv_ctx);
    if (!tlv) {
        bt_cleared_addrs_count = 0;
        return;
    }
    int len = tlv->get_tag(tlv_ctx, BT_BLACKLIST_TLV_TAG,
                           (uint8_t *) bt_cleared_addrs, sizeof(bt_cleared_addrs));
    if (len > 0 && (len % (int) sizeof(bd_addr_t)) == 0) {
        bt_cleared_addrs_count = len / (int) sizeof(bd_addr_t);
        if (bt_cleared_addrs_count > NVM_NUM_LINK_KEYS) {
            bt_cleared_addrs_count = NVM_NUM_LINK_KEYS;
        }
        printf("[BLACKLIST] Loaded %d entries from flash:\n", bt_cleared_addrs_count);
        for (int i = 0; i < bt_cleared_addrs_count; i++) {
            printf("[BLACKLIST]   %s\n", bd_addr_to_str(bt_cleared_addrs[i]));
        }
    } else {
        bt_cleared_addrs_count = 0;
        printf("[BLACKLIST] No persisted entries\n");
    }
}

// Check whether the given address is currently blacklisted.
static bool bt_blacklist_contains(bd_addr_t addr) {
    for (int i = 0; i < bt_cleared_addrs_count; i++) {
        if (bd_addr_cmp(addr, bt_cleared_addrs[i]) == 0) return true;
    }
    return false;
}

// Remove the given address from the blacklist (if present). Defers the
// flash persist to the main loop via bt_blacklist_dirty so the L2CAP HID
// open hot path stays fast (audio + HID init must not block on flash).
static void bt_blacklist_remove(bd_addr_t addr) {
    for (int i = 0; i < bt_cleared_addrs_count; i++) {
        if (bd_addr_cmp(addr, bt_cleared_addrs[i]) == 0) {
            // Shift remaining entries down
            for (int j = i; j < bt_cleared_addrs_count - 1; j++) {
                bd_addr_copy(bt_cleared_addrs[j], bt_cleared_addrs[j + 1]);
            }
            bt_cleared_addrs_count--;
            printf("[BLACKLIST] Removed %s on successful pair, %d remaining (persist deferred)\n",
                   bd_addr_to_str(addr), bt_cleared_addrs_count);
            bt_blacklist_dirty = true;
            bt_blacklist_dirty_ms = to_ms_since_boot(get_absolute_time());
            return;
        }
    }
}

// Called from the main loop. If the blacklist has been modified in RAM
// (by bt_blacklist_remove()) and a settle window has passed since the last
// modification, persist it to flash. The settle window ensures we never
// take the flash blackout while the controller is still negotiating its
// initial HID/audio state right after pair completion.
void bt_blacklist_persist_if_dirty() {
    if (!bt_blacklist_dirty) return;
    uint32_t now = to_ms_since_boot(get_absolute_time());
    if (now - bt_blacklist_dirty_ms < 5000) return;
    bt_blacklist_dirty = false;
    printf("[BLACKLIST] Settle window elapsed, persisting deferred change\n");
    bt_blacklist_persist();
}

// A user-requested search lasts at most one normal inquiry (30 * 1.28 s).
// Boot and explicit discovery share a bounded retry window.
static constexpr uint32_t pairing_window_ms = 38400;
static constexpr uint32_t pairing_retry_ms = 500;
static constexpr uint32_t pairing_candidate_cooldown_ms = 5000;
static bool pairing_window_open = false;
static bool pairing_search_pending = false;
static uint32_t pairing_started_ms, pairing_retry_at_ms;
static struct {
    bd_addr_t address;
    uint32_t failed_at;
} pairing_failures[4];
static unsigned pairing_failure_count = 0, next_pairing_failure = 0;
static bd_addr_t alternate_controller;
static bool alternate_found = false;

static void pairing_attempt_failed() {
    if (pairing_window_open) {
        const uint32_t now = to_ms_since_boot(get_absolute_time());
        if (new_pair) {
            unsigned index = 0;
            while (index < pairing_failure_count &&
                   bd_addr_cmp(pairing_failures[index].address, current_device_addr) != 0) ++index;
            if (index == pairing_failure_count) {
                index = next_pairing_failure;
                next_pairing_failure = (next_pairing_failure + 1) % 4;
                if (pairing_failure_count < 4) ++pairing_failure_count;
            }
            bd_addr_copy(pairing_failures[index].address, current_device_addr);
            pairing_failures[index].failed_at = now;
        }
        pairing_search_pending = true;
        pairing_retry_at_ms = now + pairing_retry_ms;
    }
    device_found = false;
    new_pair = false;
}

static bool pairing_candidate_available(bd_addr_t addr) {
    if (device_found || new_pair || bt_is_connected()) return false;
    if (!pairing_window_open) return true;
    const uint32_t now = to_ms_since_boot(get_absolute_time());
    for (unsigned i = 0; i < pairing_failure_count; ++i) {
        const auto &failure = pairing_failures[i];
        if (now - failure.failed_at < pairing_candidate_cooldown_ms && bd_addr_cmp(addr, failure.address) == 0)
            return false;
    }
    return true;
}

static void pairing_search_tick() {
    if (!pairing_window_open) return;
    const uint32_t now = to_ms_since_boot(get_absolute_time());
    const uint32_t elapsed = now - pairing_started_ms;
    if (elapsed >= pairing_window_ms) {
        pairing_window_open = false;
        return;
    }
    if (!pairing_search_pending || bt_is_connected() || bt_inquiring ||
        device_found || new_pair || static_cast<int32_t>(now - pairing_retry_at_ms) < 0) return;
    // Leave time for another inquiry if the first candidate fails to connect.
    uint8_t units = (pairing_window_ms - elapsed) / 1280;
    const uint8_t max_units = pairing_failure_count ? 4 : 10;
    if (units > max_units) units = max_units;
    if (!units) return;
    if (gap_inquiry_start(units) == ERROR_CODE_SUCCESS) {
        alternate_found = false;
        bt_inquiring = true;
        pairing_search_pending = false;
    } else {
        pairing_retry_at_ms = now + pairing_retry_ms;
    }
}

static void start_pairing_window() {
    pairing_window_open = true;
    pairing_started_ms = pairing_retry_at_ms = to_ms_since_boot(get_absolute_time());
    radio_watch.event(pairing_started_ms);
    pairing_failure_count = next_pairing_failure = 0;
    pairing_search_pending = true;
}

static bool controller_candidate(uint32_t cod) {
    // Accept gamepad, joystick and unspecified peripherals. Exclude keyboards,
    // pointing devices and unrelated peripheral subclasses.
    const uint32_t minor = cod & 0xfc;
    return (cod & 0x1f00) == 0x0500 && (minor == 8 || minor == 4 || minor == 0);
}

// Use Device ID only as positive evidence during discovery. Missing EIR,
// non-USB vendor IDs and unknown revisions retain the normal CoD fallback.
static bool dualsense_eir(const uint8_t *packet, unsigned size) {
    // Extended inquiry result: one response, EIR follows RSSI at offset 16.
    if (size < 17 || packet[2] != 1 || unsigned(packet[1]) + 2 != size) return false;
    for (unsigned pos = 17; pos < size;) {
        const unsigned len = packet[pos++];
        if (!len || len > size - pos) return false;
        if (len == 9 && packet[pos] == 0x10 && packet[pos+1] == 2 && packet[pos+2] == 0 &&
            packet[pos+3] == 0x4c && packet[pos+4] == 0x05) {
            const unsigned pid = packet[pos+5] | (unsigned(packet[pos+6]) << 8);
            return pid == 0x0ce6 || pid == 0x0df2;
        }
        pos += len;
    }
    return false;
}

void bt_bootsel_click_action() {
    manual_power_note_activity();
    manual_power_expect_disconnect();
    start_pairing_window();
    if (bt_is_connected()) {
        bt_disconnect();
    } else {
        pairing_search_tick();
    }
}

// BOOTSEL hold action: disconnect current controller and delete all link keys.
// Snapshots the cleared addresses (from stored keys and the currently-connected
// MAC) into the persistent blacklist so PS-only auto-reconnect is blocked even
// across power-cycles. The MAC is removed from the blacklist when the user
// explicitly re-pairs the controller (in PS+Share mode) and L2CAP HID opens.
// Triggers a six-flash LED confirmation via bt_inquiring_led().
void bt_bootsel_hold_action() {
    if (setup_retry.step == SetupRetry::Create) pairing_attempt_failed();
    setup_retry.clear();
    manual_power_expect_disconnect();
    alternate_found = false;
    pairing_window_open = false;
    manual_power_note_activity();
    printf("[BT] BOOTSEL held - clearing all pairings\n");

    // Reset and rebuild blacklist from currently stored keys
    bt_cleared_addrs_count = 0;
    btstack_link_key_iterator_t it;
    if (gap_link_key_iterator_init(&it)) {
        bd_addr_t addr;
        link_key_t key;
        link_key_type_t type;
        while (gap_link_key_iterator_get_next(&it, addr, key, &type) &&
               bt_cleared_addrs_count < NVM_NUM_LINK_KEYS) {
            bd_addr_copy(bt_cleared_addrs[bt_cleared_addrs_count++], addr);
            printf("[BLACKLIST] From stored key: %s\n", bd_addr_to_str(addr));
        }
        gap_link_key_iterator_done(&it);
    }

    // Belt + suspenders: if connected, add the live controller's MAC too,
    // in case the iterator missed it (e.g. key not yet persisted to flash).
    if (hid_interrupt_cid != 0 && bt_cleared_addrs_count < NVM_NUM_LINK_KEYS) {
        bool already_present = false;
        for (int i = 0; i < bt_cleared_addrs_count; i++) {
            if (bd_addr_cmp(current_device_addr, bt_cleared_addrs[i]) == 0) {
                already_present = true;
                break;
            }
        }
        if (!already_present) {
            bd_addr_copy(bt_cleared_addrs[bt_cleared_addrs_count++], current_device_addr);
            printf("[BLACKLIST] From live connection: %s\n", bd_addr_to_str(current_device_addr));
        }
    }

    if (hid_interrupt_cid != 0) {
        bt_disconnect();
    }
    pairing_backup.clear();
    gap_delete_all_link_keys();
    bt_blacklist_persist();
    printf("[BT] All link keys deleted; %d MAC(s) blacklisted persistently\n",
           bt_cleared_addrs_count);

    bt_clear_flash_toggles_remaining = 12;
    bt_clear_flash_last_toggle_ms = to_ms_since_boot(get_absolute_time());
}

static void send_setup_command(uint32_t now) {
    const auto step = setup_retry.step;
    if (!setup_retry.due(now)) return;
    const bool create = step == SetupRetry::Create;
    if (create ? (!new_pair || bt_is_connected()) :
        (!bt_is_connected() || hid_setup_retiring || hid_channels_failed || link_encrypted)) {
        setup_retry.clear();
        return;
    }
    if (!setup_retry.expired(now)) {
        setup_retry.defer(now);
        if (!hci_can_send_command_packet_now()) return;
        const auto result = create
            ? hci_send_cmd(&hci_create_connection, current_device_addr,
                           hci_usable_acl_packet_types(), 0, 0, 0, 1)
            : step == SetupRetry::Auth
                ? hci_send_cmd(&hci_authentication_requested, acl_handle)
                : hci_send_cmd(&hci_set_connection_encryption, acl_handle, 1);
        if (setup_retry.step != step || result == ERROR_CODE_COMMAND_DISALLOWED) return;
        setup_retry.clear();
        if (result == ERROR_CODE_SUCCESS) return;
    }
    setup_retry.clear();
    if (create) pairing_attempt_failed();
    else retire_hid_setup();
}

static void begin_setup_command(SetupRetry::Step step) {
    const uint32_t now = to_ms_since_boot(get_absolute_time());
    setup_retry.start(step, now);
    send_setup_command(now);
}

void bt_inquiring_led() {
    if (setup_retry.step != SetupRetry::Idle)
        send_setup_command(to_ms_since_boot(get_absolute_time()));
    pairing_search_tick();
    // BOOTSEL clear-confirmation triple-flash takes priority over inquiry blink
    if (bt_clear_flash_toggles_remaining > 0) {
        uint32_t now = to_ms_since_boot(get_absolute_time());
        if (now - bt_clear_flash_last_toggle_ms >= 100) {
            bt_clear_flash_last_toggle_ms = now;
            bt_clear_flash_toggles_remaining--;
            cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, (bt_clear_flash_toggles_remaining % 2) == 1);
        }
        return;
    }

    if (hid_interrupt_cid != 0) {
        return;
    }
    static bool led_status = false;
    if (!bt_inquiring) {
        if (led_status) {
            cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, false);
        }
        return;
    }
    static auto last_time = time_us_32();
    if (time_us_32() - last_time > 200 * 1000) {
        last_time = time_us_32();
        led_status = !led_status;
        cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, led_status);
    }
}

#if !ENABLE_SERIAL
// Bring the full controller identity back after the controller reconnects.
//
// A bare tud_connect() is NOT enough here. With wake enabled the bridge is
// ALREADY attached (under the idle identity) - that is the whole point of
// staying on the bus - and tud_connect() on an attached device does
// nothing at all: the pull-up is already asserted, the host sees no change
// and never re-reads the device descriptor. The intent flag flipped to
// "full" while the host kept showing the idle product id, and because the
// post-resume repair in wake_task() is itself gated on usb_is_idle_pid(),
// clearing the flag also disarmed the one path that would have fixed it -
// so it stayed stuck until the controller was power-cycled. A real detach
// is required, with the same >100 ms port-debounce gap as the power-off
// direction, otherwise the host may miss the change entirely.
static void restore_full_usb_identity(void) {
    usb_set_idle_pid(false);
    usb_attach();
}

bool bt_usb_features_pending() {
    if (get_config().usb_gamepad_mode == 1) return false;
    if (!bt_is_connected() ||
        to_ms_since_boot(get_absolute_time()) - usb_feature_started_ms >= usb_feature_wait_ms)
        return false;
    const auto ready = [](uint8_t id, size_t length) {
        const auto report = feature_data.find(id);
        return report != feature_data.end() && report->second.size() >= length;
    };
    return check_dse || !(ready(0x05, 41) && ready(0x09, 20) && ready(0x20, 64));
}

void bt_usb_identity_task() {
    if (!usb_identity_pending || !bt_is_ready() ||
        tud_suspended() || wake_host_is_suspended() || bt_usb_features_pending()) return;
    usb_identity_pending = false;
    restore_full_usb_identity();
}
#else
bool bt_usb_features_pending() { return false; }
void bt_usb_identity_task() {}
#endif

static void __not_in_flash_func(hci_packet_handler)(uint8_t packet_type, uint16_t channel, uint8_t *packet, uint16_t size) {
    (void) channel;

    const uint8_t event_type = hci_event_packet_get_type(packet);

    if (event_type != HCI_EVENT_NUMBER_OF_COMPLETED_PACKETS && event_type < 0x40 &&
        radio_working && !bt_is_ready()) {
        if (radio_watch.phase == RadioWatch::Waiting) radio_watch.reply();
        else if (radio_watch.phase != RadioWatch::Off ||
                 event_type == HCI_EVENT_CONNECTION_REQUEST || event_type == HCI_EVENT_CONNECTION_COMPLETE)
            radio_watch.event(to_ms_since_boot(get_absolute_time()));
    }
    switch (event_type) {
        case HCI_EVENT_NUMBER_OF_COMPLETED_PACKETS: {
            if (size < 3 || size != 3u + 4u * packet[2]) break;
            for (unsigned i = 3; i < size; i += 4) {
                const unsigned handle = (packet[i] | (packet[i+1] << 8)) & 0xfff;
                if (handle == acl_handle && (packet[i+2] || packet[i+3]))
                    health.last_progress = to_ms_since_boot(get_absolute_time());
            }
            break;
        }
        case BTSTACK_EVENT_STATE: {
            const uint8_t state = btstack_event_state_get_state(packet);
            printf("[BT] State: %u\n", state);
            radio_working = state == HCI_STATE_WORKING;
            if (radio_working) {
                afh.begin(to_ms_since_boot(get_absolute_time()));
                manual_power_note_activity();
                // Restore the original reconnect policy: the low-duty scan can
                // miss the controller's finite reconnect attempt window.
                // Apply AFTER WORKING because initialization resets scan policy.
                gap_set_page_scan_activity(0x0012, 0x0012);
                gap_set_page_scan_type(PAGE_SCAN_MODE_INTERLACED);
                printf("[BT] Stack ready, start inquiry\n");
                bt_blacklist_load();
                start_pairing_window();
                pairing_search_tick();
            } else {
                setup_retry.clear();
                radio_watch.reply();
                afh = {};
                link_options = {};
            }
            break;
        }
        case HCI_EVENT_INQUIRY_RESULT:
        case HCI_EVENT_INQUIRY_RESULT_WITH_RSSI:
        case HCI_EVENT_EXTENDED_INQUIRY_RESPONSE: {
            if (size < 17 || !packet[2]) break;
            bd_addr_t addr;
            uint32_t cod;

            if (event_type == HCI_EVENT_INQUIRY_RESULT) {
                cod = hci_event_inquiry_result_get_class_of_device(packet);
                hci_event_inquiry_result_get_bd_addr(packet, addr);
            } else if (event_type == HCI_EVENT_INQUIRY_RESULT_WITH_RSSI) {
                cod = hci_event_inquiry_result_with_rssi_get_class_of_device(packet);
                hci_event_inquiry_result_with_rssi_get_bd_addr(packet, addr);
            } else {
                cod = hci_event_extended_inquiry_response_get_class_of_device(packet);
                hci_event_extended_inquiry_response_get_bd_addr(packet, addr);
            }

            // CoD 0x002508 = Gamepad (Major: Peripheral, Minor: Gamepad)
            // Blacklisted MACs are NOT filtered here so the user can intentionally
            // re-pair them in PS+Share mode (dongle-initiated path). PS-only
            // (controller-initiated) is blocked at CONNECTION_REQUEST.
            if (controller_candidate(cod) && pairing_candidate_available(addr)) {
                const bool identified = event_type == HCI_EVENT_EXTENDED_INQUIRY_RESPONSE &&
                                        dualsense_eir(packet, size);
                if (identified) alternate_found = false;
                if ((cod & 0xfc) != 8 && !identified) {
                    bd_addr_copy(alternate_controller, addr);
                    alternate_found = true;
                    break;
                }
                printf("[HCI] Gamepad found: %s (CoD: 0x%06x)\n", bd_addr_to_str(addr), (unsigned int) cod);
                bd_addr_copy(current_device_addr, addr);
                device_found = true;
                gap_inquiry_stop();
            }
            break;
        }
        case GAP_EVENT_INQUIRY_COMPLETE:
        case HCI_EVENT_INQUIRY_COMPLETE: {
            printf("[HCI] Inquiry complete.\n");
            bt_inquiring = false;
            if (alternate_found && pairing_candidate_available(alternate_controller)) {
                bd_addr_copy(current_device_addr, alternate_controller);
                device_found = true;
            }
            alternate_found = false;
            if (device_found && !new_pair && !bt_is_connected()) {
                printf("[HCI] Connecting to %s...\n", bd_addr_to_str(current_device_addr));
                new_pair = true;
                begin_setup_command(SetupRetry::Create);
                break;
            }
            if (pairing_window_open && !new_pair && !bt_is_connected()) pairing_search_pending = true;
            if (event_type == HCI_EVENT_INQUIRY_COMPLETE && scan_probe.allow_restore(bt_is_connected())) {
                gap_connectable_control(1);
                gap_discoverable_control(1);
            }
            break;
        }
        case HCI_EVENT_COMMAND_STATUS: {
            if (size < 6 || packet[1] != 4) break;
            const uint8_t status = hci_event_command_status_get_status(packet);
            const uint16_t opcode = hci_event_command_status_get_command_opcode(packet);
            if (opcode == HCI_OPCODE_HCI_QOS_SETUP)
                link_options.status(LinkOptions::Qos, status);
            if (opcode == HCI_OPCODE_HCI_WRITE_AUTOMATIC_FLUSH_TIMEOUT)
                link_options.status(LinkOptions::Flush, status);
            if (status && (opcode == AfhAssessment::write_opcode || opcode == AfhAssessment::read_opcode))
                afh.complete(opcode, status, 0xff, to_ms_since_boot(get_absolute_time()));
            printf("[HCI] CmdStatus %s(0x%04X) status=0x%02X\n", opcode_to_str(opcode), opcode, status);
            if (opcode == HCI_OPCODE_HCI_CREATE_CONNECTION && status != ERROR_CODE_SUCCESS &&
                new_pair && !bt_is_connected()) {
                pairing_attempt_failed();
                printf("[HCI] Create connection rejected\n");
            }
            if (opcode == HCI_OPCODE_HCI_INQUIRY_CANCEL) {
                bt_inquiring = false;
            }
            break;
        }

        case HCI_EVENT_COMMAND_COMPLETE: {
            if (size < 6 || packet[1] < 4 || size < 2u + packet[1]) break;
            const uint8_t status = hci_event_command_complete_get_return_parameters(packet)[0];
            const uint16_t opcode = hci_event_command_complete_get_command_opcode(packet);
            if (opcode == AfhAssessment::write_opcode || opcode == AfhAssessment::read_opcode) {
                afh.complete(opcode, status, packet[1] == 5 ? packet[6] : 0xff,
                             to_ms_since_boot(get_absolute_time()));
                break;
            }
            if (opcode == ScanProbe::opcode) {
                const uint8_t value = packet[1] == 5 ? packet[6] : 0xff;
                scan_probe.complete(to_ms_since_boot(get_absolute_time()), status, value);
                break;
            }
            if (opcode != HCI_OPCODE_HCI_READ_RSSI) {
                printf("[HCI] CmdComplete %s(0x%04X) status=0x%02X\n", opcode_to_str(opcode), opcode, status);
            }
            if (opcode == HCI_OPCODE_HCI_READ_RSSI) {
                if (status != ERROR_CODE_SUCCESS || packet[1] < 7) {
                    printf("[HCI] RSSI complete failed status=0x%02X param_len=%u\n", status, packet[1]);
                }
            }
            if (status && packet[1] == 4) {
                if (opcode == HCI_OPCODE_HCI_WRITE_AUTOMATIC_FLUSH_TIMEOUT)
                    link_options.status(LinkOptions::Flush, status);
                if (opcode == HCI_OPCODE_HCI_QOS_SETUP)
                    link_options.status(LinkOptions::Qos, status);
            }
            if (opcode == HCI_OPCODE_HCI_WRITE_AUTOMATIC_FLUSH_TIMEOUT && packet[1] == 6 &&
                link_options.finish(LinkOptions::Flush, little_endian_read_16(packet, 6)))
                printf("[HCI] Flush complete status=0x%02X\n", status);
            break;
        }

        case HCI_EVENT_QOS_SETUP_COMPLETE: {
            if (size >= 23 && packet[1] == 21 &&
                link_options.finish(LinkOptions::AwaitQos, little_endian_read_16(packet, 3))) {
                printf("[HCI] QoS complete status=0x%02X service=%u latency=%lu us\n",
                       packet[2], packet[6], (unsigned long)little_endian_read_32(packet, 15));
            }
            break;
        }

        case HCI_EVENT_CONNECTION_COMPLETE: {
            const uint8_t status = hci_event_connection_complete_get_status(packet);
            if (status == 0) {
                const hci_con_handle_t handle = hci_event_connection_complete_get_connection_handle(packet);
                bd_addr_t conn_addr;
                hci_event_connection_complete_get_bd_addr(packet, conn_addr);

                if (bt_is_connected() && handle == acl_handle) break;
                if (bt_is_connected() ||
                    (new_pair && bd_addr_cmp(current_device_addr, conn_addr) != 0)) {
                    hci_send_cmd(&hci_disconnect, handle, 0x13);
                    break;
                }

                // BTstack auto-accepts incoming connections internally, so our
                // CONNECTION_REQUEST-time reject is racing with hci_run() and
                // doesn't reliably block. Catch the connection here, after it
                // has completed but before we set up any state or request auth,
                // and disconnect immediately with auth-failure reason.
                //
                // Only block INCOMING connections (controller PAGE'd us, e.g. PS-only
                // auto-reconnect). Outgoing connections that we initiated via inquiry
                // (PS+Share user-explicit re-pair) have new_pair == true and are
                // allowed through so the blacklist entry can be removed at HID open.
                if (!new_pair && bt_blacklist_contains(conn_addr)) {
                    printf("[HCI] Incoming connection from blacklisted %s on handle=0x%04X - disconnecting\n",
                           bd_addr_to_str(conn_addr), handle);
                    hci_send_cmd(&hci_disconnect, handle, 0x05);
                    break;
                }

                pairing_backup.begin(conn_addr);
                acl_handle = handle;
                scan_probe.connect(to_ms_since_boot(get_absolute_time()));
                pending_control_cid = pending_interrupt_cid = 0;
                peer_opened_control = hid_setup_retiring = false;
                arm_hid_setup_timer();
                link_encrypted = false;
                hid_control_open = hid_interrupt_open = false;
                hid_channels_failed = false;
                bt_rssi = 0;
                bt_rssi_valid = false;
                bd_addr_copy(current_device_addr, conn_addr);
                printf("[HCI] ACL connected handle=0x%04X\n", handle);
                printf("[HCI] Request authentication on handle=0x%04X\n", handle);
                begin_setup_command(SetupRetry::Auth);
            } else {
                bd_addr_t failed_addr;
                hci_event_connection_complete_get_bd_addr(packet, failed_addr);
                if (!bt_is_connected() && new_pair && bd_addr_cmp(current_device_addr, failed_addr) == 0)
                    pairing_attempt_failed();
                printf("[HCI] ACL connect failed status=0x%02X\n", status);
            }
            break;
        }

        case HCI_EVENT_LINK_KEY_REQUEST: {
            bd_addr_t addr;
            hci_event_link_key_request_get_bd_addr(packet, addr);
            link_key_t link_key;
            link_key_type_t link_key_type;
            bool link = gap_get_link_key_for_bd_addr(addr, link_key, &link_key_type);
            if (link) {
                printf("[HCI] Link key request from %s, reply stored key type=%u\n", bd_addr_to_str(addr),
                       (unsigned int) link_key_type);
                hci_send_cmd(&hci_link_key_request_reply, addr, link_key);
            } else {
                printf("[HCI] Link key request from %s, no key, force re-pair\n", bd_addr_to_str(addr));
                hci_send_cmd(&hci_link_key_request_negative_reply, addr);
            }
            break;
        }

        case HCI_EVENT_USER_CONFIRMATION_REQUEST: {
            bd_addr_t addr;
            hci_event_user_confirmation_request_get_bd_addr(packet, addr);
            printf("[HCI] User confirmation request from %s, accept\n", bd_addr_to_str(addr));
            hci_send_cmd(&hci_user_confirmation_request_reply, addr);
            break;
        }

        case HCI_EVENT_PIN_CODE_REQUEST: {
            bd_addr_t addr;
            hci_event_pin_code_request_get_bd_addr(packet, addr);
            printf("[HCI] Legacy pin request from %s, reply 0000\n", bd_addr_to_str(addr));
            gap_pin_code_response(addr, "0000");
            break;
        }

        case HCI_EVENT_AUTHENTICATION_COMPLETE: {
            const uint8_t status = hci_event_authentication_complete_get_status(packet);
            const hci_con_handle_t handle = hci_event_authentication_complete_get_connection_handle(packet);
            if (handle != acl_handle || hid_setup_retiring || hid_channels_failed) break;
            printf("[HCI] Authentication complete handle=0x%04X status=0x%02X\n", handle, status);
            if (status != ERROR_CODE_SUCCESS) {
                link_encrypted = false;
                // Transient failures must not destroy a valid pairing.
                if (status == ERROR_CODE_PIN_OR_KEY_MISSING) {
                    pairing_backup.clear();
                    printf("[HCI] Authentication rejected, drop stored key for %s\n", bd_addr_to_str(current_device_addr));
                    gap_drop_link_key_for_bd_addr(current_device_addr);
                }
                retire_hid_setup();
                manual_power_note_activity();
                if (!pairing_window_open) gap_inquiry_start(30);
            } else {
                begin_setup_command(SetupRetry::Encrypt);
            }
            break;
        }

        case HCI_EVENT_ENCRYPTION_CHANGE: {
            const uint8_t status = hci_event_encryption_change_get_status(packet);
            const hci_con_handle_t handle = hci_event_encryption_change_get_connection_handle(packet);
            const uint8_t enabled = hci_event_encryption_change_get_encryption_enabled(packet);
            if (handle != acl_handle || hid_setup_retiring || hid_channels_failed) break;
            printf("[HCI] Encryption change handle=0x%04X status=0x%02X enabled=%u\n", handle, status, enabled);
            if (status != ERROR_CODE_SUCCESS || !enabled) {
                retire_hid_setup();
            } else if (!link_encrypted) {
                link_encrypted = true;
                pairing_backup.clear();
                arm_hid_setup_timer();
                advance_hid_setup();
            }
            break;
        }

        case HCI_EVENT_CONNECTION_REQUEST: {
            bd_addr_t addr;
            hci_event_connection_request_get_bd_addr(packet, addr);
            const uint32_t cod = hci_event_connection_request_get_class_of_device(packet);
            printf("[HCI] Incoming ACL request from %s cod=0x%06x\n", bd_addr_to_str(addr), (unsigned int) cod);
            if (bt_is_connected() || ((device_found || new_pair) && bd_addr_cmp(current_device_addr, addr) != 0)) {
                hci_send_cmd(&hci_reject_connection_request, addr, 0x0F);
                break;
            }
            if (bt_blacklist_contains(addr)) {
                printf("[HCI] Rejecting connection from %s (MAC is on persistent blacklist; re-pair via PS+Share)\n", bd_addr_to_str(addr));
                hci_send_cmd(&hci_reject_connection_request, addr, 0x0F);
                break;
            }
            if ((cod & 0x000F00) == 0x000500) {
                bd_addr_copy(current_device_addr, addr);
                gap_inquiry_stop();
                hci_send_cmd(&hci_accept_connection_request, addr, 0x01);
            }
            break;
        }

        case HCI_EVENT_DISCONNECTION_COMPLETE: {
            if (acl_handle == HCI_CON_HANDLE_INVALID ||
                hci_event_disconnection_complete_get_connection_handle(packet) != acl_handle ||
                hci_event_disconnection_complete_get_status(packet) != ERROR_CODE_SUCCESS) break;
            setup_retry.clear();
            radio_watch.event(to_ms_since_boot(get_absolute_time()));
            pairing_backup.rollback();
            if (!hid_channels_failed) reset_disconnected_hid();
            cancel_setup_timers();
            pending_control_cid = pending_interrupt_cid = 0;
#if !ENABLE_SERIAL
            // Hide the USB device when no controller is paired, whenever the host is awake --
            // even with wake on -- so it leaves DS4Windows/the host cleanly. Keep it on the bus
            // ONLY while the host is actually suspended (hiding then re-showing re-enumerates,
            // and a USB re-connect would wake a sleeping host; and wake needs the device present
            // to signal a wake). Wake-on no longer means "always stay on the bus" -- only "stay
            // during sleep".
            // ...but NOT when wake is enabled. Hiding the device while the host is
            // awake leaves nothing on the bus to suspend when the host later goes
            // to sleep: tud_suspend_cb never fires, host_suspended stays false, and
            // every wake path is gated on it - so turning the controller off and
            // THEN sleeping the PC made waking impossible. (Diagnostics from that
            // exact sequence: 0 suspends seen, 0 disconnects, wake refused.)
            // With wake on we stay on the bus so a later sleep can still be woken
            // from; with wake off we hide as before so the host and DS4Windows see
            // a clean removal. Upstream OmniSense reached the same conclusion.
            if (!tud_suspended()) {
                if (get_config().enable_wake) {
                    // Wake on: we must stay on the bus (or a later host sleep is
                    // invisible to us), but under our normal product ID that
                    // leaves DS4Windows showing a controller that is switched
                    // off. Re-enumerate under our IDLE product ID: same
                    // interfaces, different identity, so nothing recognises it
                    // as a controller while none is attached.
                    usb_set_idle_pid(true);
                    usb_schedule_reconnect();
                } else {
                    usb_cancel_reconnect();
                    usb_detach();         // wake off: leave the bus entirely
                }
            }
#endif
            gap_connectable_control(1);
            gap_discoverable_control(1);
            const uint8_t reason = hci_event_disconnection_complete_get_reason(packet);
            if (reason == 0x15 || (reason == 0x13 && !health.stale))
                manual_power_expect_disconnect();
            pairing_attempt_failed();
            acl_handle = HCI_CON_HANDLE_INVALID;
            link_options.disconnect();
            scan_probe.disconnect();
            check_dse = true;
            link_encrypted = false;
            hid_control_open = hid_interrupt_open = false;
#if !ENABLE_SERIAL
            usb_identity_pending = false;
#endif
            bt_rssi = 0;
            bt_rssi_valid = false;
            hid_control_cid = 0;
            while (queue_try_remove(&control_fifo, nullptr)) {}
            hid_interrupt_cid = 0;
            while (queue_try_remove(&send_fifo, NULL)) {}
            pending_send_valid = false;
            macro_power_off_pending = false;
            queued_controls = 0;
            native_queued = 0;
            reserved_valid = pending_reserved = false;
            consecutive_controls = 0;
            cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, false);
#if ENABLE_BATT_LED
            battery_led_on_disconnect();
#endif
            // Outside the flag for the same reason as its tick: the lightbar
            // notification is not the Pico LED. Without this a stage that fired
            // on the last connection would stay marked as fired and stay quiet.
            battery_notify_on_disconnect();
            printf("[HCI] Disconnected reason=0x%02X\n", reason);
            break;
        }

        case GAP_EVENT_RSSI_MEASUREMENT: {
            const hci_con_handle_t handle = gap_event_rssi_measurement_get_con_handle(packet);
            if (handle == acl_handle) {
                bt_rssi = static_cast<int8_t>(gap_event_rssi_measurement_get_rssi(packet));
                bt_rssi_valid = true;
                health.last_progress = to_ms_since_boot(get_absolute_time());
            }
            break;
        }
    }
}

static void finish_hid_setup() {
    setup_retry.clear();
    radio_watch.reply();
    new_pair = false;
    device_found = false;
    pairing_window_open = false;
    pairing_search_pending = false;
    if (acl_handle != HCI_CON_HANDLE_INVALID)
        link_options.begin(acl_handle, get_config().bt_flush_timeout,
                           get_config().bt_qos_latency_us, to_ms_since_boot(get_absolute_time()));
    // Successful pair removes this specific MAC from the persistent
    // blacklist (treated as user-explicit re-pair in PS+Share mode).
    bt_blacklist_remove(current_device_addr);

    if (!get_config().disable_pico_led) {
        cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, true);
    }
    inactive_time = get_absolute_time();
    health = {};
    health.last_input = health.last_progress = to_ms_since_boot(inactive_time);
    bt_hold_dock_disconnect();
    idle_touch_anchor[0] = idle_touch_anchor[1] = {};

    printf("Init DualSense\n");

    // 初始化手柄状态
    state_init();
    uint8_t report32[142]{};
    report32[0] = 0x32;
    report32[1] = 0x10; // reportSeqCounter
    report32[2] = 0x10 | 0 << 6 | 1 << 7;
    report32[3] = 0x3f; // 63 bytes
    state_set(report32 + 4,sizeof(SetStateData));
    bt_write(report32, sizeof(report32));

    const auto mtu = l2cap_get_remote_mtu_for_local_cid(hid_interrupt_cid);
    printf("[L2CAP] Remote Interrupt MTU: %d\n",mtu);

    wake_on_bt_connect();

    gap_connectable_control(false);
    gap_discoverable_control(false);
    scan_probe.ready();
    init_feature();
}

static void __not_in_flash_func(l2cap_packet_handler)(uint8_t packet_type, uint16_t channel, uint8_t *packet, uint16_t size) {
    (void) channel;

    if (packet_type == L2CAP_DATA_PACKET) {
        if (hid_setup_retiring || hid_channels_failed || packet == nullptr || size == 0) return;
        if (channel == hid_interrupt_cid) {
            if (size < 2) return;
            // printf("[L2CAP] HID Interrupt data len=%u\n", size);
            // printf_hexdump(packet, size);
            if (size >= 66 && packet[1] == 0x31 && !(packet[2] & 2)) {
                const auto now = get_absolute_time();
                const uint32_t ms = to_ms_since_boot(now);
                health.input(ms);
                if (scan_probe.monitoring) scan_probe.input(uint32_t(to_us_since_boot(now)), ms);
            }
            bt_data_callback(INTERRUPT, packet, size);
            if (size < 66 || packet[1] != 0x31 || (packet[2] & 3) != 1) return;

            const auto &config = get_config();
            const uint8_t timeout_minutes = config.disable_inactive_disconnect ? 0 : config.inactive_time;
            static uint8_t previous_timeout_minutes = 0;
            if (timeout_minutes != previous_timeout_minutes) {
                // Apply a new timeout from now, without charging past idle time against it.
                previous_timeout_minutes = timeout_minutes;
                inactive_time = get_absolute_time();
                return;
            }
            if (timeout_minutes == 0) return;

            const auto now = get_absolute_time();
            if (bt_touch_activity(packet + 3, size - 3) ||
                packet[3] < 120 || packet[3] > 140 ||
                packet[4] < 120 || packet[4] > 140 ||
                packet[5] < 120 || packet[5] > 140 ||
                packet[6] < 120 || packet[6] > 140 ||
                packet[7] > 0 || packet[8] > 0 ||
                packet[10] != 0x08 || packet[11] != 0x00 ||
                packet[12] != 0x00) {
                inactive_time = now;
            } else if (absolute_time_diff_us(inactive_time, now) >
                       static_cast<int64_t>(timeout_minutes) * 60 * 1000 * 1000) {
                printf("disconnect when inactive\n");
                inactive_time = now;
                if (bt_disconnect()) manual_power_expect_disconnect();
            }
        } else if (channel == hid_control_cid) {
            if (packet[0] == 0xA3 && size < 2) return;
            // A one-byte HID handshake does not identify the request it answers.
            if (!is_dse && size >= 3 && packet[0] == 0xA3 && packet[1] == 0x70) {
                printf("Connected DSE Controller\n");
                check_dse = false;
                is_dse = true;
                dse_on_connect();
#if !ENABLE_SERIAL
                // Upgrade the USB identity even if the initial wait already expired.
                usb_identity_pending = true;
#endif
            }
            if (packet[0] == 0xA3 && !dse_is_profile_report(packet[1])) {
                uint8_t report_id = packet[1];
                feature_data[report_id].assign(packet + 1, packet + size);
#if ENABLE_VERBOSE
                printf("[L2CAP] Stored Feature Report 0x%02X, len=%u\n", report_id, size - 1);
#endif
            }
            dse_on_control_packet(packet, size);
#if ENABLE_VERBOSE
            printf("[L2CAP] HID Control data len=%u\n", size);
            printf_hexdump(packet, size);
#endif
            bt_data_callback(CONTROL, packet, size);
        } else {
            printf("[L2CAP] Data on unknown channel 0x%04X (Interrupt: 0x%04X, Control: 0x%04X)\n",
                   channel, hid_interrupt_cid, hid_control_cid);
        }
        return;
    }

    const uint8_t event_type = hci_event_packet_get_type(packet);
    switch (event_type) {
        case L2CAP_EVENT_CHANNEL_OPENED: {
            if (hid_setup_retiring || hid_channels_failed || !bt_is_connected() ||
                l2cap_event_channel_opened_get_handle(packet) != acl_handle) break;
            const uint8_t status = l2cap_event_channel_opened_get_status(packet);
            const uint16_t local_cid = l2cap_event_channel_opened_get_local_cid(packet);
            const uint16_t psm = l2cap_event_channel_opened_get_psm(packet);
            if (!consume_hid_open(psm, local_cid)) break;
            if (status == 0) {
                if (psm == PSM_HID_CONTROL) {
                    printf("[L2CAP] HID Control opened cid=0x%04X\n", local_cid);
                    hid_control_cid = local_cid;
                    hid_control_open = true;

                    const auto mtu = l2cap_get_remote_mtu_for_local_cid(hid_control_cid);
                    printf("[L2CAP] Remote Control MTU: %d\n",mtu);
                } else if (psm == PSM_HID_INTERRUPT) {
                    printf("[L2CAP] HID Interrupt opened cid=0x%04X\n", local_cid);
                    hid_interrupt_cid = local_cid;
                    hid_interrupt_open = true;

                } else {
                    printf("[L2CAP] Unknown Channel psm: 0x%02X", psm);
                }

                advance_hid_setup();
            } else {
                hid_control_cid = 0;
                dse_on_disconnect();
                while (queue_try_remove(&control_fifo, nullptr)) {}
                hid_interrupt_cid = 0;
                hid_control_open = hid_interrupt_open = false;
                device_found = false;
                printf("[L2CAP] Open failed psm=0x%04X status=0x%02X\n", psm, status);
                retire_hid_setup();
            }
            break;
        }

        case L2CAP_EVENT_INCOMING_CONNECTION: {
            const uint16_t local_cid = l2cap_event_incoming_connection_get_local_cid(packet);
            const uint16_t psm = l2cap_event_incoming_connection_get_psm(packet);
            printf("[L2CAP] Incoming connection psm=0x%04X cid=0x%04X\n", psm, local_cid);
            if (!bt_is_connected() || l2cap_event_incoming_connection_get_handle(packet) != acl_handle ||
                hid_setup_retiring || hid_channels_failed || (psm != PSM_HID_CONTROL && psm != PSM_HID_INTERRUPT)) {
                l2cap_decline_connection(local_cid);
                break;
            }
            const bool control = psm == PSM_HID_CONTROL;
            uint16_t &pending = control ? pending_control_cid : pending_interrupt_cid;
            if (pending == local_cid) break;
            if (pending || (control ? hid_control_open : hid_interrupt_open)) {
                l2cap_decline_connection(local_cid);
                break;
            }
            if (control) peer_opened_control = true;
            pending = local_cid;
            l2cap_accept_connection(local_cid);
            break;
        }

        case L2CAP_EVENT_CHANNEL_CLOSED: {
            const uint16_t local_cid = l2cap_event_channel_closed_get_local_cid(packet);
            if (!local_cid || (local_cid != hid_control_cid && local_cid != hid_interrupt_cid)) break;
            printf("[L2CAP] Required HID channel closed cid=0x%04X\n", local_cid);
            hid_channels_failed = true;
            hid_control_open = hid_interrupt_open = false;
            hid_control_cid = hid_interrupt_cid = 0;
            reset_disconnected_hid();
            bt_disconnect();
            break;
        }

        case L2CAP_EVENT_CAN_SEND_NOW: {
            if (hid_control_cid && l2cap_event_can_send_now_get_local_cid(packet) == hid_control_cid) {
                bt_control_send_ready();
                break;
            }
            if (hid_interrupt_cid == 0 ||
                l2cap_event_can_send_now_get_local_cid(packet) != hid_interrupt_cid) break;
            // Check the lease before taking any packet or retry from the queue.
            audio_rear_sync();
            for (unsigned scanned = 0; scanned < kSendScanLimit; ++scanned) {
                if (!pending_send_valid) {
                    pending_send_valid = take_interrupt(pending_send, to_ms_since_boot(get_absolute_time()), state_suspend_release_pending());
                    pending_send_retries = 0;
                }
                if (!pending_send_valid) break;
                const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
                const bool audio = zero_gate::audio(pending_send.data + 1, pending_send.len - 1);
                const uint32_t age = now_ms - pending_send.enqueued_ms;
                if (audio && pending_send.native_audio) {
                    const uint32_t gap = now_ms - native_progress_ms;
                    auto &stats = g_audio_transport_stats;
                    if (gap > stats.max_native_gap_ms)
                        stats.max_native_gap_ms = gap > 65535u ? 65535u : static_cast<uint16_t>(gap);
                    if (gap >= kNativeRecoveryMs) {
                        if (!stats.recoveries) stats.first_stall_ms = now_ms;
                        ++stats.recoveries;
                        native_progress_ms = now_ms;
                    }
                    // Congestion is local to Bluetooth. Keep USB, Opus and the
                    // resampler running. Skip late audio without skipping controls.
                    if (age >= kNativeRecoveryMs || (age >= 48 && native_queued >= 3)) {
                        ++stats.native_trimmed;
                        ++stats.expired;
                        pending_send_valid = false;
                        continue;
                    }
                }
                const uint8_t retry_limit = pending_send.native_audio ? 5 : 2;
                const uint32_t retry_budget_ms = !audio ? kControlRetryMs :
                    (pending_send.native_audio ? kNativeRetryMs : kAudioRetryMs);
                // Catch up within the same send opportunity when several frames are late.
                const bool mixed = audio && !pending_send.native_audio;
                const bool backlog = mixed && age >= 32 && queue_get_level(&send_fifo) >= queued_controls + 3u;
                const bool expired_audio = mixed && (age >= kMixedAudioAgeMs || backlog);
                if (expired_audio || (pending_send_retries &&
                    now_ms - pending_send_failed_ms >= retry_budget_ms)) {
                    if (audio) {
                        if (expired_audio) ++g_audio_transport_stats.expired;
                        else ++g_audio_transport_stats.retry_expired;
                    }
                    pending_send_valid = false;
                    continue;
                } else {
                    // Preserve queued control transitions; only stale audio may inherit a newer STOP.
                    if (auto *queued = pending_send.data[1] == 0x36
                            ? const_cast<uint8_t *>(output_report_state(pending_send.data + 1, pending_send.len - 1))
                            : nullptr) {
                        // The enqueue checksum is still valid unless a motor field changed.
                        const uint8_t flags = queued[0], right = queued[2], left = queued[3], flags2 = queued[38];
                        state_refresh_rumble(queued);
                        if (flags != queued[0] || right != queued[2] ||
                            left != queued[3] || flags2 != queued[38])
                            fill_output_report_checksum(pending_send.data + 1, pending_send.len - 1);
                    }
                    const uint8_t status = l2cap_send(hid_interrupt_cid, pending_send.data, pending_send.len);
                    if (status == 0) {
                        auto &stats = g_audio_transport_stats;
                        if (audio) {
                            consecutive_controls = 0;
                            if (pending_reserved) ++stats.reserved_sent;
                        } else if (pending_send.data[1] == 0x31) {
                            if (consecutive_controls < 2) ++consecutive_controls;
                            ++stats.controls_sent;
                            if (pending_send.len >= 67) {
                                const auto *p = pending_send.data + 4;
                                if (p[1] & 0x1c) ++stats.lighting_sent;
                                if (p[0] & 0x0c) ++stats.trigger_sent;
                                if ((p[0] & 3) || (p[38] & 4)) ++stats.rumble_sent;
                            }
                        }
                    }
                    if (audio) {
                        if (age > g_audio_transport_stats.max_age_ms) g_audio_transport_stats.max_age_ms = age;
                        if (status == 0) {
                            ++g_audio_transport_stats.sent;
#ifdef DS5_AUDIO_PACKET_DIAGNOSTICS
                            if (pending_send.len == 1 + zero_gate::short_size && pending_send.data[1] == 0x32)
                                ++g_audio_transport_stats.sent_142;
                            else if (pending_send.len == 1 + 398 && pending_send.data[1] == 0x36)
                                ++g_audio_transport_stats.sent_398;
#endif
                            if (pending_send.native_audio) native_progress_ms = now_ms;
                        }
                        else if (status == BTSTACK_ACL_BUFFERS_FULL && pending_send_retries >= retry_limit)
                            ++g_audio_transport_stats.retry_exhausted;
                        else if (status != BTSTACK_ACL_BUFFERS_FULL) ++g_audio_transport_stats.send_error;
                    }
                    if (status == 0) {
                        // data includes the A2 prefix. Mic-status-only 0x32
                        // reports carry seven bytes, not a SetStateData block.
                        const auto *p = pending_send.data + 1;
                        const auto n = pending_send.len - 1;
                        if (const auto *state = output_report_state(p, n)) {
                            state_report_sent(state, pending_send.lightbar_restore);
                            // Older queued effects must drain before accepting the suspend OFF.
                            if (state_suspend_release_pending() && queue_is_empty(&send_fifo))
                                state_suspend_release_sent(state);
                        }
                    }
                    if (status == BTSTACK_ACL_BUFFERS_FULL && pending_send_retries < retry_limit) {
                        if (pending_send_retries == 0) pending_send_failed_ms = now_ms;
                        ++pending_send_retries;
                        if (audio) ++g_audio_transport_stats.retries;
                    } else {
                        pending_send_valid = false;
                    }
                    if (status != 0) {
                        static uint32_t last_warning_ms = 0;
                        if (now_ms - last_warning_ms >= 1000) {
                            last_warning_ms = now_ms;
                            printf("[L2CAP] L2CAP Send Error, Status: 0x%02X\n", status);
                        }
                    }
                }
                break; // A real send attempt consumes this send-ready opportunity.
            }
            if (pending_send_valid || reserved_valid || !queue_is_empty(&send_fifo)) {
                interrupt_request_ms = to_ms_since_boot(get_absolute_time());
                l2cap_request_can_send_now_event(hid_interrupt_cid);
            }
            break;
        }
    }
}

bool bt_control_send(const uint8_t *data, uint16_t len) {
    if (!data || !len || len > MTU_CONTROL || !hid_control_cid || !hid_control_open ||
        len > l2cap_get_remote_mtu_for_local_cid(hid_control_cid)) return false;
    ControlSend item{};
    memcpy(item.data, data, len); item.len = len;
    if (!queue_try_add(&control_fifo, &item)) {
        if (control_error_log_due()) printf("[L2CAP] Control queue full; command rejected\n");
        return false;
    }
    l2cap_request_can_send_now_event(hid_control_cid);
    return true;
}

void bt_discard_audio() {
    reserved_valid = false;
    consecutive_controls = 0;
    native_queued = 0;
    if (pending_send_valid && zero_gate::audio(pending_send.data + 1, pending_send.len - 1)) pending_send_valid = false;
    const uint count = queue_get_level(&send_fifo);
    static send_element item;
    for (uint i=0; i<count; ++i) {
        if (!queue_try_remove(&send_fifo, &item)) break;
        if (!zero_gate::audio(item.data + 1, item.len - 1)) queue_try_add(&send_fifo, &item);
    }
}

void bt_discard_speaker_audio() {
    const auto strip = [](send_element &packet) {
        if (audio_strip_speaker_payload(packet.data + 1, packet.len - 1, packet.native_audio))
            fill_output_report_checksum(packet.data + 1, packet.len - 1);
    };
    if (pending_send_valid) strip(pending_send);
    if (reserved_valid) strip(reserved_audio);
    const uint count = queue_get_level(&send_fifo);
    static send_element item;
    for (uint i = 0; i < count; ++i) {
        if (!queue_try_remove(&send_fifo, &item)) break;
        strip(item);
        queue_try_add(&send_fifo, &item);
    }
}

void __not_in_flash_func(bt_write)(const uint8_t *data, const uint16_t len) {
    if (data == nullptr || len < 4 || len > sizeof(send_element::data) - 1) return;
    if (hid_interrupt_cid == 0) return;
    const bool audio = zero_gate::audio(data, len);
    if (audio && get_config().auto_haptics_enable == 0 && !native_audio_waiting()) {
        native_progress_ms = to_ms_since_boot(get_absolute_time());
        consecutive_controls = 0;
    }
    // Compare the last queued control only. The pending retry is outside the FIFO.
    const bool control = data[0] == 0x31;
    if (control && len >= 66 && queued_controls && last_control_len == len &&
        memcmp(last_control_state, data + 3, 32) == 0 &&
        memcmp(last_control_state + 36, data + 39, 27) == 0) {
        ++g_audio_transport_stats.duplicate_controls;
        return;
    }
    const bool reserve = audio && get_config().auto_haptics_enable == 0 &&
        (reserved_valid || queued_controls >= 2);
    // Core0 owns all FIFO access. Evict only the oldest queued audio;
    // rotating the original count preserves the order of every remaining report.
    if (!reserve && ((audio && queue_get_level(&send_fifo) >= kAudioQueueLimit) || queue_is_full(&send_fifo))) {
        const uint count = queue_get_level(&send_fifo);
        bool removed = false;
        static send_element retained;
        for (uint i = 0; i < count; ++i) {
            if (!queue_try_remove(&send_fifo, &retained)) break;
            // Free a superseded RGB report before refusing a new trigger/STOP.
            // Never compare the original tail against the rotated head.
            if (control && !removed && i + 1 < count && next_light_supersedes(retained)) {
                removed = true;
                --queued_controls;
                ++g_audio_transport_stats.merged_lights;
                if (i == 0) break;
                continue;
            }
            if (!removed && zero_gate::audio(retained.data + 1, retained.len - 1)) {
                removed = true;
                if (retained.native_audio) --native_queued;
                ++g_audio_transport_stats.overflow;
                if (i == 0) break;  // No preceding packets were rotated.
                continue;
            }
            queue_try_add(&send_fifo, &retained);
        }
        if (!removed && audio) { ++g_audio_transport_stats.overflow; return; }
    }
    static send_element packet{};
    const auto *state = output_report_state(data, len);
    packet.lightbar_restore = state && state_report_is_lightbar_restore(state);
    packet.native_audio = audio && get_config().auto_haptics_enable == 0;
    packet.enqueued_ms = to_ms_since_boot(get_absolute_time());
    packet.len = len + 1;
    packet.data[0] = 0xA2;
    memcpy(packet.data + 1, data, len);
    if (len == 398 && data[0] == 0x36)
        fill_output_report_checksum(packet.data + 1, len, audio_crc_table);
    else
        fill_output_report_checksum(packet.data + 1, len);

    if (reserve) {
        if (reserved_valid) ++g_audio_transport_stats.reserved_replaced;
        reserved_audio = packet;
        reserved_valid = true;
        return;
    }
    if (!queue_try_add(&send_fifo, &packet)) {
        if (control) ++g_audio_transport_stats.control_drops;
        if (audio) ++g_audio_transport_stats.overflow;
        static uint32_t last_warning_ms = 0;
        const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
        if (now_ms - last_warning_ms >= 1000) {
            last_warning_ms = now_ms;
        printf("[L2CAP bt_write] Error: Failed to add packet to send FIFO\n");
        }
        return;
    }
    if (control) {
        ++queued_controls;
        if (queued_controls > g_audio_transport_stats.peak_controls)
            g_audio_transport_stats.peak_controls = queued_controls;
        last_control_len = len;
        if (len >= 66) memcpy(last_control_state, packet.data + 4, sizeof(last_control_state));
    }
    if (packet.native_audio) ++native_queued;
    const auto depth_after_add = queue_get_level(&send_fifo);
    if (depth_after_add == 1) {
        interrupt_request_ms = packet.enqueued_ms;
        l2cap_request_can_send_now_event(hid_interrupt_cid);
    }
}

uint16_t get_feature_data(uint8_t reportId, uint16_t len, uint8_t *buffer) {
    const auto report = feature_data.find(reportId);
    const bool has_cached_report = report != feature_data.end();
    uint16_t copied = 0;
    if (buffer && len && has_cached_report && report->second.size() > 1) {
        const auto &bytes = report->second;
        copied = std::min<size_t>(len, bytes.size() - 1);
        memcpy(buffer, bytes.data() + 1, copied);
    }
    if (!has_cached_report ||
        // Get Test Command Result
        reportId == 0x81 ||
        // DSE: Set Profile Save?
        reportId == 0x63 ||
        reportId == 0x65 ||
        reportId == 0x64 ||
        // DSE profile slots: return cache, but refetch in background so the
        // PS app's unlock(0x80) -> re-read flow sees fresh controller data.
        dse_is_profile_report(reportId)
    ) {
        if (hid_control_cid != 0) {
            uint8_t get_feature[] = {0x43, reportId};
            bt_control_send(get_feature, sizeof(get_feature));
#if ENABLE_VERBOSE
            printf("[L2CAP] Requesting Get Feature Report 0x%02X\n", reportId);
#endif
        }
    }
    return copied;
}

bool set_feature_data(uint8_t reportId, uint8_t *data, uint16_t len) {
    // Report id participates in the CRC. Bound the transaction by both MTUs.
    if (data == nullptr || len < 4 || len > MTU_CONTROL - 2) return false;
    if (hid_control_cid != 0 && hid_control_open &&
        len + 2 <= l2cap_get_remote_mtu_for_local_cid(hid_control_cid)) {
        static uint8_t get_feature[MTU_CONTROL]; // core0 only
        get_feature[0] = 0x53;
        get_feature[1] = reportId;
        memcpy(get_feature + 2, data, len);
        fill_feature_report_checksum(get_feature + 1, len + 1);
        const bool queued = bt_control_send(get_feature, len + 2);
#if ENABLE_VERBOSE
        printf("[L2CAP] Requesting Set Feature Report 0x%02X\n", reportId);
        printf_hexdump(get_feature, len + 2);
#endif
        return queued;
    }
    return false;
}

void bt_power_off_controller() {
    manual_power_expect_disconnect();
    uint8_t bluetooth_control[47]{};
    bluetooth_control[0] = 0x02; // DualSense Bluetooth control: 1=on, 2=off.
    set_feature_data(0x08, bluetooth_control, sizeof(bluetooth_control));
}

void bt_macro_power_off_task(bool requested) {
    static uint32_t started_ms = 0;
    if (!macro_power_off_pending && !requested) return;
    if (!bt_is_ready()) {
        macro_power_off_pending = false;
        return;
    }
    const uint32_t now = to_ms_since_boot(get_absolute_time());
    if (!macro_power_off_pending) {
        macro_power_off_pending = true;
        started_ms = now;
    }
    if (now - started_ms >= kControlRetryMs) {
        macro_power_off_pending = false;
        return;
    }
    if (queue_is_full(&control_fifo)) return;
    // Core0 owns the queue. Once there is space, submit this request only once.
    bt_power_off_controller();
    macro_power_off_pending = false;
}

void init_feature() {
    feature_data.clear();
    check_dse = true;
    is_dse = false;
#if !ENABLE_SERIAL
    usb_feature_started_ms = to_ms_since_boot(get_absolute_time());
    usb_identity_pending = true;
#endif
    get_feature_data(0x09, 20);
    get_feature_data(0x20, 64);
    get_feature_data(0x22, 64);
    get_feature_data(0x05, 41);
    // DSE
    // check DSE by request 0x70 feature report. DSE return DEFAULT
    // If len == 1, it's DS5
    get_feature_data(0x70, 64);
}
