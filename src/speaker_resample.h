#pragma once

// 512 stereo frames span exactly 480 output frames. Each group consumes 16.
inline void speaker_resample(const float *src, float *dst) {
    static constexpr float weight[15] = {
        0,1.f/15,2.f/15,3.f/15,4.f/15,5.f/15,6.f/15,7.f/15,
        8.f/15,9.f/15,10.f/15,11.f/15,12.f/15,13.f/15,14.f/15
    };
    for (int group=0; group<32; ++group, src+=32, dst+=30) {
        for (int j=0; j<15; ++j) {
            const int i=2*j;
            dst[i]   = src[i]   + weight[j]*(src[i+2]-src[i]);
            dst[i+1] = src[i+1] + weight[j]*(src[i+3]-src[i+1]);
        }
    }
}
