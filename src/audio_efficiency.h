#pragma once
#include <algorithm>

namespace audio_efficiency {
struct Silence {
    // A new encoder has no audible tail to drain.
    unsigned remaining = 0;
    bool cached(bool muted, bool available) {
        if (!muted) remaining = 32;
        else if (remaining) --remaining;
        else return available;
        return false;
    }
};

struct MutedPrefix {
    bool skipped = false;
    template<unsigned N>
    bool skip_partial(float (&pcm)[N], unsigned &pos, unsigned count) {
        // Leave the frame that publishes a block on the sample clock.
        if (!count || count >= N - pos) return false;
        skip(pcm, pos, count);
        pos += count;
        return true;
    }
    void skip(float *pcm, unsigned pos, unsigned count) {
        if (!pos) skipped = true;
        if (!skipped) std::fill_n(pcm + pos, count, 0.f);
    }
    void resume(float *pcm, unsigned pos) {
        if (skipped) std::fill_n(pcm, pos, 0.f);
        skipped = false;
    }
};
}
