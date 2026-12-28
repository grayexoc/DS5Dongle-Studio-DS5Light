"""Read Studio scan and input counters. No profile, pairing or output commands."""
import argparse
import json
import re
from pathlib import Path
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'DS5Light'))
from device_diagnostics import tagged_command
from studio_settings_protocol import SettingsClient
from studio_slots import devices, _DEVICE_LOCK

FIELDS = ('session', 'reads', 'failures', 'enabled_reads', 'blocked_restores',
          'last_response_ms', 'bt_reports', 'max_gap_us', 'gaps_ge_8ms',
          'gaps_ge_12ms', 'gaps_ge_20ms', 'last_gap_ms')


def decode(reply):
    if len(reply) != 63 or reply[:4] != bytes((0x66, 0x1e, 0, 1)) or reply[4] not in (9, 10, 11) or reply[12] != 1:
        raise ValueError('Unsupported scan probe')
    mode, status, flags = reply[9:12]
    values = dict(zip(FIELDS, struct.unpack_from('<12I', reply, 13)))
    valid = bool(flags & 1 and values['reads'] and not status and mode < 4)
    values.update(active=bool(flags & 1), pending=bool(flags & 2), status=status,
                  last_scan_enable=mode if valid else None,
                  inquiry_scan=bool(mode & 1) if valid else None,
                  page_scan=bool(mode & 2) if valid else None)
    if flags & 4:
        values['monitoring'] = bool(flags & 8)
    if reply[61] & 0xf0 == 0xa0:
        phase = reply[61] & 0x0f
        names = ('idle', 'write', 'writing', 'read', 'reading', 'verified_off', 'still_on', 'failed')
        if phase >= len(names) or (phase in (5, 6) and reply[62]):
            raise ValueError('Invalid AFH assessment result')
        values.update(afh_phase=names[phase], afh_status=reply[62],
                      afh_assessment_enabled={5: False, 6: True}.get(phase))
    return values


def ab_variant(client, data):
    from app_version import firmware_build
    build = firmware_build(client.metadata(5))
    if not build.endswith(('-BASE', '-FAST')):
        raise SystemExit('Expected the SPI comparison firmware.')
    if not data.get('active') or data.get('monitoring') is not False:
        raise SystemExit('Connect the controller and stop any active scan monitor first.')
    return build


def main():
    import hid
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, default=0,
                        help='Enable temporary diagnostics for this duration. Zero reads status only.')
    parser.add_argument('--spi-ab', action='store_true',
                        help='Require a BASE or FAST build and check session continuity.')
    args = parser.parse_args()
    if args.spi_ab and not args.seconds:
        parser.error('Use --spi-ab with a positive duration')
    if not 0 <= args.seconds <= 3600:
        parser.error('Use 0 to 3600 seconds')
    with _DEVICE_LOCK:
        rows = devices()
        if len(rows) != 1:
            raise SystemExit('Connect exactly one Studio controller.')
        row = rows[0]
        if row['vendor_id'] == 0x054c:
            from windows_device_identity import usb_parent_id
            parent = usb_parent_id(row['path'])
            def same_device(path):
                if parent:
                    return usb_parent_id(path) == parent
                def base(value):
                    return re.sub(rb'&col[0-9a-f]{2}', b'', value.lower())
                return base(path) == base(row['path'])
            if not any(r.get('usage_page') == 0xff00 and r.get('usage') == 0x52
                       and same_device(r['path'])
                       for r in hid.enumerate(row['vendor_id'], row['product_id'])):
                raise SystemExit('Studio vendor collection missing.')
        device = hid.device()
        try:
            device.open_path(row['path'])
            client = SettingsClient(device)
            data = decode(tagged_command(client, 0x1e, 9))
            if args.spi_ab:
                build = ab_variant(client, data)
                session = data['session']
                first = None
            start = time.monotonic()
            temporary = args.seconds > 0 and 'monitoring' in data
            try:
                while True:
                    if temporary:
                        data = decode(tagged_command(client, 0x1e, 10))
                    elapsed = time.monotonic() - start
                    if args.spi_ab:
                        if data['session'] != session or not data['active'] or not data.get('monitoring'):
                            raise SystemExit('Connection or monitor changed. Discard this run.')
                        if first is None:
                            first = elapsed
                            reports = data['bt_reports']
                        data['build'] = build
                        if elapsed > first:
                            data['bt_hz'] = round((data['bt_reports'] - reports) / (elapsed - first), 2)
                    print(json.dumps(dict(seconds=round(elapsed, 3), **data)), flush=True)
                    if elapsed >= args.seconds:
                        break
                    time.sleep(min(5, args.seconds - elapsed))
                    if not temporary:
                        data = decode(tagged_command(client, 0x1e, 9))
            finally:
                if temporary:
                    tagged_command(client, 0x1e, 11)
        finally:
            device.close()


if __name__ == '__main__':
    main()
