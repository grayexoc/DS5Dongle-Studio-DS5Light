//
// Created by awalol on 2026/3/5.
//
// Audio auto-haptics modifications (c) 2026 artzox — MIT License.
// The audio-derived auto-haptics here were inspired by loteran's earlier
// auto-haptics work on the DS5Dongle; the DSP was rewritten, but loteran's
// state_set-in-RAM insight made stock-clock actuation possible. With thanks.
//

/*
 * This Source Code Form is subject to the terms of the Mozilla Public
 * License, v. 2.0. If a copy of the MPL was not distributed with this
 * file, You can obtain one at https://mozilla.org/MPL/2.0/.
 */

#include "audio.h"
#include "audio_efficiency.h"
#include "profile_chime.h"
#include "haptic_mix.h"
#include "haptic_math.h"
#include "haptic_impact_texture.h"
#include "haptic_bass_carrier.h"
#include "output_diagnostics.h"
#include "rear_route_lease.h"
#include "bt.h"
#include "resample.h"
#include "speaker_resample.h"
#include "tusb.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <atomic>
#include "opus.h"
#include "utils.h"
#include "pico/multicore.h"
#include "pico/platform.h"
#include "pico/flash.h"
#include "pico/util/queue.h"
#include "config.h"
#include "state_mgr.h"
#include "zero_gate.h"
#include "usb.h"
#include "wake.h"

#define INPUT_CHANNELS    4
#define OUTPUT_CHANNELS   2
#define SAMPLE_SIZE       64
#define REPORT_SIZE       398
static_assert(REPORT_SIZE <= BT_INTERRUPT_PAYLOAD_MAX);
#define REPORT_ID         0x36
constexpr uint16_t speaker_tag_offset = 142;
constexpr uint16_t speaker_payload_size = 200;
// #define VOLUME_GAIN       2
// #define BUFFER_LENGTH     48
#define MIC_CHANNELS      1
#define MIC_FRAMES        480
#define MIC_OPUS_SIZE     71   // bytes per opus-encoded mic frame from the DualSense

using std::clamp;
using std::max;

static WDL_Resampler resampler;
static uint8_t reportSeqCounter = 0;
static uint8_t packetCounter = 0;
static bool plug_headset = false;
static bool headset_state_known = false;
static uint32_t mic_stream_generation = 0;
static bool mic_active = false; // host has opened the mic IN interface (alt != 0)
alignas(8) static uint32_t audio_core1_stack[8192];
queue_t audio_fifo;
queue_t mic_fifo;
queue_t mic_decode_fifo;
// Diagnostic: live channel detection, read via config field 0x20.
volatile uint16_t g_diag_bytes_read = 0;
volatile uint16_t g_diag_ch01_peak = 0; // peak |sample| ch0-1 (DSP input)
volatile uint16_t g_diag_ch23_peak = 0; // peak |sample| ch2-3 (native actuators)
uint16_t g_diag_rear_left_peak = 0, g_diag_rear_right_peak = 0;
uint32_t g_diag_usb_audio_blocks = 0;
static std::atomic<uint32_t> haptic_packet_peaks{0};

uint32_t audio_diagnostic_haptics_packet() {
    return haptic_packet_peaks.load(std::memory_order_relaxed);
}
volatile uint8_t  g_diag_actual_ch  = 0;
// Incoming DS4Windows rumble-emulation motor values (0-255), blended into the
// actuator signal in Mix mode when auto-haptics is on.
volatile uint8_t g_rumble_l = 0;
volatile uint8_t g_rumble_r = 0;
// Peak-hold copies for diagnostics. The portal polls once per second while a
// rumble burst can last 100 ms, so an instantaneous reading misses most of
// them and "zero" proves nothing. These latch the highest value seen and are
// cleared when the portal reads them, so ANY rumble in the interval shows up.
volatile uint8_t g_rumble_peak_l = 0;
volatile uint8_t g_rumble_peak_r = 0;
// Sticky OR of the host's rumble-related request flags (bit0 EnableRumble-
// Emulation, bit1 UseRumbleNotHaptics), also cleared on read: shows what the
// game ASKED for, independent of what it actually put in the motor bytes.
volatile uint8_t g_rumble_flags_seen = 0;
// Auto-haptics activity + level meters (portal Device tab). Same sampling-proof
// design as the rumble peaks above: a ~1 Hz poll must not miss a short burst, so
// each latches its max and is cleared when the portal reads it.
//  g_ah_frames   - audio frames delivered on the USB audio-out endpoint since the
//                  last read. Non-zero => the bridge (ds5audio.py) is streaming,
//                  even during game silence; zero => nothing arriving (the usual
//                  reason auto-haptics "does nothing" is the script not running).
//  g_ah_in_peak  - peak magnitude of the selected DSP input pair, 0-255.
//  g_ah_out_peak - peak derived-haptic OUTPUT 0-255 the DSP is generating, taken
//                  before native passthrough / converted rumble are mixed in, so
//                  it reflects only what auto-haptics itself produces.
volatile uint16_t g_ah_frames   = 0;
volatile uint8_t  g_ah_in_peak  = 0;
volatile uint8_t  g_ah_out_peak = 0;
// Short-window peak holds for the OLED graph. Unlike the portal meters above,
// these are consumed at the display cadence (8 Hz) and do not require polling.
volatile uint8_t  g_oled_ah_input_peak = 0;
volatile uint8_t  g_oled_ah_output_peak = 0;
// Latest L2 (left trigger) analog position from the controller's input report,
// used by the L2-gated R2 adaptive-trigger feature.
volatile uint8_t g_l2_pos = 0;
volatile uint8_t g_r2_pos = 0; // R2 (right trigger) analog position, for r2t on-press gating
volatile uint8_t g_l1_btn = 0; // L1 shoulder (digital), for shoulder-gated adaptive triggers
volatile uint8_t g_r1_btn = 0; // R1 shoulder (digital)
struct SpeakerFrame { uint8_t data[200]; uint32_t encoded_ms, sequence; };
static SpeakerFrame opus_frames[2];
static uint8_t opus_head = 0, opus_count = 0;
struct SpeakerStats {
    uint32_t published = 0, consumed = 0, overflow = 0, stale = 0, underrun = 0;
    uint32_t rejected_generation = 0, last_sequence = 0, resets = 0;
    // Single writer per field: PCM counters on core0, encode failures on core1.
    uint32_t pcm_created = 0, pcm_dropped = 0;
    std::atomic<uint32_t> encode_failed{0};
};
static SpeakerStats g_speaker_stats;
critical_section_t opus_cs;
// Protected by opus_cs. Only core0 changes the generation; core1 tags results.
static uint32_t speaker_generation = 1;
static const uint8_t *startup_silence = nullptr;
// All result queue access, including reset, is protected by opus_cs.
static uint8_t opus_silence_buf[2][speaker_payload_size]{};
static std::atomic<uint8_t> opus_silence_mask{0};
static bool speaker_was_enabled = true;
static bool speaker_filters_reset = false;
static std::atomic<bool> audio_link_active{false};
static std::atomic<bool> worker_pending{false};

static inline void notify_audio_worker() {
    worker_pending.store(true, std::memory_order_release);
    __dsb();
    __sev();
}
// 0=running, 1=request, 2=prepared (cancellable), 3=committed.
static std::atomic<uint8_t> audio_stop_state{0};
static std::atomic<bool> audio_worker_failed{false};
static std::atomic<bool> mic_decoder_ready{false};
static uint32_t last_audio_input_ms = 0;
static bool audio_input_seen = false;
static ProfileChime profile_chime;
bool audio_profile_chime() {
#if DISABLE_SPEAKER_PROC
    return false;
#else
    if (!bt_is_ready() || wake_host_is_suspended()) return false;
    profile_chime.start(to_ms_since_boot(get_absolute_time()), time_us_32());
    return true;
#endif
}
bool spk_active = false;
// TinyUSB callbacks and tagged diagnostic dispatch are serialized on core 0.
static UsbPlaybackObservation playback_observation;
static RearRouteLease rear_lease;
static RearRouteLease::Rear rear_policy = RearRouteLease::Rear::Legacy;
static uint32_t rear_link_epoch = 0;

enum class StreamReset { None, UsbSessionEnded, FlushUsb };
static StreamReset stream_reset_requested = StreamReset::None;
void audio_reset_stream() {
    stream_reset_requested = StreamReset::FlushUsb;
    audio_input_seen = false;
}
static bool rear_route_ready() {
    const auto &cfg = get_config();
    return bt_is_ready() && !usb_xinput_active() && !wake_host_is_suspended() &&
           cfg.auto_haptics_enable == 2 && cfg.ah_dsp_source == 1 && cfg.auto_mute_replace;
}

void audio_rear_sync() {
    if (rear_lease.idle() && rear_policy == RearRouteLease::Rear::Legacy) return;
    const auto policy = rear_lease.rear(config_revision(), rear_link_epoch, playback_observation,
                                       rear_route_ready(), to_ms_since_boot(get_absolute_time()));
    if (policy == rear_policy) return;
    rear_policy = policy;
    bt_discard_audio();
    audio_reset_stream();
}

void audio_rear_link_disconnected() {
    ++rear_link_epoch;
    audio_rear_sync();
}

bool audio_rear_idle_for_settings() {
    audio_rear_sync();
    return rear_route_ready() && rear_policy == RearRouteLease::Rear::Legacy && playback_observation.known &&
           !playback_observation.active && playback_observation.local_discard_complete;
}

uint32_t audio_rear_request(uint8_t operation, uint32_t attempt, uint32_t revision,
                            uint32_t link_epoch, uint32_t generation, uint32_t sequence) {
    const uint32_t current = config_revision();
    const uint32_t now = to_ms_since_boot(get_absolute_time());
    const bool ready = rear_route_ready();
    uint32_t result = 0;
    if (operation == 1 && attempt == 0 && sequence == 0)
        result = rear_lease.arm({revision, link_epoch, generation}, current, rear_link_epoch,
                                playback_observation, ready, now);
    else if (operation == 2 && sequence == 0 &&
             rear_lease.commit(attempt, {revision, link_epoch, generation}, current, rear_link_epoch,
                               playback_observation, ready, now))
        result = attempt;
    else if (operation == 3 && revision == current && link_epoch == rear_link_epoch &&
             generation == playback_observation.generation &&
             rear_lease.renew(attempt, sequence, current, rear_link_epoch, playback_observation, ready, now))
        result = attempt;
    audio_rear_sync();
    return result;
}

static_assert(std::atomic<bool>::is_always_lock_free);
static_assert(std::atomic<uint8_t>::is_always_lock_free);

bool audio_prepare_sleep() {
#if !DISABLE_SPEAKER_PROC
    if (audio_worker_failed.load(std::memory_order_acquire)) return true;
    audio_stop_state.store(1, std::memory_order_release);
    __sev();
    const uint32_t started = to_ms_since_boot(get_absolute_time());
    while (audio_stop_state.load(std::memory_order_acquire) != 2) {
        if (to_ms_since_boot(get_absolute_time()) - started >= 2000) {
            uint8_t requested = 1;
            if (audio_stop_state.compare_exchange_strong(requested, 0)) {
                __sev();
                return false;
            }
            if (requested == 2) break;
        }
        sleep_ms(1);
    }
    audio_stop_state.store(3, std::memory_order_release);
    __sev();
#endif
    return true;
}

bool audio_haptics_stream_active() {
    return bt_is_ready() && audio_input_seen &&
        to_ms_since_boot(get_absolute_time()) - last_audio_input_ms < 60;
}

bool audio_processing_active() {
    return bt_is_ready() && (audio_mic_active() ||
        (audio_input_seen && to_ms_since_boot(get_absolute_time()) - last_audio_input_ms < 200));
}

struct audio_raw_element {
    uint32_t sequence;
    uint32_t generation;
    uint8_t channels;
    bool muted;
    float data[512 * 2];
};
// One producer, two queued, one encoder. Only exchange indices after a full block.
static audio_raw_element speaker_blocks[4];
static uint8_t producer_block = 3;
static queue_t free_speaker_blocks;

static void __not_in_flash_func(release_speaker_block)(uint8_t index) {
    const bool released = queue_try_add(&free_speaker_blocks, &index);
    hard_assert(released); // ownership invariant; never duplicate a free index
}

static void __not_in_flash_func(discard_speaker_queue)() {
    uint8_t index;
    while (queue_try_remove(&audio_fifo, &index)) release_speaker_block(index);
}

static void __not_in_flash_func(publish_speaker_block)(uint32_t generation,
                                                     uint8_t channels, bool muted) {
    const uint32_t sequence = ++g_speaker_stats.pcm_created;
    uint8_t index;
    bool free = queue_try_remove(&free_speaker_blocks, &index);
    if (!free && queue_try_remove(&audio_fifo, &index)) {
        ++g_speaker_stats.pcm_dropped;
        free = true;
    }
    if (!free) { ++g_speaker_stats.pcm_dropped; return; }
    std::swap(index, producer_block);
    speaker_blocks[index].sequence = sequence;
    speaker_blocks[index].generation = generation;
    speaker_blocks[index].channels = channels;
    speaker_blocks[index].muted = muted;
    if (queue_is_full(&audio_fifo)) {
        uint8_t old;
        if (queue_try_remove(&audio_fifo, &old)) { ++g_speaker_stats.pcm_dropped; release_speaker_block(old); }
    }
    if (!queue_try_add(&audio_fifo, &index)) { ++g_speaker_stats.pcm_dropped; release_speaker_block(index); }
}
struct mic_element {
    uint32_t generation;
    uint8_t data[MIC_OPUS_SIZE];
};
struct mic_decode_element {
    uint32_t generation;
    int16_t data[MIC_FRAMES * MIC_CHANNELS];
    uint16_t len;
};


uint8_t audio_diagnostic_route() {
#if DISABLE_SPEAKER_PROC
    return 0;
#else
    return bt_is_ready() && headset_state_known ? (plug_headset ? 2 : 1) : 0;
#endif
}

void audio_diagnostic_snapshot(uint8_t *data) {
    // Core0 owns PCM drops. Core1 owns encode failures. The output queue
    // counters share the queue's lock with its publisher and consumer.
    critical_section_enter_blocking(&opus_cs);
    const uint32_t counters[] = {g_speaker_stats.pcm_dropped,
        g_speaker_stats.encode_failed.load(std::memory_order_relaxed),
        g_speaker_stats.underrun, g_speaker_stats.stale};
    critical_section_exit(&opus_cs);
    memcpy(data, counters, sizeof(counters));
}

void set_headset(bool state) {
    headset_state_known = true;
    if (plug_headset == state) return;
    plug_headset = state;
#if !DISABLE_SPEAKER_PROC
    bt_discard_speaker_audio();
#endif
}

bool audio_strip_speaker_payload(uint8_t *report, uint16_t length, bool native) {
    // Native reports remove the 65-byte SetStateData segment.
    const uint16_t tag = speaker_tag_offset - (native ? 65 : 0);
    if (length != REPORT_SIZE || report[0] != REPORT_ID || report[tag + 1] != speaker_payload_size ||
        (report[tag] != 0x93 && report[tag] != 0x96)) return false;
    memset(report + tag, 0, 2 + speaker_payload_size);
    return true;
}

// Called from tud_audio_set_itf_cb when the host opens/closes the mic IN
// interface. Gates controller-mic streaming so it only runs while recording.
static void reset_mic_stream() {
    ++mic_stream_generation;
    tud_audio_clear_ep_in_ff();
    while (queue_try_remove(&mic_fifo, nullptr)) {}
}

void audio_restart_after_policy_save() {
    // Flash writes pause both cores. Discard audio from before that pause while
    // keeping the USB alternate settings and the Bluetooth link in place.
    audio_reset_stream();
    bt_discard_audio();
    if (mic_active) reset_mic_stream();
}

void audio_mic_policy_changed() {
    reset_mic_stream();
    if (mic_active && bt_is_ready()) update_mic_status();
}

void set_mic_active(bool active) {
    if (mic_active != active) reset_mic_stream();
    mic_active = active;
    update_mic_status();
}

void audio_usb_session_reset() {
    // Discard the old FIFO now. The next audio loop may already see a new alt setting.
    if (spk_active || audio_input_seen || stream_reset_requested == StreamReset::FlushUsb) {
        tud_audio_clear_ep_out_ff();
        bt_discard_audio();
    }
    spk_active = false;
    audio_usb_playback_invalidate();
    audio_input_seen = false;
    stream_reset_requested = StreamReset::UsbSessionEnded;
    if (mic_active) set_mic_active(false);
}

void audio_usb_playback_alt(uint8_t alt) {
    playback_observation.set_alternate(alt);
    spk_active = alt != 0;
    if (!alt) audio_reset_stream();
}

void audio_usb_playback_invalidate() {
    playback_observation.invalidate();
}

void audio_diagnostic_usb_playback(uint8_t *data) {
    const auto &state = playback_observation;
    data[0] = 1;
    data[1] = (state.known ? 1 : 0) | (state.active ? 2 : 0);
    const uint32_t values[] = {state.generation, state.opens, state.closes, state.invalidations,
                               config_revision()};
    std::memcpy(data + 2, values, sizeof(values));
    data[22] = state.local_discard_complete ? 2 : 1;
    std::memcpy(data + 23, &rear_link_epoch, sizeof(rear_link_epoch));
    data[27] = 1;  // rear-control lease command version
    data[28] = 1;  // conditional route apply command version
    data[29] = 1;  // conditional intensity apply command version
}

bool audio_mic_active() {
    return mic_active && !get_config().disable_mic && mic_decoder_ready.load(std::memory_order_acquire);
}

void update_mic_status() {
    uint8_t pkt[142]{};
    pkt[0] = 0x32;
    pkt[1] = reportSeqCounter << 4;
    reportSeqCounter = (reportSeqCounter + 1) & 0x0F;
    pkt[2] = 0x11 | 0 << 6 | 1 << 7;
    pkt[3] = 7;
    pkt[4] = audio_mic_active() ? 0b11111111 : 0b11111110;
    const auto buf_len = get_config().audio_buffer_length;
    pkt[5] = buf_len;
    pkt[6] = buf_len;
    pkt[7] = buf_len;
    pkt[8] = buf_len;
    pkt[9] = buf_len;
    pkt[10] = packetCounter++;
    bt_write(pkt,sizeof(pkt));
}

static void publish_speaker_frame(const uint8_t *data, uint32_t generation, uint32_t sequence) {
    critical_section_enter_blocking(&opus_cs);
    if (generation == speaker_generation) {
        if (opus_count == 2) { opus_head ^= 1; --opus_count; ++g_speaker_stats.overflow; }
        auto &frame = opus_frames[(opus_head + opus_count) % 2];
        memcpy(frame.data, data, sizeof(frame.data));
        frame.encoded_ms = to_ms_since_boot(get_absolute_time());
        ++g_speaker_stats.published;
        frame.sequence = sequence;
        ++opus_count;
    } else { ++g_speaker_stats.rejected_generation; }
    critical_section_exit(&opus_cs);
}

static bool take_speaker_frame(uint8_t *data) {
    bool found = false;
    critical_section_enter_blocking(&opus_cs);
    const uint32_t now = to_ms_since_boot(get_absolute_time());
    if (opus_count) startup_silence = nullptr;
    while (opus_count) {
        const auto &frame = opus_frames[opus_head];
        opus_head ^= 1;
        --opus_count;
        if (now - frame.encoded_ms >= 25) { ++g_speaker_stats.stale; continue; }
        if (data) memcpy(data, frame.data, sizeof(frame.data));
        ++g_speaker_stats.consumed;
        g_speaker_stats.last_sequence = frame.sequence;
        found = true;
        break;
    }
    if (data && !found && startup_silence) {
        memcpy(data, startup_silence, sizeof(opus_frames[0].data));
        found = true;
    }
    startup_silence = nullptr;
    if (data && !found) ++g_speaker_stats.underrun;
    critical_section_exit(&opus_cs);
    return found;
}

void __not_in_flash_func(audio_loop)(bool usb_available) {
    audio_rear_sync();
    if (bt_input_stale()) {
        if (usb_available) tud_audio_clear_ep_out_ff();
        return;
    }
    const bool connected = bt_is_ready();
    static bool was_connected = false;
    static uint audio_buf_pos = 0;
    static int8_t haptic_buf[SAMPLE_SIZE];
    static int haptic_buf_pos = 0;
    static uint8_t packet_peak_l = 0, packet_peak_r = 0;
    static uint8_t usb_remainder[CFG_TUD_AUDIO_FUNC_1_N_CHANNELS_RX * sizeof(int16_t)]{};
    static uint usb_remainder_bytes = 0;
    static uint8_t previous_mode = 0xff;
    static bool native_pcm_started = false;
    static zero_gate::Gate gate;
    const uint8_t mode = get_config().auto_haptics_enable;
    const bool link_changed = connected != was_connected;
    if (link_changed) {
        audio_link_active.store(connected, std::memory_order_release);
        __sev();
    }
    const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
    const bool reset_stream = stream_reset_requested != StreamReset::None || link_changed ||
        previous_mode != mode || (audio_input_seen &&
        now_ms - last_audio_input_ms >= 60);
    const bool discard_usb = stream_reset_requested == StreamReset::FlushUsb || link_changed;
    previous_mode = mode;
    stream_reset_requested = StreamReset::None;
    if (reset_stream) {
        gate = {};
        bt_discard_audio();
        speaker_filters_reset = true;
        was_connected = connected;
        audio_input_seen = false;
        g_diag_rear_left_peak = g_diag_rear_right_peak = 0;
        audio_buf_pos = 0;
        haptic_buf_pos = 0;
        native_pcm_started = false;
        packet_peak_l = packet_peak_r = 0;
        haptic_packet_peaks.store(0, std::memory_order_relaxed);
        usb_remainder_bytes = 0;
        resampler.Reset();
        if (discard_usb) tud_audio_clear_ep_out_ff();
    }
    if (!connected) profile_chime.stop();
    const bool chiming = connected && profile_chime.active(now_ms);
    const bool speaker_enabled = connected && (!get_config().disable_speaker || chiming);
#if !DISABLE_SPEAKER_PROC
    // Observe transitions even when no USB audio arrives. Never reset core1's
    // encoder here: the worker owns it.
    static bool speaker_was_headset = false;
    const bool speaker_route_changed = speaker_was_headset != plug_headset;
    if (speaker_enabled != speaker_was_enabled || reset_stream || speaker_route_changed) {
        speaker_was_enabled = speaker_enabled;
        speaker_was_headset = plug_headset;
        speaker_filters_reset = true;
        audio_buf_pos = 0;
        critical_section_enter_blocking(&opus_cs);
        ++speaker_generation;
        opus_head = opus_count = 0;
        const unsigned route = plug_headset ? 1u : 0u;
        startup_silence = speaker_enabled &&
            (opus_silence_mask.load(std::memory_order_acquire) & (1u << route))
            ? opus_silence_buf[route] : nullptr;
        ++g_speaker_stats.resets;
        critical_section_exit(&opus_cs);
        discard_speaker_queue();
    }
#endif
    if (reset_stream) playback_observation.mark_local_discard_complete();
    static bool reported_decoder_ready = false;
    if (connected && mic_active) {
        const bool ready = mic_decoder_ready.load(std::memory_order_acquire);
        if (link_changed || ready != reported_decoder_ready) update_mic_status();
        reported_decoder_ready = ready;
    }
    if (!connected) {
        if (link_changed) {
            headset_state_known = false;
            reset_mic_stream();
        }
        // A core1 decode may complete after disconnect. Flush it if it arrives.
        while (!queue_is_empty(&mic_decode_fifo) && queue_try_remove(&mic_decode_fifo, nullptr)) {}
        if (!discard_usb && usb_available) tud_audio_clear_ep_out_ff();
        g_oled_ah_input_peak = 0;
        g_oled_ah_output_peak = 0;
        return;
    }
    // Mic playback: drain decoded mic PCM into the USB IN endpoint
    static mic_decode_element mic_pb{};
    static int16_t mic_stereo[MIC_FRAMES * 2];
    static uint16_t mic_pending = 0, mic_offset = 0;
    static bool mic_silenced = false;
    static uint32_t mic_started_ms = 0, mic_generation = 0;
    const uint32_t mic_now = now_ms;
    const bool synthetic_chime = discard_usb || !usb_available;
    static uint32_t last_drain_ms = 0;
    if (synthetic_chime && !chiming && !mic_active && !mic_pending &&
        mic_generation == mic_stream_generation && mic_now - last_drain_ms < 20) return;
    const bool mic_stream_active = audio_mic_active();
    if ((!mic_stream_active && mic_pending) || mic_generation != mic_stream_generation ||
        (mic_pending && mic_now - mic_started_ms >= 20)) {
        mic_pending = mic_offset = 0;
        mic_generation = mic_stream_generation;
    }
    if (!mic_stream_active) {
        if (mic_now - last_drain_ms >= 20) {
            last_drain_ms = mic_now;
            while (queue_try_remove(&mic_decode_fifo, nullptr)) {}
        }
    } else if (!mic_pending && queue_try_remove(&mic_decode_fifo, &mic_pb) &&
               mic_pb.generation == mic_stream_generation) {
        // The controller mic is mono, but the USB descriptor presents a 2-channel
        // mic (matching the real DS5) so Windows doesn't conflict with its cached
        // DS5 audio format. Duplicate each mono sample into L and R.
        const int mono_samples = mic_pb.len / 2;
        mic_silenced = mute[1];
        if (mic_silenced) {
            memset(mic_stereo, 0, mono_samples * 2 * sizeof(int16_t));
        } else {
            const float mic_db = std::clamp(volume[1], 0.0f, 48.0f);
            static float cached_mic_db = -1.0f, mic_gain = 1.0f;
            if (mic_db != cached_mic_db) {
                mic_gain = std::pow(10.0f, mic_db / 20.0f);
                cached_mic_db = mic_db;
            }
            for (int i = 0; i < mono_samples; i++) {
                const auto sample = static_cast<int16_t>(std::clamp(
                    mic_pb.data[i] * mic_gain, -32768.0f, 32767.0f));
                mic_stereo[2 * i] = sample;
                mic_stereo[2 * i + 1] = sample;
            }
        }
        mic_pending = static_cast<uint16_t>(mono_samples * 2 * sizeof(int16_t));
        mic_offset = 0;
        mic_started_ms = mic_now;
    }
    if (mic_pending) {
        // Silence the pending tail once, even when USB accepts no bytes.
        if (mute[1] && !mic_silenced) {
            memset(reinterpret_cast<uint8_t *>(mic_stereo) + mic_offset, 0, mic_pending);
            mic_silenced = true;
        }
        const uint16_t written = tud_audio_write(reinterpret_cast<uint8_t *>(mic_stereo) + mic_offset, mic_pending);
        mic_offset += written;
        mic_pending -= written;
    }

    // 1. 读取 USB 音频数据
    if (synthetic_chime && (!chiming || !profile_chime.synthetic_due(time_us_32()))) return;
    if (!synthetic_chime) profile_chime.host_input(time_us_32());

    // USB fills the prefix after the carry bytes. Only a synthetic chime
    // consumes a full block without a read and needs a silent base.
    int16_t raw[192];
    if (synthetic_chime) memset(raw, 0, sizeof(raw));
    else memcpy(raw, usb_remainder, usb_remainder_bytes);
    const uint32_t bytes_read = synthetic_chime ? sizeof(raw) : usb_remainder_bytes + tud_audio_read(
        reinterpret_cast<uint8_t *>(raw) + usb_remainder_bytes,
        sizeof(raw) - usb_remainder_bytes);
    // Both published UAC1 playback descriptors advertise four int16 channels.
    // Short reads do not change the negotiated format. Keep partial frames.
    constexpr int actual_ch = CFG_TUD_AUDIO_FUNC_1_N_CHANNELS_RX;
    static_assert(actual_ch == 4, "Update playback descriptors with the channel format");
    constexpr uint kFrameBytes = actual_ch * sizeof(int16_t);
    if (!synthetic_chime) {
        usb_remainder_bytes = bytes_read % kFrameBytes;
        memcpy(usb_remainder, reinterpret_cast<const uint8_t *>(raw) +
               bytes_read - usb_remainder_bytes, usb_remainder_bytes);
    }
    // Diagnostic: expose the live detection so the portal can show what's
    // actually happening (esp. under DS4Windows).
    extern volatile uint16_t g_diag_bytes_read;
    extern volatile uint8_t  g_diag_actual_ch;
    g_diag_bytes_read = (uint16_t)bytes_read;
    g_diag_actual_ch  = (uint8_t)actual_ch;
    int frames = bytes_read / (actual_ch * (int)sizeof(int16_t));
    if (frames == 0) {
        return;
    }
    if (!synthetic_chime) {
        last_audio_input_ms = to_ms_since_boot(get_absolute_time());
        audio_input_seen = true;
        ++g_diag_usb_audio_blocks;
    }
    if (rear_policy == RearRouteLease::Rear::Suppress) {
        for (int i = 0; i < frames; ++i)
            raw[i * actual_ch + 2] = raw[i * actual_ch + 3] = 0;
    }
    // Never join a pre-disable partial block to newly enabled speaker audio.
    if (!speaker_enabled || speaker_filters_reset) audio_buf_pos = 0;
    // 2. 从4ch中提取ch3/ch4，转换为float输入重采样器
    WDL_ResampleSample *in_buf;
    int nframes = resampler.ResamplePrepare(frames, OUTPUT_CHANNELS, &in_buf);

    // Core0 owns configuration writes; copy only audio fields once per block.
    const auto &live_config = get_config();
    const struct AudioBlockSettings {
        decltype(Config_body::ah_dsp_source) ah_dsp_source;
        decltype(Config_body::ah_high_gain) ah_high_gain;
        decltype(Config_body::ah_highpass) ah_highpass;
        decltype(Config_body::ah_low_gain) ah_low_gain;
        decltype(Config_body::ah_xover_hz) ah_xover_hz;
        decltype(Config_body::audio_buffer_length) audio_buffer_length;
        decltype(Config_body::auto_haptics_enable) auto_haptics_enable;
        decltype(Config_body::auto_haptics_gain) auto_haptics_gain;
        decltype(Config_body::auto_haptics_gate) auto_haptics_gate;
        decltype(Config_body::auto_haptics_lowpass_hz) auto_haptics_lowpass_hz;
        decltype(Config_body::auto_haptics_slope) auto_haptics_slope;
        decltype(Config_body::auto_haptics_smooth) auto_haptics_smooth;
        decltype(Config_body::auto_mute_mix) auto_mute_mix;
        decltype(Config_body::auto_mute_replace) auto_mute_replace;
        decltype(Config_body::disable_mic) disable_mic;
        decltype(Config_body::haptics_aa) haptics_aa;
        decltype(Config_body::haptics_gain) haptics_gain;
        decltype(Config_body::mix_native_filter) mix_native_filter;
        decltype(Config_body::mix_native_level) mix_native_level;
        decltype(Config_body::rumble_haptic_strength) rumble_haptic_strength;
    } cfg{
        live_config.ah_dsp_source,
        live_config.ah_high_gain,
        live_config.ah_highpass,
        live_config.ah_low_gain,
        live_config.ah_xover_hz,
        live_config.audio_buffer_length,
        live_config.auto_haptics_enable,
        live_config.auto_haptics_gain,
        live_config.auto_haptics_gate,
        live_config.auto_haptics_lowpass_hz,
        live_config.auto_haptics_slope,
        live_config.auto_haptics_smooth,
        live_config.auto_mute_mix,
        live_config.auto_mute_replace,
        live_config.disable_mic,
        live_config.haptics_aa,
        live_config.haptics_gain,
        live_config.mix_native_filter,
        live_config.mix_native_level,
        live_config.rumble_haptic_strength,
    };
    const float haptics_gain = cfg.haptics_gain;
    const uint8_t auto_mode = cfg.auto_haptics_enable;
    const uint8_t aa_mode = cfg.haptics_aa; // native-haptics smoothing (1=off,2=light,3=strong)
    // Speaker-data mute: silence the speaker AUDIO CONTENT (not the volume) when
    // Windows mutes, or via auto-mute. Zeroing the speaker buffer leaves
    // VolumeSpeaker untouched, so the controller still scales HAPTICS normally
    // (it scales haptic output by speaker volume — lowering volume kills haptics).
    extern uint8_t mute[2];
    const bool mute_for_mode =
        (auto_mode == 2 && cfg.auto_mute_replace) ||
        (auto_mode == 1 && cfg.auto_mute_mix);
    const float spk_gain = (mute[0] || mute_for_mode) ? 0.0f : 1.0f;
#if !DISABLE_SPEAKER_PROC
    static bool speaker_block_muted = true;
    if (audio_buf_pos == 0) speaker_block_muted = true;
    const bool speaker_pcm_muted = spk_gain == 0.0f && !chiming;
    static audio_efficiency::MutedPrefix prefix;
    const bool skipped_pcm = speaker_enabled && speaker_pcm_muted &&
        prefix.skip_partial(speaker_blocks[producer_block].data, audio_buf_pos, nframes * 2);
    if (speaker_enabled && !speaker_pcm_muted)
        prefix.resume(speaker_blocks[producer_block].data, audio_buf_pos);
#endif
    // Intensity maps 0-100 to a perceptual gain. The carrier makeup is folded in
    // here (modest, ~2.5x) instead of a fixed 12x that saturated the soft-clip and
    // crushed the whole usable range into the bottom few percent. Now the slider
    // spans weak->strong roughly linearly.
    // Intensity curve: the 90 Hz carrier sits in the actuator's most responsive
    // band, so the response to linear gain is very non-linear — low values already
    // actuate. Use a curve (power 1.5) so the slider has fine control low down AND
    // strong headroom up top. intensity 0..200 -> 0..1, curved, scaled to a usable
    // peak. ~100 = firm, 200 = very strong, low values = subtle.
    static int cached_intensity = -1;
    static float intensity_curved = 0.0f;
    const int intensity = cfg.auto_haptics_gain;
    if (auto_mode > 0 && cached_intensity != intensity) {
        cached_intensity = intensity;
        const float intensity_n = intensity / 200.0f;
        intensity_curved = intensity_n * sqrtf(intensity_n);
    }
    const float auto_gain = (auto_mode > 0)
        ? intensity_curved * 9.0f * haptics_gain : 0.0f;
    // Clamp cutoff defensively so a 0/garbage config value can't zero the filter
    // coefficient (which would silence auto-haptics entirely).
    uint16_t lp_fc = cfg.auto_haptics_lowpass_hz;
    if (lp_fc < 20 || lp_fc > 400) lp_fc = 120;
    static float lp_a = 0.0f; static uint16_t lp_fc_cached = 0;
    if (auto_mode > 0 && lp_fc != lp_fc_cached) {
        lp_fc_cached = lp_fc;
        lp_a = 1.0f - expf(-2.0f * (float)M_PI * (float)lp_fc / 48000.0f);
    }
    static float lp_l = 0.0f, lp_r = 0.0f;
    static float lp2_l = 0.0f, lp2_r = 0.0f; // cascade stages for steeper slopes
    static float lp3_l = 0.0f, lp3_r = 0.0f;
    static float lp4_l = 0.0f, lp4_r = 0.0f;
    // Frequency split (v1.5.0): xover 0 = OFF -> the block below is bypassed and
    // the single-band path is byte-identical to previous firmware. When ON, a
    // 12 dB/oct LP at the crossover carves the LOW band out of the input; the
    // HIGH band is the existing filtered signal minus the low band (i.e. the
    // crossover..LP-cutoff range). Each band gets its own envelope, weighted by
    // its gain, then summed into the SAME gate + carrier chain - so the felt
    // character is unchanged, only the per-band contribution is adjustable.
    uint16_t xover_fc = cfg.ah_xover_hz;
    const bool split_on = (auto_mode > 0) && xover_fc >= 30 && xover_fc <= 200;
    static float xo_a = 0.0f; static uint16_t xo_fc_cached = 0;
    if (split_on && xover_fc != xo_fc_cached) {
        xo_fc_cached = xover_fc;
        xo_a = 1.0f - expf(-2.0f * (float)M_PI * (float)xover_fc / 48000.0f);
    }
    static float xo1_l = 0.0f, xo2_l = 0.0f, xo1_r = 0.0f, xo2_r = 0.0f; // split LP stages
    static float envlo_l = 0.0f, envlo_r = 0.0f, envhi_l = 0.0f, envhi_r = 0.0f;
    const float split_lo_g = cfg.ah_low_gain  / 100.0f;
    const float split_hi_g = cfg.ah_high_gain / 100.0f;
    static float env_l = 0.0f, env_r = 0.0f;
    constexpr float ENV_ATK = 0.15f;
    // Smoothing: maps 0-100 to envelope release rate. Lower release coefficient =
    // longer decay = smoother/more continuous. smooth=0 -> snappy (0.03),
    // smooth=100 -> very smooth (0.002). Lets you dial the feel manually.
    const uint8_t smooth_cfg = cfg.auto_haptics_smooth > 100 ? 50 : cfg.auto_haptics_smooth;
    static int cached_ENV_REL = -1;
    static float ENV_REL = 0.0f;
    if (auto_mode > 0 && cached_ENV_REL != smooth_cfg) {
        cached_ENV_REL = smooth_cfg;
        ENV_REL = 0.030f - (smooth_cfg / 100.0f) * 0.028f;
    }
    // Filter slope: number of cascaded 1-pole stages. 1 = 6 dB/oct, 2 = 12 dB/oct,
    // 4 = 24 dB/oct. Steeper = sharper voice/bass separation. Config stores the
    // dB/oct value (6/12/24); map to pole count.
    const uint8_t slope_db = cfg.auto_haptics_slope;
    const int n_poles = (slope_db >= 24) ? 4 : (slope_db >= 12) ? 2 : 1;
    static int previous_poles = 1;
    const bool slope_changed = previous_poles != n_poles;
    // Seed re-enabled stages from the running filter instead of stale samples.
    if (previous_poles < 2 && n_poles >= 2) {
        lp2_l = lp_l; lp2_r = lp_r;
    }
    if (previous_poles < 4 && n_poles == 4) {
        lp3_l = lp4_l = lp2_l; lp3_r = lp4_r = lp2_r;
    }
    previous_poles = n_poles;
    static float gsm_l = 0.0f, gsm_r = 0.0f;
    static float carrier_ph = 0.0f;
    static float rc_lo_ph = 0.0f, rc_hi_ph = 0.0f;
    static NativeMixLowpass native_lowpass;
    static float aa1_l = 0.0f, aa1_r = 0.0f, aa2_l = 0.0f, aa2_r = 0.0f;
    static uint8_t previous_aa_mode = 1;
    const bool dsp_rear = cfg.ah_dsp_source == 1 && actual_ch == 4;
    static uint8_t previous_auto_mode = 0;
    static bool previous_dsp_rear = false;
    static bool previous_split_on = false;
    const bool reset_haptic_filters = speaker_filters_reset ||
        auto_mode != previous_auto_mode || dsp_rear != previous_dsp_rear;
    previous_auto_mode = auto_mode;
    previous_dsp_rear = dsp_rear;
    if (reset_haptic_filters) {
        lp_l = lp_r = lp2_l = lp2_r = lp3_l = lp3_r = lp4_l = lp4_r = 0;
        xo1_l = xo2_l = xo1_r = xo2_r = 0;
        envlo_l = envlo_r = envhi_l = envhi_r = env_l = env_r = 0;
        gsm_l = gsm_r = carrier_ph = rc_lo_ph = rc_hi_ph = 0;
        speaker_filters_reset = false;
    } else if (split_on != previous_split_on) {
        if (split_on) {
            xo1_l = xo2_l = lp_l;
            xo1_r = xo2_r = lp_r;
            envlo_l = env_l;
            envlo_r = env_r;
            envhi_l = envhi_r = 0;
        } else {
            env_l = envlo_l * split_lo_g + envhi_l * split_hi_g;
            env_r = envlo_r * split_lo_g + envhi_r * split_hi_g;
        }
    }
    previous_split_on = split_on;
    if (reset_haptic_filters || aa_mode != previous_aa_mode) {
        aa1_l = aa1_r = aa2_l = aa2_r = 0;
        previous_aa_mode = aa_mode;
    }
    const bool front_texture = HapticImpactTexture::uses_front(auto_mode, cfg.ah_dsp_source);
    const uint8_t texture_mode = front_texture ? auto_mode : 0;
    static HapticImpactTexture texture_l, texture_r;
    static HapticBassCarrier bass_carrier;
    static uint8_t previous_texture_mode = 0;
    const bool reset_texture = reset_haptic_filters || texture_mode != previous_texture_mode;
    if (reset_texture) {
        texture_l = {};
        texture_r = {};
        bass_carrier = {};
        previous_texture_mode = texture_mode;
    }
    const bool pc_rear_control = auto_mode == 2 && dsp_rear && rear_policy == RearRouteLease::Rear::Control;
    // TPT state-variable high-pass, Butterworth damping, at 48 kHz.
    constexpr float hp_g[] = {0.0f, 0.000981748f, 0.001636248f};
    constexpr float hp_damping = 1.414213562f;
    const uint8_t hp_mode = auto_mode != 0 && cfg.ah_highpass <= 2 &&
        !pc_rear_control ? cfg.ah_highpass : 0;
    static uint8_t last_hp_mode = 0;
    static bool last_hp_rear = false;
    static float hp_band_l = 0.0f, hp_band_r = 0.0f;
    static float hp_low_l = 0.0f, hp_low_r = 0.0f;
    const float hp_step = hp_g[hp_mode];
    constexpr auto normalization = [](float step) {
        return 1.0f / (1.0f + step * (hp_damping + step));
    };
    constexpr float hp_norms[] = {
        normalization(hp_g[0]), normalization(hp_g[1]), normalization(hp_g[2])
    };
    const float hp_norm = hp_norms[hp_mode];
    bool seed_hp = reset_haptic_filters || hp_mode != last_hp_mode || dsp_rear != last_hp_rear;
    // A 6 dB/oct slope has no second pole to supply the difference band.
    const bool use_roughness = front_texture && n_poles >= 2;
    static HapticRoughness roughness;
    if (reset_texture || slope_changed || hp_mode != last_hp_mode) {
        roughness = {};
    }
    last_hp_mode = hp_mode;
    last_hp_rear = dsp_rear;
    const float native_lvl = cfg.mix_native_level / 100.0f;
    const bool use_native = actual_ch == 4 && (auto_mode == 0 || (auto_mode == 1 && native_lvl > 0.0f));
    const bool filter_native = auto_mode == 1 && native_lvl > 0.0f && cfg.mix_native_filter;
    if (!filter_native || reset_haptic_filters) native_lowpass.reset();
    const float rumble_str = cfg.rumble_haptic_strength / 100.0f;
    uint8_t rumble_l = 0, rumble_r = 0;
    if (auto_mode == 1 && rumble_str > 0.0f)
        state_mix_rumble(to_ms_since_boot(get_absolute_time()), rumble_l, rumble_r);
    const uint8_t gate_cfg = cfg.auto_haptics_gate;
    // The leased PC stream encodes its full control range in 0..4915.
    // Express both gate parameters in the same units as the incoming envelope.
    constexpr float rear_control_scale = 4915.0f / 32768.0f;
    const float gate_scale = pc_rear_control ? rear_control_scale : 1.0f;
    const float GATE_THRESH = (gate_cfg > 100 ? 0 : gate_cfg) * 0.001f * gate_scale;
    const float gate_knee = pc_rear_control ? 0.02f * rear_control_scale : 0.04f;
    float ah_out_pk = 0.0f;   // peak derived-haptic magnitude this block (diag meter)
    // Fold the raw-input diagnostics into the existing per-sample DSP pass so
    // reading channel peaks does not require a second full scan of the packet.
    int p01 = 0, rear_left = 0, rear_right = 0;
    for (int i = 0; i < nframes; i++) {
        int a0 = raw[i * actual_ch];     if (a0 < 0) a0 = -a0;
        int a1 = raw[i * actual_ch + 1]; if (a1 < 0) a1 = -a1;
        if (a0 > p01) p01 = a0;
        if (a1 > p01) p01 = a1;
        if (actual_ch == 4) {
            int a2 = raw[i * actual_ch + 2]; if (a2 < 0) a2 = -a2;
            int a3 = raw[i * actual_ch + 3]; if (a3 < 0) a3 = -a3;
            if (a2 > rear_left) rear_left = a2;
            if (a3 > rear_right) rear_right = a3;
        }
 #if !DISABLE_SPEAKER_PROC
        if (speaker_enabled && !skipped_pcm) {
            if (speaker_pcm_muted) {
                prefix.skip(speaker_blocks[producer_block].data, audio_buf_pos, 2);
                audio_buf_pos += 2;
            } else {
                speaker_block_muted &= !chiming && !zero_gate::active(a0) && !zero_gate::active(a1);
                float spk_l_out = raw[i * actual_ch] / 32768.0f * spk_gain;
                float spk_r_out = raw[i * actual_ch + 1] / 32768.0f * spk_gain;
                if (chiming) {
                    const float cue = profile_chime.next();
                    spk_l_out = std::clamp(spk_l_out + cue, -1.0f, 1.0f);
                    spk_r_out = std::clamp(spk_r_out + cue, -1.0f, 1.0f);
                }
                auto *audio_buf = speaker_blocks[producer_block].data;
                audio_buf[audio_buf_pos++] = spk_l_out;
                audio_buf[audio_buf_pos++] = spk_r_out;
            }
            if (audio_buf_pos == 512 * 2) {
                publish_speaker_block(speaker_generation, plug_headset ? 2 : 1,
                                      speaker_block_muted);
                notify_audio_worker();
                audio_buf_pos = 0;
                speaker_block_muted = true;
            }
        }
#endif
        // Native haptic channels (ch2/3) only exist in 4ch mode. In 2ch mode
        // (Windows/DS4Windows) there are no dedicated haptic channels.
        const float native_input_gain = auto_mode == 0 ? 1.0f : haptics_gain;
        float preserved_native_l = 0.0f, preserved_native_r = 0.0f;
        float h_l = use_native ? raw[i * 4 + 2] / 32768.0f * native_input_gain : 0.0f;
        float h_r = use_native ? raw[i * 4 + 3] / 32768.0f * native_input_gain : 0.0f;

        // Auto-haptics runs when the user enables it (mix/replace). Unlike
        // loteran, 2ch input does NOT force it on — so with auto-haptics OFF you
        // still get pure native rumble->DualSense conversion (awalol behavior),
        // even under DS4Windows. Mode is authoritative.
        if (auto_mode > 0) {
            const float spk_l = raw[i * actual_ch    ] / 32768.0f;
            const float spk_r = raw[i * actual_ch + 1] / 32768.0f;
            // DSP source select: ch0/1 (default) or ch2/3. The speaker and the
            // effect leak always read ch0/1, so pointing the DSP at ch2/3 lets
            // the script feed (ds5audio --map rear) drive auto-haptics while
            // ch0/1 carries only the game's own native speaker audio - the one
            // way to have derived haptics without the script's audio reaching
            // the speaker or leaking through the effect leak.
            float src_l = dsp_rear ? raw[i * actual_ch + 2] / 32768.0f : spk_l;
            float src_r = dsp_rear ? raw[i * actual_ch + 3] / 32768.0f : spk_r;
            if (hp_mode) {
                if (seed_hp) {
                    hp_band_l = hp_band_r = 0.0f;
                    hp_low_l = src_l;
                    hp_low_r = src_r;
                    seed_hp = false;
                }
                const auto highpass = [&](float input, float &band, float &low) {
                    const float high = (input - low - (hp_damping + hp_step) * band) * hp_norm;
                    const float next_band = band + hp_step * high;
                    band = next_band + hp_step * high;
                    low += 2.0f * hp_step * next_band;
                    return high;
                };
                src_l = highpass(src_l, hp_band_l, hp_low_l);
                src_r = highpass(src_r, hp_band_r, hp_low_r);
            }
            lp_l += lp_a * (src_l - lp_l);
            lp_r += lp_a * (src_r - lp_r);
            // Cascade additional poles for steeper slopes. Each stage adds
            // 6 dB/oct. A single pole leaks male voice fundamentals (85-180 Hz)
            // when the cutoff is near there; more poles reject voice harder.
            float fl = lp_l, fr = lp_r;
            if (n_poles >= 2) {
                lp2_l += lp_a * (lp_l - lp2_l);
                lp2_r += lp_a * (lp_r - lp2_r);
                fl = lp2_l; fr = lp2_r;
                if (n_poles >= 4) {
                    lp3_l += lp_a * (lp2_l - lp3_l);
                    lp3_r += lp_a * (lp2_r - lp3_r);
                    lp4_l += lp_a * (lp3_l - lp4_l);
                    lp4_r += lp_a * (lp3_r - lp4_r);
                    fl = lp4_l; fr = lp4_r;
                }
            }
            float use_env_l, use_env_r;
            if (split_on) {
                // Keep the 24 dB/oct rejection on both sides of the crossover.
                // Shallower slopes retain their legacy voicing.
                const float split_l = n_poles == 4 ? fl : src_l;
                const float split_r = n_poles == 4 ? fr : src_r;
                xo1_l += xo_a * (split_l - xo1_l); xo2_l += xo_a * (xo1_l - xo2_l);
                xo1_r += xo_a * (split_r - xo1_r); xo2_r += xo_a * (xo1_r - xo2_r);
                const float lo_l = xo2_l,      lo_r = xo2_r;
                // High band: everything the main LP kept, minus the low band
                // (phase ripple from the subtraction is irrelevant - only the
                // band's ENVELOPE is used, never its waveform).
                const float hi_l = fl - lo_l,  hi_r = fr - lo_r;
                const float alo_l = lo_l < 0 ? -lo_l : lo_l, alo_r = lo_r < 0 ? -lo_r : lo_r;
                const float ahi_l = hi_l < 0 ? -hi_l : hi_l, ahi_r = hi_r < 0 ? -hi_r : hi_r;
                envlo_l = (alo_l > envlo_l) ? envlo_l + ENV_ATK*(alo_l-envlo_l) : envlo_l + ENV_REL*(alo_l-envlo_l);
                envlo_r = (alo_r > envlo_r) ? envlo_r + ENV_ATK*(alo_r-envlo_r) : envlo_r + ENV_REL*(alo_r-envlo_r);
                envhi_l = (ahi_l > envhi_l) ? envhi_l + ENV_ATK*(ahi_l-envhi_l) : envhi_l + ENV_REL*(ahi_l-envhi_l);
                envhi_r = (ahi_r > envhi_r) ? envhi_r + ENV_ATK*(ahi_r-envhi_r) : envhi_r + ENV_REL*(ahi_r-envhi_r);
                use_env_l = envlo_l * split_lo_g + envhi_l * split_hi_g;
                use_env_r = envlo_r * split_lo_g + envhi_r * split_hi_g;
            } else {
                const float abs_l = fl < 0.0f ? -fl : fl;
                const float abs_r = fr < 0.0f ? -fr : fr;
                env_l = (abs_l > env_l) ? env_l + ENV_ATK*(abs_l-env_l) : env_l + ENV_REL*(abs_l-env_l);
                env_r = (abs_r > env_r) ? env_r + ENV_ATK*(abs_r-env_r) : env_r + ENV_REL*(abs_r-env_r);
                use_env_l = env_l;
                use_env_r = env_r;
            }
            // Noise gate with SMOOTHED gain: a hard gate flickers on/off when the
            // bass envelope hovers near the threshold, chopping the output (jagged
            // feel). Compute a target gate gain, then slew toward it so the gate
            // opens/closes smoothly instead of switching.
             // smoothed gate gain memory
            // Gate gain alone reaches 90% of a step in ~0.22 ms open / ~2.37 ms close at 48 kHz.
            constexpr float GATE_OPEN = 0.20f, GATE_CLOSE = 0.02f;
            float genv_l = use_env_l, genv_r = use_env_r;
            if (GATE_THRESH > 0.0f) {
                float tgt_l = (use_env_l - GATE_THRESH) / gate_knee;
                float tgt_r = (use_env_r - GATE_THRESH) / gate_knee;
                tgt_l = tgt_l < 0.0f ? 0.0f : (tgt_l > 1.0f ? 1.0f : tgt_l);
                tgt_r = tgt_r < 0.0f ? 0.0f : (tgt_r > 1.0f ? 1.0f : tgt_r);
                gsm_l += ((tgt_l > gsm_l) ? GATE_OPEN : GATE_CLOSE) * (tgt_l - gsm_l);
                gsm_r += ((tgt_r > gsm_r) ? GATE_OPEN : GATE_CLOSE) * (tgt_r - gsm_r);
                genv_l = use_env_l * gsm_l;
                genv_r = use_env_r * gsm_r;
            }
            // Bass envelope amplitude-modulates a 90 Hz carrier so the voice-coil
            // actuator can render it (a near-DC low-passed signal produces no
            // motion; the carrier puts energy in the actuator's responsive band).

            carrier_ph += 2.0f * (float)M_PI * 90.0f / 48000.0f;
            if (carrier_ph > 2.0f*(float)M_PI) carrier_ph -= 2.0f*(float)M_PI;
            // Separate carriers for CONVERTED RUMBLE. The two motor values a game
            // sends are not interchangeable: left is the heavy/low-frequency
            // motor, right the light/high-frequency one. Rendering both on the
            // same 90 Hz tone threw away that distinction and sat between the two
            // frequencies the actuators render most convincingly, which is a large
            // part of why converted rumble felt thin next to the controller's own
            // rumble emulation. 60 Hz reads as a heavy churn, 160 Hz as a sharp
            // buzz - together they feel like actual dual-motor rumble.

            float blend_l = 0.0f, blend_r = 0.0f;
            if (front_texture) {
                const bool upper_dominates = bass_carrier.upper_dominates();
                blend_l = texture_l.update(use_env_l, genv_l,
                    split_on ? envlo_l : 0.0f, split_on ? envhi_l : 0.0f, upper_dominates,
                    fl, bass_carrier.low_power(), bass_carrier.upper_power());
                blend_r = texture_r.update(use_env_r, genv_r,
                    split_on ? envlo_r : 0.0f, split_on ? envhi_r : 0.0f, upper_dominates,
                    fr, bass_carrier.low_power(), bass_carrier.upper_power());
                blend_l = texture_l.steer_onset(blend_l, texture_r);
                blend_r = texture_r.steer_onset(blend_r, texture_l);
            }
            const bool attack = blend_l > 0.0f || blend_r > 0.0f;
            const float base_phase = front_texture
                ? bass_carrier.phase(carrier_ph, fl, fr, std::max(genv_l, genv_r), attack)
                : carrier_ph;
            const float carrier = haptic_math::sine_phase(base_phase);
            float carrier_l = carrier, carrier_r = carrier;
            if (attack) {
                const float phase = carrier_ph * 2.0f;
                const float edge = haptic_math::sine_phase(
                    phase >= haptic_math::phase_end ? phase - haptic_math::phase_end : phase);
                carrier_l += blend_l * (edge - carrier);
                carrier_r += blend_r * (edge - carrier);
                // Retain the base carrier during a sharp accent while the
                // derived waveform has room below the existing soft limiter.
                const auto body = [](float excess, float drive) {
                    return excess * std::clamp((.90f - drive) * (1.0f / .15f), 0.0f, 1.0f);
                };
                if (blend_l > .14f) carrier_l += body(texture_l.body_weight(blend_l), genv_l * auto_gain) * carrier;
                if (blend_r > .14f) carrier_r += body(texture_r.body_weight(blend_r), genv_r * auto_gain) * carrier;
            }
            float al = genv_l * carrier_l * auto_gain;
            float ar = genv_r * carrier_r * auto_gain;
            if (attack) {
                al = texture_l.emphasize_onset(al, genv_l * auto_gain);
                ar = texture_r.emphasize_onset(ar, genv_r * auto_gain);
            }
            if (use_roughness) {
                roughness.apply(al, ar, lp_l - lp2_l, lp_r - lp2_r);
            }
            // Keep the generator's tanh shaping; Mix limits only combined peaks afterwards.
            al = haptic_math::soft_clip(al);
            ar = haptic_math::soft_clip(ar);
            // Derived-haptic meter: capture al/ar here, before Mix folds in native
            // passthrough and converted rumble, so the meter shows only what
            // auto-haptics itself produces (al/ar are not reassigned in Mix).
            { const float aa = al < 0 ? -al : al, ab = ar < 0 ? -ar : ar;
              const float mx = aa > ab ? aa : ab; if (mx > ah_out_pk) ah_out_pk = mx; }
            if (auto_mode == 2) {
                // Replace: derived only
                h_l = al; h_r = ar;
            } else {
                // Native fidelity: apply the profile level, without the derived-audio filter.

                if (filter_native) native_lowpass.process(h_l, h_r, 0.01558524f); // 120 Hz at 48 kHz
                // Advance only in Mix, including while its motors are silent.
                rc_lo_ph += 2.0f * (float)M_PI * 60.0f / 48000.0f;
                rc_hi_ph += 2.0f * (float)M_PI * 160.0f / 48000.0f;
                if (rc_lo_ph > 2.0f*(float)M_PI) rc_lo_ph -= 2.0f*(float)M_PI;
                if (rc_hi_ph > 2.0f*(float)M_PI) rc_hi_ph -= 2.0f*(float)M_PI;
                const float rc_lo = rumble_str > 0.0f && rumble_l != 0 ? haptic_math::sine_phase(rc_lo_ph) : 0.0f;
                const float rc_hi = rumble_str > 0.0f && rumble_r != 0 ? haptic_math::sine_phase(rc_hi_ph) : 0.0f;
                const float rl = (rumble_l / 255.0f) * rc_lo * rumble_str;
                const float rr = (rumble_r / 255.0f) * rc_hi * rumble_str;
                // Keep native amplitude; additional signals use remaining headroom.
                if (use_native) {
                    preserved_native_l = clamp(h_l * native_lvl, -1.0f, 1.0f);
                    preserved_native_r = clamp(h_r * native_lvl, -1.0f, 1.0f);
                }
                h_l = al + rl;
                h_r = ar + rr;
            }
        }
        // Anti-aliasing for the 48k->3k haptic decimation below (CONFIGURABLE —
        // portal "Native Haptics" section). The unfiltered 16x decimation folds
        // content above 1.5 kHz back as gritty noise; filtering removes the grit
        // but also softens transient snap, so the strength is a preference:
        //   1 = off    — raw pre-1.0.4 texture (gritty but sharp)
        //   2 = light  — single pole ~2.4 kHz: kills most fold-back, keeps snap
        //   3 = strong — two poles ~1.3 kHz: maximum smoothness (can feel muted)
        if (aa_mode >= 2) {

            if (aa_mode == 2) {
                constexpr float A = 0.27f;   // ~2.4 kHz @ 48 kHz
                aa1_l += A * (h_l - aa1_l);
                aa1_r += A * (h_r - aa1_r);
                h_l = aa1_l;
                h_r = aa1_r;
            } else {
                constexpr float A = 0.157f;  // ~1.3 kHz @ 48 kHz
                aa1_l += A * (h_l - aa1_l);
                aa1_r += A * (h_r - aa1_r);
                aa2_l += A * (aa1_l - aa2_l);
                aa2_r += A * (aa1_r - aa2_r);
                h_l = aa2_l;
                h_r = aa2_r;
            }
        }
        if (auto_mode == 1) {
            h_l = haptic_mix(preserved_native_l, h_l);
            h_r = haptic_mix(preserved_native_r, h_r);
        }
        in_buf[i * 2]     = static_cast<WDL_ResampleSample>(clamp(h_l, -1.0f, 1.0f));
        in_buf[i * 2 + 1] = static_cast<WDL_ResampleSample>(clamp(h_r, -1.0f, 1.0f));
    }
    // Keep the same block peak and activity semantics; only the sample scan is
    // shared with the DSP loop above. Feed mode makes nframes equal `frames`.
    {
        extern volatile uint16_t g_diag_ch01_peak, g_diag_ch23_peak;
        extern volatile uint16_t g_ah_frames;
        extern volatile uint8_t g_ah_in_peak;
        g_diag_ch01_peak = (uint16_t)p01;
        g_diag_ch23_peak = (uint16_t)std::max(rear_left, rear_right);
        if (!synthetic_chime) {
            g_diag_rear_left_peak = (uint16_t)rear_left;
            g_diag_rear_right_peak = (uint16_t)rear_right;
        }
        const uint32_t f = (uint32_t)g_ah_frames + (uint32_t)frames;
        g_ah_frames = f > 0xFFFF ? 0xFFFF : (uint16_t)f;
        const int dsp_peak = dsp_rear ? std::max(rear_left, rear_right) : p01;
        const auto input_v = static_cast<uint8_t>(std::min(dsp_peak >> 7, 255));
        if (input_v > g_ah_in_peak) g_ah_in_peak = input_v;
        if (input_v > g_oled_ah_input_peak) g_oled_ah_input_peak = input_v;
    }
    { extern volatile uint8_t g_ah_out_peak;
      const uint8_t v = ah_out_pk >= 1.0f ? 255 : (uint8_t)(ah_out_pk * 255.0f);
      if (v > g_ah_out_peak) g_ah_out_peak = v;
      if (v > g_oled_ah_output_peak) g_oled_ah_output_peak = v;
      }

    const bool front_active = zero_gate::active(p01);
    const bool speaker_activity = speaker_enabled && (chiming || (spk_gain != 0.0f && front_active));
    gate.observe(nframes, front_active || zero_gate::active(rear_left) || zero_gate::active(rear_right),
                 speaker_activity, mute_for_mode, chiming);
    // 3. 48kHz -> 3kHz 重采样
    static WDL_ResampleSample out_buf[SAMPLE_SIZE]; // 64 floats = 32帧 × 2ch
    const int out_frames = resampler.ResampleOut(out_buf, nframes, nframes / 4, OUTPUT_CHANNELS);


    // 4. 转换为int8并缓冲，满64字节即组包发送
    for (int i = 0; i < out_frames; i++) {
        const float gain = auto_mode == 0 ? haptics_gain : 1.0f;
        const float level_l = out_buf[i * 2] * 127.0f * gain;
        const float level_r = out_buf[i * 2 + 1] * 127.0f * gain;
        const int sample_l = haptic_math::quantize_native(level_l);
        const int sample_r = haptic_math::quantize_native(level_r);
        haptic_buf[haptic_buf_pos++] = static_cast<int8_t>(sample_l);
        haptic_buf[haptic_buf_pos++] = static_cast<int8_t>(sample_r);
        packet_peak_l = std::max(packet_peak_l, static_cast<uint8_t>(std::abs(sample_l)));
        packet_peak_r = std::max(packet_peak_r, static_cast<uint8_t>(std::abs(sample_r)));

        if (haptic_buf_pos != SAMPLE_SIZE) {
            continue;
        }
        if (auto_mode == 0 && !synthetic_chime && !native_pcm_started &&
            (packet_peak_l || packet_peak_r)) {
            native_pcm_started = true;
            if (state_native_pcm_resume()) {
                // Native audio packets omit the state subreport. Queue the
                // selector before the first non-silent packet of this session.
                uint8_t control[78]{};
                control[0] = 0x31;
                control[1] = reportSeqCounter << 4;
                reportSeqCounter = (reportSeqCounter + 1) & 0x0f;
                control[2] = 0x10;
                state_set(control + 3, 63);
                bt_write(control, sizeof(control));
            }
        }
        const auto output = gate.packet(packet_peak_l || packet_peak_r);
        if (output != zero_gate::Output::Full) {
#if !DISABLE_SPEAKER_PROC
            // Drain cached silence without reporting an underrun or replaying it on resume.
            if (speaker_enabled) take_speaker_frame(nullptr);
#endif
            if (auto_mode != 0) {
                // The full state and PCM payload cannot share a 142-byte report.
                uint8_t control[78]{};
                if (state_prepare_report(control + 3, false)) {
                    control[0] = 0x31;
                    control[1] = reportSeqCounter << 4;
                    reportSeqCounter = (reportSeqCounter + 1) & 0x0f;
                    control[2] = 0x10;
                    bt_write(control, sizeof(control));
                }
            }
            if (output == zero_gate::Output::Haptics) {
                uint8_t short_packet[zero_gate::short_size]{};
                zero_gate::pack(short_packet, haptic_buf, reportSeqCounter, packetCounter++,
                                cfg.audio_buffer_length, audio_mic_active());
                reportSeqCounter = (reportSeqCounter + 1) & 0x0f;
                bt_write(short_packet, sizeof(short_packet));
            } else {
                native_pcm_started = false;
            }
        } else {
            uint8_t pkt[REPORT_SIZE]{};
            pkt[0] = REPORT_ID;
            pkt[1] = reportSeqCounter << 4;
            reportSeqCounter = (reportSeqCounter + 1) & 0x0F;
            pkt[2] = 0x11 | 0 << 6 | 1 << 7;
            pkt[3] = 7;
            // bit0 enables controller mic streaming. Gate it on the host actually
            // opening the mic IN interface (set_mic_active from tud_audio_set_itf_cb)
            // AND on the user not disabling the mic (config.disable_mic), so the
            // DualSense only streams mic audio -- and core1 only decodes it -- while
            // an app is recording. Other bits (speaker/haptics) stay enabled.
            pkt[4] = audio_mic_active() ? 0b11111111 : 0b11111110;
            const auto buf_len = cfg.audio_buffer_length;
            pkt[5] = buf_len;
            pkt[6] = buf_len;
            pkt[7] = buf_len;
            pkt[8] = buf_len; // 这 4 个字节的作用未知，调整没有效果
            pkt[9] = buf_len; // audio buffer length 只有调整这个字节生效。
            pkt[10] = packetCounter++;
            // Native audio carries no cached controller state; host/synth use 0x31.
            const unsigned state_size = auto_mode == 0 ? 0 : 65;
            if (state_size) {
                pkt[11] = 0x90;
                pkt[12] = 63;
                state_set(pkt + 13, 63);
            }
            const unsigned haptic_tag = 11 + state_size;
            pkt[haptic_tag] = 0x92;
            pkt[haptic_tag + 1] = SAMPLE_SIZE;
            memcpy(pkt + haptic_tag + 2, haptic_buf, SAMPLE_SIZE);
#if !DISABLE_SPEAKER_PROC
            // Speaker Audio Data -- omitted entirely when the user disables the
            // speaker/headset (config.disable_speaker), so the controller's speaker
            // amp isn't driven (mirrors the Pico W no-speaker report).
            if (speaker_enabled) {
                const unsigned speaker_tag = haptic_tag + 2 + SAMPLE_SIZE;
                pkt[speaker_tag] = plug_headset ? 0x96 : 0x93;
                pkt[speaker_tag + 1] = speaker_payload_size;
                auto *payload = pkt + speaker_tag + 2;
                if (!take_speaker_frame(payload)) {
                    const unsigned route = plug_headset ? 1 : 0;
                    if (opus_silence_mask.load(std::memory_order_acquire) & (1u << route))
                        memcpy(payload, opus_silence_buf[route], speaker_payload_size);
                    else { pkt[speaker_tag] = 0; pkt[speaker_tag + 1] = 0; }
                }
            }
#endif

            bt_write(pkt, sizeof(pkt));
        }
        // Publish the two peaks together so HID cannot observe different packets.
        haptic_packet_peaks.store(0x10000u | (uint32_t(packet_peak_r) << 8) | packet_peak_l,
                                  std::memory_order_relaxed);
        packet_peak_l = packet_peak_r = 0;
        haptic_buf_pos = 0;
    }
}

void audio_init() {
    resampler.SetMode(true, 0, false);
    resampler.SetRates(48000, 3000);
    resampler.SetFeedMode(true);
    resampler.Prealloc(2, 24, 6);
    // Mic queues are read from audio_loop on core0 every iteration, so they
    // must exist regardless of the speaker-proc build flag.
    queue_init(&mic_fifo, sizeof(mic_element), 2);
    queue_init(&mic_decode_fifo, sizeof(mic_decode_element), 2);
#if !DISABLE_SPEAKER_PROC
    // Depth 2 (upstream change): with a 1-deep queue, any scheduling slip between
    // core0 (producer) and core1 (speaker_proc) dropped a whole 10.67 ms block via
    // the full->remove-oldest branch — an audible/tactile discontinuity. One frame
    // of slack absorbs the cross-core variance.
    queue_init(&audio_fifo, sizeof(uint8_t), 2);
    queue_init(&free_speaker_blocks, sizeof(uint8_t), 3);
    for (uint8_t index = 0; index < 3; ++index) {
        const bool added = queue_try_add(&free_speaker_blocks, &index);
        hard_assert(added);
    }
    critical_section_init(&opus_cs);
    multicore_launch_core1_with_stack(core1_entry, audio_core1_stack, sizeof(audio_core1_stack));
#endif
}

static OpusEncoder *encoder;
static OpusDecoder *decoder; // mic decoder


// Speaker path: USB OUT PCM (core0 audio_fifo) -> resample -> opus encode ->
// the bounded result queue for the haptics/speaker BT report. Non-blocking so core1 can also
// service the mic path. Kept in RAM to remove XIP miss latency from the loop.
static void __not_in_flash_func(encode_speaker_block)(const audio_raw_element &audio_element) {
    // Drain disabled speaker work without resampling/encoding; mic still runs.
    critical_section_enter_blocking(&opus_cs);
    const bool current = audio_element.generation == speaker_generation;
    critical_section_exit(&opus_cs);
    if (!current) return;
    static uint32_t worker_generation = 0;
    static audio_efficiency::Silence silence;
    if (worker_generation != audio_element.generation) {
        if (opus_encoder_ctl(encoder, OPUS_RESET_STATE) != OPUS_OK ||
            opus_encoder_ctl(encoder, OPUS_SET_FORCE_CHANNELS(audio_element.channels)) != OPUS_OK) {
            ++g_speaker_stats.encode_failed;
            return;
        }
        worker_generation = audio_element.generation;
        silence = {};
    }
    // Let the codec settle before reusing silence and retain its state for unmute.
    const unsigned route = audio_element.channels - 1;
    if (silence.cached(audio_element.muted, audio_element.muted &&
                       (opus_silence_mask.load(std::memory_order_acquire) & (1u << route)))) {
        publish_speaker_frame(opus_silence_buf[route], audio_element.generation, audio_element.sequence);
        return;
    }
    static float out_buf[480 * 2];
    if (audio_element.muted) std::fill_n(out_buf, 480 * 2, 0.0f);
    else speaker_resample(audio_element.data, out_buf);

    static uint8_t out[200];
    const opus_int32 encoded_bytes = opus_encode_float(
        encoder, out_buf, 480, out, static_cast<opus_int32>(sizeof(out)));
    // The Bluetooth speaker report always carries a 200-byte Opus payload.
    // With this encoder's fixed 160 kb/s, 10 ms CBR configuration a successful
    // frame is exactly 200 bytes. Keep the last valid packet on any failure or
    // unexpected short frame instead of publishing a partial/stale-tail packet.
    if (encoded_bytes != static_cast<opus_int32>(sizeof(out))) {
        ++g_speaker_stats.encode_failed;
#if ENABLE_VERBOSE
        printf("[Audio] OpusEncoder encode returned %ld bytes (expected %u)\n",
               static_cast<long>(encoded_bytes), static_cast<unsigned>(sizeof(out)));
#endif
        return;
    }
    publish_speaker_frame(out, audio_element.generation, audio_element.sequence);
}

static void __not_in_flash_func(speaker_proc)() {
    uint8_t index;
    if (!queue_try_remove(&audio_fifo, &index)) return;
    encode_speaker_block(speaker_blocks[index]);
    release_speaker_block(index);
}

// Mic path: opus packets from the controller (core0 mic_fifo) -> opus decode ->
// PCM into mic_decode_fifo for audio_loop to push to the USB IN endpoint.
static void __not_in_flash_func(mic_proc)() {
    if (decoder == nullptr) {
        queue_try_remove(&mic_fifo, nullptr);
        return;
    }
    static mic_element mic_packet{};
    if (!queue_try_remove(&mic_fifo, &mic_packet)) {
        return;
    }
    static uint32_t decoder_generation = 0;
    if (decoder_generation != mic_packet.generation) {
        if (opus_decoder_ctl(decoder, OPUS_RESET_STATE) != OPUS_OK) return;
        decoder_generation = mic_packet.generation;
    }
    static mic_decode_element decode_element{};
    auto decoded_samples = opus_decode(decoder, mic_packet.data, MIC_OPUS_SIZE, decode_element.data, MIC_FRAMES, false);
    if (decoded_samples <= 0) {
        // Gated behind ENABLE_VERBOSE: printf pulls the newlib formatting chain
        // (flash) onto core1's path. Release builds compile it out so core1's
        // audio loop stays fully RAM-resident (no XIP fetches on this core).
#if ENABLE_VERBOSE
        printf("[Audio] OpusDecoder decode failed: %d\n", decoded_samples);
#endif
        return;
    }
    decode_element.generation = mic_packet.generation;
    decode_element.len = decoded_samples * MIC_CHANNELS * sizeof(int16_t);
    if (queue_is_full(&mic_decode_fifo)) {
        queue_try_remove(&mic_decode_fifo, NULL);
    }
    queue_try_add(&mic_decode_fifo, &decode_element);
}

void __not_in_flash_func(core1_entry)() {
    // Register core1 as a flash-safe victim so core0's flash_safe_execute() really
    // parks this core while flash is accessed, instead of letting it fault on XIP.
    // Used by config_save() (flash erase/program) and the BOOTSEL poll (which briefly
    // floats QSPI CSn) - the latter makes polling BOOTSEL safe while audio streams on
    // core1. Requires PICO_FLASH_ASSUME_CORE1_SAFE=0.
    flash_safe_execute_core_init();
    int error = 0;
    encoder = opus_encoder_create(48000, 2,OPUS_APPLICATION_RESTRICTED_LOWDELAY, &error);
    if (error != 0) {
        printf("[Audio] OpusEncoder create failed\n");
        audio_worker_failed.store(true, std::memory_order_release);
        return;
    }
    if (opus_encoder_ctl(encoder, OPUS_SET_EXPERT_FRAME_DURATION(OPUS_FRAMESIZE_10_MS)) != OPUS_OK ||
        opus_encoder_ctl(encoder, OPUS_SET_BITRATE(200 * 8 * 100)) != OPUS_OK ||
        opus_encoder_ctl(encoder, OPUS_SET_VBR(false)) != OPUS_OK ||
        opus_encoder_ctl(encoder, OPUS_SET_COMPLEXITY(0)) != OPUS_OK) {
        printf("[Audio] OpusEncoder configuration failed\n");
        opus_encoder_destroy(encoder);
        encoder = nullptr;
        audio_worker_failed.store(true, std::memory_order_release);
        return;
    }
    // Generate route-matched CBR silence for encoder starvation/error gaps.
    // Startup-only read from flash; this adds no permanent PCM scratch buffer.
    static const float silent_pcm[480 * 2]{};
    uint8_t silence_mask = 0;
    for (int channels = 1; channels <= 2; ++channels) {
        auto &packet = opus_silence_buf[channels - 1];
        if (opus_encoder_ctl(encoder, OPUS_RESET_STATE) == OPUS_OK &&
            opus_encoder_ctl(encoder, OPUS_SET_FORCE_CHANNELS(channels)) == OPUS_OK &&
            opus_encode_float(encoder, silent_pcm, 480, packet, sizeof(packet)) == sizeof(packet))
            silence_mask |= 1u << (channels - 1);
    }
    const int reset_status = opus_encoder_ctl(encoder, OPUS_RESET_STATE);
    if (reset_status == OPUS_OK) opus_silence_mask.store(silence_mask, std::memory_order_release);
    if (reset_status != OPUS_OK) {
        opus_encoder_destroy(encoder);
        encoder = nullptr;
        audio_worker_failed.store(true, std::memory_order_release);
        return;
    }

    decoder = opus_decoder_create(48000, MIC_CHANNELS, &error);
    if (error == OPUS_OK && decoder != nullptr) {
        mic_decoder_ready.store(true, std::memory_order_release);
    } else {
        printf("[Audio] OpusDecoder create failed\n");
    }

    bool draining = false;
    while (true) {
        uint8_t requested = 1;
        if (audio_stop_state.load(std::memory_order_acquire) == 1 &&
            audio_stop_state.compare_exchange_strong(requested, 2)) {
            while (audio_stop_state.load(std::memory_order_acquire) == 2) __wfe();
            if (audio_stop_state.load(std::memory_order_acquire) == 3)
                while (true) __wfe();
        }
        if (!audio_link_active.load(std::memory_order_acquire)) {
            __wfe();
            continue;
        }
        if (!draining && !worker_pending.load(std::memory_order_acquire)) {
            __wfe();
            continue;
        }
        // Clear before draining so a concurrent publication remains visible.
        worker_pending.exchange(false, std::memory_order_acquire);
        speaker_proc();
        mic_proc();
        draining = !queue_is_empty(&audio_fifo) || !queue_is_empty(&mic_fifo);
    }
}

// data points at the opus mic payload, len is the bytes available there.
// In RAM (consistent with the BT-receive path) and validates len so a short
// or malformed report can't over-read past the packet buffer.
void __not_in_flash_func(mic_add_queue)(uint8_t *data, uint16_t len) {
    if (!audio_mic_active() || !bt_is_ready() || len < MIC_OPUS_SIZE) return;
    static mic_element mic_packet{};
    mic_packet.generation = mic_stream_generation;
    memcpy(mic_packet.data, data, MIC_OPUS_SIZE);
    if (queue_is_full(&mic_fifo)) {
        queue_try_remove(&mic_fifo, NULL);
    }
    if (queue_try_add(&mic_fifo, &mic_packet)) notify_audio_worker();
}
