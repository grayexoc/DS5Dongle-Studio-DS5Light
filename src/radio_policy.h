#pragma once
#include <cstdint>

struct SetupRetry {
    enum Step { Idle, Create, Auth, Encrypt };
    Step step = Idle;
    uint32_t started = 0, next = 0;

    void start(Step s, uint32_t now) { step = s; started = next = now; }
    void clear() { step = Idle; }
    bool due(uint32_t now) const { return step != Idle && int32_t(now - next) >= 0; }
    bool expired(uint32_t now) const { return now - started >= 1000; }
    void defer(uint32_t now) { next = now + 10; }
};

struct RadioWatch {
    enum class Action { None, Query, Recover };
    enum Phase { Off, Quiet, Waiting } phase = Off;
    uint32_t since = 0;

    void event(uint32_t now) { phase = Quiet; since = now; }
    void sent(uint32_t now) { phase = Waiting; since = now; }
    void reply() { phase = Off; }

    Action tick(uint32_t now, bool paused) {
        if (phase == Off) return Action::None;
        if (paused) { event(now); return Action::None; }
        if (now - since < 5000) return Action::None;
        return phase == Waiting ? Action::Recover : Action::Query;
    }
};
