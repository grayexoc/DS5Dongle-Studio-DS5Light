#pragma once
#include <stdint.h>

// A command status has no handle. Keep an outstanding command across
// disconnect until drained or the controller resets, even on handle reuse.
struct LinkOptions {
    enum Step { Idle, Flush, Qos, AwaitQos };
    Step pending = Idle;
    uint16_t handle = 0, sent_handle = 0, flush = 0, latency = 0;
    uint32_t started = 0;
    bool retired = false;

    constexpr void disconnect() {
        flush = latency = 0;
        retired = pending != Idle;
    }
    constexpr void begin(uint16_t link, uint16_t ft, uint16_t us, uint32_t now) {
        disconnect();
        handle = link;
        flush = ft;
        latency = us;
        started = now;
    }
    constexpr bool active() const {
        return flush || latency || (pending != Idle && !retired);
    }
    constexpr Step next(uint32_t now, bool credit) {
        if (now - started >= 3000) disconnect();
        if (!credit || pending != Idle) return Idle;
        return flush ? Flush : latency ? Qos : Idle;
    }
    constexpr void submitted(Step step, uint8_t error) {
        if (step == Flush) flush = 0;
        else latency = 0;
        if (!error) {
            sent_handle = handle;
            pending = step;
            retired = false;
        }
    }
    constexpr bool finish(Step step, uint16_t link) {
        if (pending != step || link != sent_handle) return false;
        pending = Idle;
        return !retired;
    }
    constexpr bool status(Step step, uint8_t error) {
        if (pending != step) return false;
        if (error) return finish(step, sent_handle);
        if (step == Qos) pending = AwaitQos;
        return false;
    }
};
