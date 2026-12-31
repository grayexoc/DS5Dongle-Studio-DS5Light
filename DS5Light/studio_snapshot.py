"""One serialized, bounded read; version fields match the original portal."""
from studio_i18n import text as _ui_tr
import time
from studio_slots import devices,_DEVICE_LOCK,studio_features
from studio_settings_protocol import SettingsClient
from device_binding import resolve_hid

def snapshot_error_text(error):
    detail = str(error)
    if isinstance(error,PermissionError) or getattr(error,'winerror',None) in (5,32):
        from localization import LANGUAGE
        return ('Check device access and close other Pico management apps. Retry.' if LANGUAGE=='en'
                else '장치 접근 권한을 확인하고 다른 Pico 관리 앱을 닫은 뒤 다시 시도하세요.')
    stage = getattr(error, 'studio_snapshot_stage', None)
    if stage is None:
        return detail
    hint = ''
    if stage in ('Studio 장치 검색 완료 · 설정 HID 열기 실패', '설정 HID 열기 완료 · 펌웨어 정보 조회 실패'):
        hint = ' · ' + _ui_tr('설정 웹 페이지와 다른 관리 앱을 닫고 다시 시도하세요.')
    return _ui_tr(stage) + hint + (' · ' + detail if detail else '')

def identity_fields(client):
    # The portal reads field 0 as u16, but config.h and bulk replies store u8.
    fields=[[n,key,typ,key,'number',[0,65535]] for n,key,typ in ((125,'fw_major','u8'),(126,'fw_minor','u8'),(127,'fw_patch','u8'),(0,'config_version','u8'))]
    values,missing=client.read_fields(fields)
    version=_ui_tr('미확인')
    if not any(key in missing for key in ('fw_major','fw_minor','fw_patch')):
        version='v'+'.'.join(str(values[k]) for k in ('fw_major','fw_minor','fw_patch'))
    # Firmware string includes fork/experimental versions; numeric fields may stay upstream.
    try:
        import re
        raw=client.metadata(5)
        text=raw[3:].split(b'\0',1)[0].decode('ascii').strip()
        if re.fullmatch(r'v?\d+(?:\.\d+){0,2}[A-Za-z0-9 ._+()/-]*',text):
            version=text if text.startswith('v') else 'v'+text
            from app_version import firmware_build
            build=firmware_build(raw)
            if build:version+=' ('+build+')'
    except (AttributeError,OSError,TimeoutError,UnicodeError):
        pass
    return version,values.get('config_version')

def snapshot(preferred,cancel=lambda:False,binding=None,deadline=None):
    import hid
    # Lock contention at launch is not time spent querying this device.
    rows=devices()
    if deadline is not None and time.monotonic()>=deadline:raise TimeoutError(_ui_tr('Studio 조회 대기 시간 초과'))
    identity=binding.snapshot() if binding is not None else None
    known=identity is not None and (identity.hid_path is not None or identity.serial or identity.container_id)
    target=binding.resolve_hid(rows) if known else resolve_hid(rows,path=preferred,allow_unique=preferred is None)
    if target is None and not known and preferred is None and rows:
        # Only select an unambiguous Studio interface. The normal version and
        # profile requests below must succeed before publishing its identity.
        candidates = []
        for row in rows:
            if cancel():raise RuntimeError(_ui_tr('Studio 작업 취소됨'))
            features = studio_features(row['path'])
            if features is None:
                return dict(rows=rows,choose=True)
            if {0x80, 0x81, 0x84} <= features:
                candidates.append(row)
        if len(candidates) != 1:return dict(rows=rows,choose=True)
        target = candidates[0]
    wait_deadline=min(time.monotonic()+3,deadline) if deadline is not None else time.monotonic()+3
    while not _DEVICE_LOCK.acquire(timeout=.1):
        if cancel():raise RuntimeError(_ui_tr('Studio 작업 취소됨'))
        if time.monotonic()>=wait_deadline:raise RuntimeError(_ui_tr('Studio 조회 대기 시간 초과 · 다른 작업이 끝난 뒤 새로 고침을 누르세요.'))
    device=None
    stage = 'Studio 장치 검색 완료 · 설정 HID 열기 실패'
    try:
        open_deadline=min(time.monotonic()+1.5,deadline) if deadline is not None else time.monotonic()+1.5
        original=target or {}
        original_path=original.get('path',preferred)
        serial=original.get('serial_number')
        container=original.get('container_id')
        open_error=None
        for delay in (0,.2,.4,.8):
            delay_end=min(time.monotonic()+delay,open_deadline)
            while time.monotonic()<delay_end and not cancel():
                time.sleep(min(.05,max(0,delay_end-time.monotonic())))
            if cancel():raise RuntimeError(_ui_tr('Studio 작업 취소됨'))
            if time.monotonic()>=open_deadline:break
            if delay:
                rows=devices(lock_held=True)
                # A mode change can replace the HID path while Windows is still enumerating it.
                target=(binding.resolve_hid(rows) if known and binding.snapshot()==identity
                        else resolve_hid(rows,original_path,serial,container,
                                         allow_unique=not known and original_path is None))
            if target is None:continue
            if original_path is None:
                original_path=target['path']
                serial=target.get('serial_number')
                container=target.get('container_id')
            device=hid.device()
            try:
                device.open_path(target['path'])
            except OSError as exc:
                open_error=exc
                device.close()
                device=None
            else:
                break
        if device is None:
            if open_error is not None:raise open_error
            if getattr(rows,'verification_pending',False):raise TimeoutError('Studio HID busy')
            return dict(rows=rows,choose=True)
        client=SettingsClient(device,cancel=cancel)
        client.deadline=min(time.monotonic()+8,deadline) if deadline is not None else time.monotonic()+8
        stage = '설정 HID 열기 완료 · 펌웨어 정보 조회 실패'
        version,cfg=identity_fields(client)
        stage = '펌웨어 정보 조회 완료 · 현재 프로필 조회 실패'
        before=client.profile(include_revision=True)
        stage = '현재 프로필 조회 완료 · 설정값 읽기 실패'
        values,unsupported=client.read_fields()
        stage = '설정값 읽기 완료 · 프로필 재확인 실패'
        after=client.profile(include_revision=True)
        if before!=after:raise RuntimeError(_ui_tr('조회 중 프로필이 변경되었습니다. 새로 고침을 누르세요.'))
        stage = '프로필 재확인 완료 · 장치 상태 조회 실패'
        profile=dict(after,auto_haptics_enable=values.get('auto_haptics_enable'),device_serial=target.get('serial_number'),device_row=target)
        profile.update({key:values[key] for key in ('mix_native_level','ah_dsp_source',
                                                   'auto_mute_mix','auto_mute_replace') if key in values})
        client.check_cancel()
        standby=None
        if client.deadline-time.monotonic()>=1:
            try:standby=client.standby_mode()
            except (OSError,ValueError,TimeoutError):pass
        dock=None
        if client.deadline-time.monotonic()>=1:
            try:dock=client.dock_disconnect()
            except (OSError,ValueError,TimeoutError,AttributeError):pass
        usb_serial=None
        if client.deadline-time.monotonic()>=1:
            try:usb_serial=client.usb_serial_hidden()
            except (OSError,ValueError,TimeoutError,AttributeError):pass
        if client.deadline-time.monotonic()>=.5:
            profile['controller_ready']=client.controller_ready()
        return dict(rows=rows,usb_serial=usb_serial,dock=dock,path=target['path'],standby=standby,values=values,unsupported=unsupported,profile=profile,version=version,cfg=cfg)
    except (OSError, RuntimeError, ValueError) as exc:
        if not cancel():
            exc.studio_snapshot_stage = stage
        raise
    finally:
        try:
            if device is not None:device.close()
        finally:_DEVICE_LOCK.release()

def device_labels(rows,path,profile):
    result=[]
    for i,row in enumerate(rows):
        label=(row.get('product_string') or ('Studio XInput' if row.get('vendor_id')==0x1209 else 'DualSense'))+f' · {i+1:02d}'
        result.append(label)
    return result
