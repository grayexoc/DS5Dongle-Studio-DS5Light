"""Read only current profile: no full slot scan, no normal HID enumeration."""
from thread_start import start_thread
from studio_i18n import text as _ui_tr
import queue,threading,time
from studio_slots import StudioClient,_DEVICE_LOCK,devices
from device_binding import resolve_hid
from studio_profile_events import ProfileEvents


class PicoAbsent(RuntimeError):pass


def read_current(identity,previous=None,full=False,*,binding=None,check_ready=False):
    import hid
    if not _DEVICE_LOCK.acquire(blocking=False):return None
    locked=True
    try:
        target=None;device=None
        try:
            device=hid.device();device.open_path(identity.hid_path)
        except OSError:
            if device is not None:device.close();device=None
            _DEVICE_LOCK.release()
            locked=False
            rows=devices()
            if not _DEVICE_LOCK.acquire(blocking=False):return None
            locked=True
            if binding is not None:
                if binding.snapshot()!=identity:return None
                target=binding.resolve_hid(rows,external_mode_change=True)
            elif identity.container_id and (not identity.serial or not any(row.get('serial_number')==identity.serial for row in rows)):
                from windows_device_identity import hid_container
                rows=[dict(row,container_id=row.get('container_id') or hid_container(row['path'])) for row in rows]
            if binding is None:target=resolve_hid(rows,identity.hid_path,identity.serial,identity.container_id)
            if target is None and getattr(rows,'verification_pending',False):raise TimeoutError('Studio HID busy')
            if target is None:raise PicoAbsent(_ui_tr('선택한 Pico 재연결 대기'))
            device=hid.device()
            try:device.open_path(target['path'])
            except Exception:
                device.close();raise
        try:
            client=StudioClient(device)
            header=client.profile(include_mute=True,include_state=True,include_revision=True)
            old={k:previous.get(k) for k in ('index','name','edited')} if previous else None
            stamp={k:header[k] for k in ('index','name','edited')}
            extended='auto_haptics_enable' in header
            checked=extended or full or stamp!=old or previous.get('auto_haptics_enable') not in (0,1,2)
            if extended:
                profile=header
            elif checked:
                profile=client.profile_state(header)
            else:
                profile=dict(header,auto_haptics_enable=previous['auto_haptics_enable'])
            if not extended and stamp==old and previous.get('auto_haptics_enable')==profile.get('auto_haptics_enable'):
                mode = profile['auto_haptics_enable']
                keys = {1: ('mix_native_level', 'ah_dsp_source'), 2: ('ah_dsp_source',)}.get(mode, ())
                for key in keys:
                    if key in previous:profile.setdefault(key,previous[key])
            if binding is not None and binding.snapshot()!=identity:return None
            if check_ready:
                from studio_settings_protocol import SettingsClient
                profile=dict(profile,controller_ready=SettingsClient(device).controller_ready())
                if binding is not None and binding.snapshot()!=identity:return None
            return dict(path=target['path'] if target else identity.hid_path,row=target,profile=profile,
                        full=checked,extended=extended)
        finally:device.close()
    finally:
        if locked:_DEVICE_LOCK.release()

class ProfileWatch:
    INTERVAL=3.
    MODE_INTERVAL=10.
    EVENT_SAFETY_INTERVAL=30.
    def __init__(self):
        self.events=ProfileEvents()
        self.results=queue.SimpleQueue();self.busy=False;self.closed=False;self.key=None;self.generation=0
        self.next_check=0.;self.next_full=0.;self.profile=None;self.failures=0;self.was_paused=False
        self.extended=False;self.event_backed=False
        self.event_discovery=False;self.recovery_until=0.;self.discovery_pending=False
        self.recovery_attempts=0

    def wake_discovery(self):
        self.discovery_pending=True

    def tick(self,binding,enabled,token,seed=None,paused=False):
        now=time.monotonic();identity=binding.snapshot();key=(token,identity.serial,identity.hid_path) if enabled else None
        if enabled and (not self.failures or now<self.recovery_until or self.discovery_pending):
            self.events.tick(identity)
        else:
            self.events.stop.set();self.events.key=None;self.events.healthy=False;self.events.changed=False
        if key!=self.key:self.extended=False
        if key!=self.key or paused!=self.was_paused:
            rebound=bool(key and self.key and key[:2]==self.key[:2] and key[2]!=self.key[2])
            self.key=key;self.was_paused=paused;self.generation+=1
            self.next_check=now+self.INTERVAL;self.next_full=now+self.MODE_INTERVAL
            if rebound:self.next_check=self.next_full=now
            self.profile=dict(seed) if seed else None;self.failures=0
            self.recovery_until=0.;self.recovery_attempts=0
        result=None
        try:generation,data,error=self.results.get_nowait()
        except queue.Empty:pass
        else:
            self.busy=False
            if generation==self.generation and key is not None and not paused:
                if data:
                    if self.failures:data['recovered']=True
                    self.profile=data['profile'];self.failures=0;result=data
                    self.recovery_until=0.;self.recovery_attempts=0
                    self.extended=data.get('extended',False)
                    if data['full']:self.next_full=now+self.MODE_INTERVAL
                elif error:
                    if not self.recovery_until:self.recovery_until=now+5
                    self.failures+=1
                    self.recovery_attempts+=1
                if error:delay=(.5,1.,2.,5.)[min(self.recovery_attempts-1,3)]
                else:delay=.2 if not data else self.INTERVAL
                if error and now+delay>=self.recovery_until:
                    delay=float('inf') if error is PicoAbsent and self.event_discovery else self.EVENT_SAFETY_INTERVAL
                if data and self.extended and self.events.healthy:delay=self.EVENT_SAFETY_INTERVAL
                self.next_check=now+delay
        if self.discovery_pending and not paused and not self.busy:
            self.discovery_pending=False
            if key is not None and identity.hid_path:
                self.recovery_until=now+5;self.recovery_attempts=0
                self.next_check=self.next_full=now
        event_backed=self.extended and self.events.healthy
        if self.event_backed and not event_backed and not self.failures:
            self.next_check=min(self.next_check,now+self.INTERVAL)
            self.next_full=now
        self.event_backed=event_backed
        if self.events.changed:self.next_check=now;self.next_full=now
        if (self.closed or key is None or paused or self.busy or now<self.next_check or not identity.hid_path):return result
        self.events.changed=False
        generation=self.generation;previous=dict(self.profile) if self.profile else None;full=now>=self.next_full
        check_ready=bool(self.failures or self.recovery_until)
        self.busy=True;self.next_check=now+self.INTERVAL
        def work():
            try:self.results.put((generation,read_current(identity,previous,full,binding=binding,check_ready=check_ready),None))
            except Exception as exc:self.results.put((generation,None,type(exc)))
        try:start_thread(threading.Thread(target=work,name='DS5Light-profile-watch',daemon=True))
        except Exception as exc:self.results.put((generation,None,type(exc)))
        return result
    def close(self):self.closed=True;self.generation+=1;self.events.close()
