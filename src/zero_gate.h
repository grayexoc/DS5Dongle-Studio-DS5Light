#pragma once
#include <cstdint>
#include <cstring>

namespace zero_gate {
constexpr unsigned short_size = 142;
constexpr int silence_limit = 1;
constexpr bool active(int absolute_peak) { return absolute_peak > silence_limit; }

inline bool audio(const uint8_t *p, unsigned length) {
    if (p[0] == 0x36) return true;
    return length == short_size && p[0] == 0x32 && p[2] == 0x91 &&
           p[3] == 4 && p[8] == 0x92 && p[9] == 64;
}

enum class Output { Full, Haptics, Idle };

struct Gate {
    unsigned quiet = 0, speaker_quiet = 0, cue_tail = 0;
    static constexpr unsigned stop_frames = 14400;
    static constexpr unsigned compact_frames = 96000;

    void observe(unsigned frames, bool input, bool speaker,
                 bool auto_muted = false, bool cue = false) {
        if (cue) cue_tail = compact_frames;
        else cue_tail = cue_tail > frames ? cue_tail - frames : 0;
        if (speaker || cue) speaker_quiet = 0;
        else if (auto_muted && !cue_tail) speaker_quiet = compact_frames;
        else if (speaker_quiet < compact_frames) speaker_quiet += frames;
        if (input || speaker) quiet = 0;
        else if (quiet < stop_frames) quiet += frames;
    }

    Output packet(bool haptic) {
        if (haptic) quiet = 0;
        if (quiet >= stop_frames) return Output::Idle;
        return speaker_quiet >= compact_frames ? Output::Haptics : Output::Full;
    }
};

inline void pack(uint8_t (&p)[short_size], const int8_t (&samples)[64],
                 uint8_t sequence, uint8_t counter, uint8_t buffer, bool mic) {
    p[0] = 0x32;
    p[1] = sequence << 4;
    p[2] = 0x91;
    p[3] = 4;
    p[4] = mic ? 0x67 : 0x66;
    p[5] = p[6] = buffer;
    p[7] = counter;
    p[8] = 0x92;
    p[9] = 64;
    memcpy(p + 10, samples, 64);
}
}
