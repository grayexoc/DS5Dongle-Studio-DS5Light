#pragma once
#include <cstdint>

struct LinkHealth {
    uint32_t last_input = 0, last_progress = 0, last_probe = 0, last_retry = 0;
    bool seen = false, stale = false, probing = false, retrying = false;

    void input(uint32_t now) {
        last_input = last_progress = now;
        seen = true;
        stale = retrying = false;
    }

    bool request_signal(uint32_t now) {
        if (probing && now - last_probe < 1000) return false;
        probing = true;
        last_probe = now;
        return true;
    }

    enum Action { None, Neutral, Probe, Disconnect };
    Action check(uint32_t now, bool suspended) {
        if (suspended) {
            last_input = last_progress = now;
            return None;
        }
        const uint32_t gap = now - last_input;
        if (gap < (seen ? 750u : 3000u)) return None;
        if (!stale) {
            stale = true;
            return Neutral;
        }
        if (gap >= 8000 && (now - last_progress >= 8000 || gap >= 12000) &&
            (!retrying || now - last_retry >= 5000)) {
            retrying = true;
            last_retry = now;
            return Disconnect;
        }
        return Probe;
    }
};

struct DockDetection {
    uint32_t start = 0, last = 0;
    bool tracking = false, requested = false;

    bool update(bool detected, uint32_t now) {
        if (!detected) {
            tracking = requested = false;
            return false;
        }
        if (!tracking || now - last > 100) start = now;
        tracking = true;
        last = now;
        return !requested && now - start >= 250;
    }
};
