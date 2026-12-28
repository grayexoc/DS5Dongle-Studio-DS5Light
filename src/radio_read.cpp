// Adapted from omihaz, awalol/DS5Dongle PR #319 (MIT), https://github.com/awalol/DS5Dongle/pull/319
//
// Replaces the SDK's cyw43_btbus_read() with --wrap (see CMakeLists.txt).
//
// The SDK reads a packet from the ring in the radio chip in two parts, asks for the ring
// pointers before both, and moves the bus window to the ring and back around every access.
// Here the window stays on the ring for the whole packet.
//

#include <algorithm>
#include <cstdint>
#include <cstring>

#include "pico.h"

extern "C" {
#include "cybt_shared_bus_driver.h"
#include "cyw43.h"
#include "cyw43_internal.h"

// cybt_fw_membuf_info_t in cybt_shared_bus_driver.c of SDK 2.2.0. The SDK does not export it.
extern struct {
    uint32_t host2bt_buf_addr;
    uint32_t host2bt_in_addr;
    uint32_t host2bt_out_addr;
    uint32_t bt2host_buf_addr;
    uint32_t bt2host_in_addr;
    uint32_t bt2host_out_addr;
} buf_info;

int __wrap_cyw43_btbus_read(uint8_t *buf, uint32_t max_buf_size, uint32_t *size);
void __real_cyw43_bluetooth_hci_process();
void __wrap_cyw43_bluetooth_hci_process();
}

namespace {

constexpr uint32_t RING_SIZE = BTSDIO_FWBUF_SIZE;
constexpr uint32_t HEADER_SIZE = 4;
static_assert(RING_SIZE == 4096 && CYW43_BUS_MAX_BLOCK_SIZE == 64);
static_assert(sizeof(buf_info) == 24);

// From the SDK's cyw43_ll.c, which does not export them.
constexpr uint32_t WINDOW_LOW = 0x1000a;
constexpr uint32_t WINDOW_MID = 0x1000b;
constexpr uint32_t WINDOW_HIGH = 0x1000c;
constexpr uint32_t WINDOW_MASK = 0x7fff;
constexpr uint32_t ACCESS_32_BIT = 0x8000;
constexpr uint32_t CHIPCOMMON = 0x18000000;

constexpr int AWAKE_ATTEMPTS = 300;
constexpr int READ_ATTEMPTS = 8;

// The ring was empty after the last packet, so the read that ends the SDK's loop
// needs no bus transfer.
bool known_empty = false;

cyw43_int_t *bus() {
    return reinterpret_cast<cyw43_int_t *>(&cyw43_state.cyw43_ll);
}

bool __not_in_flash_func(set_window)(uint32_t addr) {
    cyw43_int_t *self = bus();
    addr &= ~WINDOW_MASK;
    const uint32_t changed = self->cur_backplane_window == UINT32_MAX
        ? UINT32_MAX : addr ^ self->cur_backplane_window;
    if (((changed & 0xff000000) && cyw43_write_reg_u8(self, BACKPLANE_FUNCTION, WINDOW_HIGH, addr >> 24)) ||
        ((changed & 0x00ff0000) && cyw43_write_reg_u8(self, BACKPLANE_FUNCTION, WINDOW_MID, (addr >> 16) & 0xff)) ||
        ((changed & 0x0000ff00) && cyw43_write_reg_u8(self, BACKPLANE_FUNCTION, WINDOW_LOW, (addr >> 8) & 0xff))) {
        self->cur_backplane_window = UINT32_MAX;
        return false;
    }
    self->cur_backplane_window = addr;
    return true;
}

bool __not_in_flash_func(read_memory)(uint32_t addr, uint8_t *dst, uint32_t len) {
    while (len > 0) {
        const uint32_t offset = addr & WINDOW_MASK;
        const uint32_t part = std::min({len, uint32_t{CYW43_BUS_MAX_BLOCK_SIZE}, WINDOW_MASK + 1 - offset});
        if (!set_window(addr)) return false;
        if (cyw43_read_bytes(bus(), BACKPLANE_FUNCTION, offset | ACCESS_32_BIT, part, dst)) return false;
        addr += part;
        dst += part;
        len -= part;
    }
    return true;
}

bool __not_in_flash_func(read_ring)(uint32_t at, uint8_t *dst, uint32_t len) {
    at %= RING_SIZE;
    const uint32_t part = std::min(len, RING_SIZE - at);
    return read_memory(buf_info.bt2host_buf_addr + at, dst, part) &&
           read_memory(buf_info.bt2host_buf_addr, dst + part, len - part);
}

struct Ring {
    uint32_t in;   // where the chip writes next
    uint32_t out;  // where we read next
};

Ring __not_in_flash_func(read_pointers)() {
    Ring ring;
    static_assert(sizeof(ring) == 8);
    if (!read_memory(buf_info.bt2host_in_addr, reinterpret_cast<uint8_t *>(&ring), sizeof(ring)))
        return {RING_SIZE, RING_SIZE};
    return ring;
}

// A wrong pointer that is written back would break the ring for good.
bool plausible(const Ring &ring) {
    return ring.in < RING_SIZE && ring.out < RING_SIZE;
}

bool __not_in_flash_func(wait_awake)() {
    if (cybt_set_bt_awake(true)) return false;
    for (int i = 0; i < AWAKE_ATTEMPTS; ++i) {
        if (cybt_awake()) return true;
        cyw43_delay_ms(1);
    }
    return false;
}

} // namespace

static int __not_in_flash_func(read_packet)(uint8_t *buf, uint32_t max_buf_size, uint32_t *size) {
    *size = 0;
    if (known_empty) {
        known_empty = false;
        return 0;
    }
    if (max_buf_size < 8 || buf_info.bt2host_out_addr != buf_info.bt2host_in_addr + 4 || !wait_awake()) return -1;
    Ring ring = read_pointers();
    for (int i = 1; i < READ_ATTEMPTS && !plausible(ring); i++) ring = read_pointers();
    if (!plausible(ring)) {
        set_window(CHIPCOMMON);
        return -1;
    }
    uint32_t available = (ring.in - ring.out) % RING_SIZE;
    if (available < HEADER_SIZE) {
        if (!set_window(CHIPCOMMON)) return -1;
        cybt_toggle_bt_intr();
        return 0;
    }

    const uint32_t first = std::min({available, max_buf_size & ~3u, uint32_t{CYW43_BUS_MAX_BLOCK_SIZE}});
    uint32_t length = 0, total = 0;
    // A transfer can go wrong, so read an unlikely length again before giving up. A failed one
    // reads as zeros, and an empty packet would put this side out of step with the packets.
    for (int i = 0; i < READ_ATTEMPTS; i++) {
        if (!read_ring(ring.out, buf, first)) return -1;
        length = buf[0] | (buf[1] << 8) | (buf[2] << 16);
        total = HEADER_SIZE + ((length + 3) & ~3u);
        if (length > 0 && length <= max_buf_size - HEADER_SIZE && total <= available) break;
        // Or the rest of the packet was still on its way.
        const Ring now = read_pointers();
        if (plausible(now) && now.out == ring.out) available = (now.in - ring.out) % RING_SIZE;
    }
    if ((length == 0 && buf[3] == 0) || length > max_buf_size - HEADER_SIZE) {
        set_window(CHIPCOMMON);
        return -1;
    }
    if (total > available) {
        // Not all of it is there yet, so leave it in the ring.
        set_window(CHIPCOMMON);
        return 0;
    }
    const uint32_t direct = std::min(total, max_buf_size & ~3u);
    if (direct > first && !read_ring(ring.out + first, buf + first, direct - first)) return -1;
    if (total > direct) {
        // The padding of the longest packet does not fit into the buffer.
        uint8_t last_word[4];
        if (!read_ring(ring.out + direct, last_word, sizeof(last_word))) return -1;
        memcpy(buf + direct, last_word, HEADER_SIZE + length - direct);
    }

    const uint32_t out = (ring.out + total) % RING_SIZE;
    if (!set_window(buf_info.bt2host_out_addr)) return -1;
    if (cyw43_write_reg_u32(bus(), BACKPLANE_FUNCTION,
                            (buf_info.bt2host_out_addr & WINDOW_MASK) | ACCESS_32_BIT, out)) return -1;
    if (!set_window(CHIPCOMMON)) set_window(CHIPCOMMON);
    cybt_toggle_bt_intr();

    // After the toggle: a packet that arrives later raises a new interrupt.
    known_empty = read_pointers().in == out;
    set_window(CHIPCOMMON);
    *size = HEADER_SIZE + length;
    return 0;
}

int __not_in_flash_func(__wrap_cyw43_btbus_read)(uint8_t *buf, uint32_t max_buf_size, uint32_t *size) {
    CYW43_THREAD_ENTER
    const int result = read_packet(buf, max_buf_size, size);
    if (result != 0 || bus()->cur_backplane_window != CHIPCOMMON) set_window(CHIPCOMMON);
    CYW43_THREAD_EXIT
    return result;
}

void __not_in_flash_func(__wrap_cyw43_bluetooth_hci_process)() {
    // A packet handler that polls while it waits runs this loop nested, with new packets in
    // the ring. It must not trust what the outer read has found.
    known_empty = false;
    __real_cyw43_bluetooth_hci_process();
}
