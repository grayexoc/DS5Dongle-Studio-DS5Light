"""Read-only DS5Light accent16 telemetry. Separate HID pages are not simultaneous."""
import argparse
import csv
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'DS5Light'))
from device_diagnostics import (SettingsClient, tagged_command, decode_status,
                                decode_transport, decode_speaker_counters, decode_control_traffic)
from studio_slots import devices
from monitor_compact_audio import counters

FIELDS = ('us blocks audio_us block_max_us slow500 slow1000 codec_us codec_max_us '
          'codec_calls attacks strong fifo_peak usb_peak_bytes').split()
GAUGES = set('block_max_us codec_max_us fifo_peak usb_peak_bytes max_age_ms queue_depth '
             'first_stall_ms max_native_gap_ms ready stream mode uptime_ms front_peak rear_peak'.split())


def timing(reply):
    if len(reply) != 63 or reply[:5] != bytes([102,30,0,1,12]) or reply[9:11] != bytes([166,1]):
        raise ValueError('Accent16 시험 펌웨어 응답을 확인할 수 없습니다.')
    return dict(zip(FIELDS, struct.unpack_from('<13I', reply, 11)))


WORK = 'worker_us idle_calls idle_us speaker_calls speaker_us mic_calls mic_us cached opus_calls opus_us wait_samples wait_us immediate'.split()
STAGES = 'window_us count block prefix header state haptics speaker prepare copy crc enqueue peak'.split()
GAUGES.update(('full_peak','slow_peak','route','host_muted','mode_muted'))


def detail(reply, page):
    marker = 0xa7 if page == 13 else 0xa8
    if len(reply) != 63 or reply[:5] != bytes([102,30,0,1,page]) or reply[9:11] != bytes([marker,3]):
        raise ValueError('Accent16 R3 firmware required')
    prefix = 'full_' if page == 14 else 'slow_'
    keys = WORK if page == 13 else [prefix + k for k in STAGES]
    return dict(zip(keys, struct.unpack_from('<13I', reply, 11)))


TRIAL = ('trial_us trial startup_frames deferred_calls deferred_us deferred_peak '
         'combined_us combined_count combined_slow combined_peak dispatch_us dispatch_count reserved').split()
GAUGES.update(('trial', 'deferred_peak', 'combined_peak', 'reserved'))


def trial_page(client, setting=None):
    if setting is None:
        reply = tagged_command(client, 30, 16)
    else:
        import secrets
        if setting not in (0, 1, 2, 3):
            raise ValueError('Unknown test')
        tag = bytes([16]) + secrets.token_bytes(4)
        reply = client.command(30, tag + b'R4AB' + bytes([setting]), report=0x84,
                               echo=bytes([1])+tag, echo_offset=3, attempts=6)
    if len(reply)!=63 or reply[:5]!=bytes([102,30,0,1,16]) or reply[9:11]!=bytes([169,4]):
        raise ValueError('R4 unavailable or playback in progress')
    values = dict(zip(TRIAL, struct.unpack_from('<13I', reply, 11)))
    if setting is not None and values['trial'] != setting:
        raise RuntimeError('Trial readback failed')
    return values


def sample(client, *, r3=False, r4=False):
    def page(i):
        return tagged_command(client, 30, i)
    row = timing(page(12))
    status = decode_status(page(0))
    row.update(ready=status['ready'], stream=status['audio_stream'], mode=status['auto_haptics'],
               uptime_ms=status['uptime_ms'], front_peak=status['front_peak'], rear_peak=status['rear_peak'])
    if r4:
        row.update(trial_page(client))
    if r3 or r4:
        row.update(route=status.get('output_route'), host_muted=status.get('host_muted'),
                   mode_muted=status.get('mode_muted'))
        for number in (13,14,15):
            row.update(detail(page(number), number))
    tr = decode_transport(page(1))
    tr.pop('control_diagnostics', None)
    row.update(tr)
    row.update(decode_speaker_counters(page(2)))
    raw = page(7)
    row['short142'], row['full398'] = counters(raw)
    control = decode_control_traffic(raw)
    for name in ('control_drops','starvation_recoveries','reserved_replaced'):
        row[name] = control[name]
    return row


def interval(prev, row):
    delta = {k: (v if k in GAUGES else (v-prev[k]) & 0xffffffff) for k,v in row.items()}
    us = delta['us']
    if not 0 < us <= 10_000_000 or (row['uptime_ms']-prev['uptime_ms']) & 0xffffffff > 10000:
        raise RuntimeError('장치 재시작 또는 측정 공백이 감지됐습니다. 새 기록을 시작하세요.')
    delta['block_mean_us'] = round(delta['audio_us']/delta['blocks'],2) if delta['blocks'] else None
    delta['core0_audio_pct'] = round(100*delta['audio_us']/us,2)
    delta['core1_codec_pct'] = round(100*delta['codec_us']/us,2)
    if 'worker_us' in delta:
        window = delta['worker_us']
        if not 0 < window <= 10_000_000:
            raise RuntimeError('Invalid R3 sampling interval')
        delta['core1_loop_pct'] = delta.pop('core1_codec_pct')
        for name in ('idle','speaker','mic','opus'):
            delta[name+'_pct'] = round(100*delta[name+'_us']/window, 3)
        delta['work_pct'] = round(100*(delta['speaker_us']+delta['mic_us'])/window, 3)
        for prefix in ('full_', 'slow_'):
            n = delta[prefix+'count']
            for stage in STAGES[2:-1]:
                k = prefix+stage
                delta[k+'_mean_us'] = round(delta[k]/n, 2) if n else None
    if 'trial' in delta:
        if row['trial'] != prev['trial']:
            raise RuntimeError('Trial changed during sampling')
        for name in ('combined','dispatch','deferred'):
            n = delta[name + ('_calls' if name == 'deferred' else '_count')]
            delta[name+'_mean_us'] = round(delta[name+'_us']/n,2) if n else None
    return delta


def monitor(seconds, path, *, r3=False, r4=False):
    import hid
    rows = devices()
    if len(rows)!=1:
        raise RuntimeError('Studio 피코 한 대만 연결하세요.')
    dev = hid.device()
    try:
        dev.open_path(rows[0]['path'])
        client = SettingsClient(dev, sleep=lambda _:time.sleep(.018))
        prev = sample(client, r3=r3, r4=r4)
        print(path, flush=True)
        print('Core0 audio% | Core1 work% (R2 loop%) | mean/max us | >=500/1000 | strong/hits | 142/398 | FIFO/peak | overflow expired retry error')
        with path.open('x', newline='', encoding='utf-8-sig') as f:
            writer = None
            start = time.monotonic()
            for i in range(1,seconds+1):
                time.sleep(max(0,start+i-time.monotonic()))
                row = sample(client, r3=r3, r4=r4)
                d = interval(prev,row)
                prev = row
                d['timestamp'] = datetime.now().isoformat(timespec='milliseconds')
                if writer is None:
                    writer = csv.DictWriter(f, fieldnames=list(d))
                    writer.writeheader()
                writer.writerow(d)
                f.flush()
                d['display_pct'] = d['work_pct'] if r3 or r4 else d['core1_codec_pct']
                print('{core0_audio_pct} | {display_pct} | {block_mean_us}/{block_max_us} | '
                      '{slow500}/{slow1000} | {strong}/{attacks} | {short142}/{full398} | '
                      '{queue_depth}/{fifo_peak} | {overflow} {expired} {retries} {send_error}'.format(**d),flush=True)
    finally:
        dev.close()


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--out', type=Path, default=Path(datetime.now().strftime('accent16-%Y%m%d-%H%M%S.csv')))
    parser.add_argument('--r3', action='store_true')
    parser.add_argument('--r4', action='store_true')
    args=parser.parse_args()
    if args.seconds<1:parser.error('seconds must be positive')
    try:
        monitor(args.seconds,args.out,r3=args.r3,r4=args.r4)
    except KeyboardInterrupt:
        pass
