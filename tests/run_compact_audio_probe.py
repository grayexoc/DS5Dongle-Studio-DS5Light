"""Check report packing and queue policy before enabling compact wireless audio."""
from pathlib import Path
import re
import struct

root = Path(__file__).resolve().parents[1]
audio = (root/'src/audio.cpp').read_text(encoding='utf8')
bt = (root/'src/bt.cpp').read_text(encoding='utf8')
def number(key):
    return int(re.search(r'#define\s+'+key+r'\s+(\d+)', audio)[1])
large, samples = number('REPORT_SIZE'), number('SAMPLE_SIZE')
small = int(re.search(r'pkt\[(\d+)\]', audio.split('void update_mic_status()',1)[1])[1])
assert 'const unsigned state_size = auto_mode == 0 ? 0 : 65;' in audio
assert 'const unsigned haptic_tag = 11 + state_size;' in audio
assert 'const bool audio = pending_send.data[1] == 0x36;' in bt
for mode in ('native','mix','replace'):
    offset = 11 + (0 if mode=='native' else 65)
    fits = preserved = counted = 0
    for i in range(3000):
        packet = bytearray(large)
        packet[0] = 0x36
        packet[3] = 7
        payload = bytes((j+i)%256 for j in range(samples))
        packet[offset:offset+2+samples] = bytes([0x92,samples]) + payload
        candidate = packet[:small]
        candidate[0] = 0x32
        fits += offset+2+samples <= small-4
        # Reserve the same four trailer bytes used by fill_output_report_checksum.
        struct.pack_into('<I',candidate,small-4,0)
        preserved += candidate[offset+2:offset+2+samples] == payload
        counted += candidate[0] == 0x36
    print(mode, 'fits', fits, 'preserved', preserved, 'classified_audio', counted)
    assert preserved == fits == (3000 if mode=='native' else 0)
    assert counted == 0
