#include "../src/link_options.h"

constexpr bool sequence() {
    LinkOptions x;
    x.begin(1,0,0,0);
    if (x.active()) return false;
    x.begin(1,8,1000,0);
    if (x.next(1,false) != x.Idle || x.next(2,true) != x.Flush) return false;
    x.submitted(x.Flush,0);
    if (x.next(3,true) != x.Idle || x.finish(x.Flush,2) || !x.finish(x.Flush,1)) return false;
    if (x.next(4,true) != x.Qos) return false;
    x.submitted(x.Qos,0);
    if (x.finish(x.AwaitQos,1) || x.status(x.Qos,0)) return false;
    return x.finish(x.AwaitQos,1) && !x.active();
}
constexpr bool reconnect() {
    LinkOptions x;
    x.begin(1,0,1000,0);
    x.submitted(x.Qos,0);
    x.disconnect();
    x.begin(1,8,1000,1);
    x.status(x.Qos,0);
    if (x.next(2,true) != x.Idle || x.finish(x.AwaitQos,1)) return false;
    if (x.next(3,true) != x.Flush) return false;
    x.submitted(x.Flush,1);
    if (x.next(4,true) != x.Qos) return false;
    x.submitted(x.Qos,0);
    return x.status(x.Qos,12) && !x.active();
}
constexpr bool timeout() {
    LinkOptions x;
    x.begin(1,8,1000,0xfffffff0);
    if (x.next(2984,true) != x.Idle || x.active()) return false;
    x.begin(2,8,1000,3000);
    x.submitted(x.Flush,0);
    return x.next(6000,true) == x.Idle && !x.active() && !x.finish(x.Flush,2);
}
static_assert(sequence());
static_assert(reconnect());
static_assert(timeout());
