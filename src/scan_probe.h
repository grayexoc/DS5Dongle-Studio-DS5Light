#pragma once
#include <cstdint>
#include <cstring>

struct ScanProbe {
    static constexpr uint16_t opcode = 0x0c19; // HCI Read Scan Enable
    uint32_t session = 0, next_ms = 0, sent_ms = 0, read_ms = 0;
    uint32_t reads = 0, failures = 0, enabled = 0, blocked = 0;
    uint32_t last_us = 0, samples = 0, max_us = 0, gaps8 = 0, gaps12 = 0, gaps20 = 0;
    uint32_t last_gap_ms = 0;
    uint8_t mode = 0xff, status = 0xff;
    bool pending = false, discard = false, active = false, have_sample = false;

    bool monitoring = false;
    uint32_t renewed_ms = 0;

    void stop() {
        monitoring = have_sample = false;
        discard = pending;
    }
    bool running(uint32_t now) {
        if (monitoring && now - renewed_ms >= 30000) stop();
        return monitoring;
    }
    void renew(uint32_t now) {
        if (!active) return;
        if (!running(now)) {
            monitoring = true;
            mode = status = 0xff;
            reads = failures = enabled = read_ms = 0;
            samples = max_us = gaps8 = gaps12 = gaps20 = last_gap_ms = 0;
            next_ms = now + 1500;
        }
        renewed_ms = now;
    }
    void connect(uint32_t now) {
        const bool outstanding = pending;
        const uint32_t id = session + 1;
        *this = {};
        session = id;
        pending = discard = outstanding;
        sent_ms = now;
    }
    void ready() {
        active = true;
    }
    void disconnect() {
        active = false;
        stop();
        mode = status = 0xff;
    }
    bool allow_restore(bool connected) {
        if (!connected) return true;
        ++blocked;
        return false;
    }
    bool due(uint32_t now) {
        if (pending && now - sent_ms >= 2000 && status != 0xfe) {
            // There is no transaction ID. Drain the old reply before reusing the opcode.
            mode = 0xff;
            status = 0xfe;
            discard = true;
            ++failures;
        }
        return active && !pending && int32_t(now - next_ms) >= 0;
    }
    void start(uint32_t now) {
        pending = true;
        discard = false;
        sent_ms = now;
        next_ms = now + 17000;
    }
    void complete(uint32_t now, uint8_t result, uint8_t value) {
        if (!pending) return;
        pending = false;
        if (!running(now) || discard) return;
        read_ms = now;
        status = result ? result : uint8_t(value > 3 ? 0xfd : 0);
        mode = status ? 0xff : value;
        if (status) ++failures;
        else {
            ++reads;
            if (mode) ++enabled;
        }
    }
    void input(uint32_t us, uint32_t ms) {
        if (!running(ms)) return;
        if (have_sample) {
            const uint32_t gap = us - last_us;
            if (gap > max_us) max_us = gap;
            if (gap >= 8000) {
                ++gaps8;
                if (gap >= 12000) ++gaps12;
                if (gap >= 20000) ++gaps20;
                last_gap_ms = ms;
            }
        }
        ++samples;
        last_us = us;
        have_sample = true;
    }
    void snapshot(uint8_t *out) const {
        out[0] = mode;
        out[1] = status;
        out[2] = uint8_t(active) | (uint8_t(pending) << 1) | 4 | (uint8_t(monitoring) << 3);
        out[3] = 1;
        const uint32_t values[] = {session, reads, failures, enabled, blocked, read_ms,
                                   samples, max_us, gaps8, gaps12, gaps20, last_gap_ms};
        std::memcpy(out + 4, values, sizeof(values));
    }
};
