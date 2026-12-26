"""Optional event-only vendor collection; legacy gamepad input is never opened."""
import queue
import re
import threading
import time
from thread_start import start_thread


def decode(raw):
    raw=bytes(raw)
    if (len(raw)!=16 or raw[:6]!=b'\x8fSLP1\x01' or raw[10] not in (*range(32),255)
            or raw[11] not in (0,1) or raw[12] not in (0,1,2) or raw[13] not in (0,1)
            or any(raw[14:])):raise ValueError('Invalid Studio profile event')
    return int.from_bytes(raw[6:10],'little')


def renew_subscription(device, last):
    # Old firmware ignores the hint and replies on the interrupt endpoint.
    if last is not None:
        hint = b'\x8fSLPR\x01' + last.to_bytes(4, 'little') + bytes(6)
        try:
            device.send_feature_report(hint)
        except (AttributeError, OSError):
            pass
    raw = bytes(device.get_feature_report(0x8f, 16))
    if len(raw) == 16 and raw[-1] == 1 and last is not None:
        if decode(raw[:-1] + b'\0') != last:
            raise ValueError('Invalid Studio renewal sequence')
        return True
    decode(raw)
    return False


def same_device(row,identity):
    if row.get('usage_page')!=0xff00 or row.get('usage')!=0x52:return False
    if identity.edge_serial_present is False:
        if row.get('serial_number'):return False
    elif identity.serial and row.get('serial_number')!=identity.serial:return False
    if not identity.hid_path or not row.get('path'):return False
    from windows_device_identity import usb_parent_id
    parent=identity.usb_parent_id or usb_parent_id(identity.hid_path)
    if parent:
        candidate=usb_parent_id(row['path'])
        if candidate:return candidate.casefold()==parent.casefold()
    if identity.serial and identity.edge_serial_present is not False:return True
    # Older devices may expose no parent ID or serial.
    normalize=lambda path:re.sub(rb'&col[0-9a-f]{2}',b'',path.lower())
    return bool(identity.hid_path and normalize(row['path'])==normalize(identity.hid_path))


class ProfileEvents:
    MISSING_RETRY_INTERVAL=60.

    def __init__(self):
        self.key=None;self.stop=threading.Event();self.results=queue.SimpleQueue()
        self.changed=False;self.healthy=False;self.retry_at=0.;self.closed=False
        self.missing=0
    def tick(self,identity):
        key=(identity.hid_path,identity.serial,identity.edge_serial_present)
        if self.closed:return
        if key!=self.key:
            self.stop.set();self.stop=threading.Event();self.key=key
            self.changed=False;self.healthy=False;self.retry_at=0.;self.missing=0
        while not self.results.empty():
            token,kind=self.results.get()
            if token is not self.stop:continue
            if kind=='ready':self.missing=0;self.healthy=True
            elif kind=='changed':self.changed=True
            elif kind=='missing':
                self.missing+=1
                delay=self.missing if self.missing<3 else self.MISSING_RETRY_INTERVAL
                self.retry_at=time.monotonic()+delay
            elif kind=='failed':self.healthy=False;self.retry_at=time.monotonic()+3
        if not identity.hid_path or time.monotonic()<self.retry_at:return
        self.retry_at=float('inf');token=self.stop
        def listen():
            device=None
            try:
                import hid
                rows=[r for r in hid.enumerate() if same_device(r,identity)]
                if len(rows)!=1:
                    self.results.put((token,'missing'))
                    return
                device=hid.device();device.open_path(rows[0]['path'])
                decode(device.get_feature_report(0x8f,16))
                last=None;now=time.monotonic();renew=now+30;ack_until=now+3
                while not token.is_set():
                    now=time.monotonic()
                    if ack_until is not None and now>=ack_until:
                        raise TimeoutError('Studio profile notification unavailable')
                    if now>=renew:
                        quiet=renew_subscription(device,last)
                        now=time.monotonic();renew=now+30;ack_until=None if quiet else now+3
                    raw=device.read(16,1000)
                    if not raw:continue
                    seq=decode(raw)
                    ack_until=None
                    if last is None:self.results.put((token,'ready'))
                    if seq!=last:self.results.put((token,'changed'));last=seq
            except Exception:self.results.put((token,'failed'))
            finally:
                if device is not None:device.close()
        try:start_thread(threading.Thread(target=listen,name='DS5Light-profile-events',daemon=True))
        except Exception:self.results.put((token,'failed'))
    def close(self):self.closed=True;self.stop.set()
