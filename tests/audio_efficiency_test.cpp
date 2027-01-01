#include "audio_efficiency.h"
#include <cassert>
#include <cstdio>
#include <algorithm>

int main() {
    audio_efficiency::Silence silence;
    assert(silence.cached(true, true));
    assert(!silence.cached(false, true));
    for (int i = 0; i < 32; ++i) assert(!silence.cached(true, true));
    assert(silence.cached(true, true));
    assert(!silence.cached(true, false));
    silence = {};
    assert(silence.cached(true, true));
    float buf[1024], ref[1024];
    for (unsigned start = 0; start < 1024; start += 2) {
        for (unsigned frames = 1; frames <= 48; ++frames) {
            std::fill_n(buf, 1024, 123.f);
            audio_efficiency::MutedPrefix block;
            unsigned pos = start;
            const bool skipped = block.skip_partial(buf, pos, frames * 2);
            assert(skipped == (start + frames * 2 < 1024));
            assert(pos == start + (skipped ? frames * 2 : 0));
            block.resume(buf, pos);
            assert(buf[pos] == 123.f);
            if (skipped) assert(buf[pos-1] == 0.f);
            if (start) assert(buf[start-1] == 123.f);
        }
    }
    for (unsigned cut = 0; cut <= 1024; cut += 2) {
        for (int pattern = 0; pattern < 8; ++pattern) {
            std::fill_n(buf, 1024, 123.f);
            audio_efficiency::MutedPrefix prefix;
            bool all_muted = true;
            for (unsigned pos = 0; pos < 1024; pos += 2) {
                const bool mute = pattern & (pos < cut ? 1 : pos < cut + 96 ? 2 : 4);
                all_muted &= mute;
                ref[pos] = ref[pos+1] = mute ? 0.f : 1.f;
                if (mute) prefix.skip(buf, pos, 2);
                else {
                    prefix.resume(buf, pos);
                    buf[pos] = buf[pos+1] = 1.f;
                }
            }
            if (all_muted) assert(buf[1023] == 123.f && buf[0] == 123.f);
            else assert(std::equal(buf, buf+1024, ref));
        }
    }
    puts("PASS: startup silence, live tail, missing cache and 4104 mute transitions");
}
