"""Validated Studio settings wire protocol. All caller transactions share _DEVICE_LOCK."""
from studio_i18n import text as _ui_tr
import math
import struct
import secrets
import time
from studio_slots import StudioClient
from studio_fields import FIELDS
from studio_scope import EDITABLE,CONSTRUCTION,LIGHTBAR_FIELDS,RUMBLE_FIELDS,USB_MODE_FIELDS,RUMBLE_MODE_FIELDS,EDGE_SERIAL_FIELDS,OPTIONAL_FIELDS,TOUCH_MOUSE_FIELDS

FORMATS={'u8':'B','u16':'H','u32':'I','f32':'f'}
ENUM_FIELDS={'usb_gamepad_mode','controller_mode','polling_rate_mode','audio_buffer_length','disable_mic','disable_speaker','enable_wake'}
class PartialApplyError(RuntimeError):pass
class ProfileSaveConflict(RuntimeError):pass


def field_matches(key, actual, expected):
    if actual is None:return False
    if FIELDS[key][2] == 'f32':
        return math.isclose(actual, expected, rel_tol=1e-5, abs_tol=1e-5)
    return actual == expected


RUNTIME_AUDIO_FIELDS = frozenset(('speaker_volume','headset_volume','speaker_gain'))


def baseline_matches(baseline, current, changes, previous=None, token=None):
    from studio_slots import checksum_only_change
    differing = {k for k,v in baseline.items() if current.get(k)!=v}
    if previous is not None and token!=previous:
        if not differing or not checksum_only_change(previous,token):
            return False
    if not differing:
        return True
    protected = set(changes)
    volumes = {'speaker_volume','headset_volume'}
    if ('sync_spk_headset_volume' in changes or
            baseline.get('sync_spk_headset_volume') and protected & volumes):
        protected.update(volumes)
    return differing <= RUNTIME_AUDIO_FIELDS - protected and differing <= current.keys()


def require_catalog(profile, revision):
    if revision is not None and (profile or {}).get('catalog_revision') != revision:
        raise ProfileSaveConflict(_ui_tr('슬롯이 변경되었습니다. 목록을 새로 고침하세요.'))


def checked_save_profile(client, profile, expected):
    """Bind a complete readback to the exact revision the firmware may save."""
    if getattr(client, 'guarded_profile_save', False) is not True:
        return None
    if not profile.get('config_token'):
        raise RuntimeError(_ui_tr('저장할 프로필의 설정 버전을 확인하지 못했습니다.'))
    actual, missing = client.read_fields([FIELDS[key] for key in expected])
    if missing or any(not field_matches(key, actual.get(key), value)
                      for key, value in expected.items()) or client.profile(include_revision=True) != profile:
        raise RuntimeError(_ui_tr('저장 전에 설정이 바뀌었습니다. 다시 읽어 주세요.'))
    return profile


def profile_save_guard(profile):
    if profile is None:
        return b''
    token = bytes.fromhex(profile['config_token'])
    index = profile.get('index')
    if index is None:
        index = 0xff
    if len(token) != 8 or index not in (*range(32), 0xff):
        raise ValueError('Invalid Studio profile guard')
    return b'S1' + bytes([index]) + token


def write_profile_fields(client, values, baseline, profile, **kwargs):
    if profile and profile.get('guarded_bulk'):
        kwargs['expected_profile']=profile
    return client.write_fields(values,baseline,**kwargs)


class USBModeUnsupported(ValueError):pass
class RumbleModeUnsupported(ValueError):pass
class EdgeSerialUnsupported(ValueError):pass
class TouchMouseUnsupported(ValueError):pass
class HapticHighpassUnsupported(ValueError):pass
class GyroButtonsUnsupported(ValueError):pass

EDGE_SERIAL_STORAGE_FIELD=[0xC8,*FIELDS['disable_usb_sn'][1:]]

class PolicySaveError(ValueError):
    def __init__(self, message, current):
        super().__init__(message)
        self.current = current

def encode(field,value):
    _,key,typ,_,kind,*opts=field
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):raise ValueError(key+_ui_tr(': 숫자가 아닙니다.'))
    if typ!='f32' and int(value)!=value:raise ValueError(key+_ui_tr(': 정수만 입력하세요.'))
    if kind=='number' and not opts[0][0]<=value<=opts[0][1]:raise ValueError(key+_ui_tr(': 허용 범위를 벗어났습니다.'))
    if kind=='bool' and value not in (0,1):raise ValueError(key+_ui_tr(': 0 또는 1이어야 합니다.'))
    if key=='lightbar_rgb' and not 0<=value<=0xffffff:raise ValueError(_ui_tr('RGB 색상은 0x000000~0xFFFFFF 범위여야 합니다.'))
    if kind=='bits' and not 0<=value<(1<<len(opts[0])):raise ValueError(key+_ui_tr(': 잘못된 비트 값입니다.'))
    if kind=='select':
        choices=opts[0];keys=[int(k) for k in choices] if isinstance(choices,dict) else [v[0] for v in choices]
        if value not in keys:raise ValueError(key+_ui_tr(': 지원하지 않는 선택값입니다.'))
    try:return struct.pack('<'+FORMATS[typ],float(value) if typ=='f32' else int(value))
    except (struct.error,OverflowError) as exc:raise ValueError(key+_ui_tr(': 자료형 범위 오류')) from exc

def decode(field,data,*,raw_slot=False):
    fmt='<'+FORMATS[field[2]]
    if len(data)!=struct.calcsize(fmt):raise ValueError(_ui_tr('Studio 응답 자료형 길이 불일치'))
    value=struct.unpack(fmt,data)[0]
    if not raw_slot and not math.isfinite(value):raise ValueError(_ui_tr('Studio 응답에 유한하지 않은 값'))
    if raw_slot and field[1]=='usb_gamepad_mode' and value==255:return 0
    return value

def validate_changes(values,changes,*,profile_snapshot=False):
    for key,value in changes.items():
        if key not in FIELDS:raise ValueError(_ui_tr('지원하지 않는 설정: ')+key)
        encode(FIELDS[key],value)
    merged=dict(values,**changes)
    if merged.get('gyro_mode')==8 and 'gyro_buttons' not in merged:
        raise GyroButtonsUnsupported(_ui_tr('다중 버튼을 지원하는 펌웨어가 필요합니다.'))
    if (not profile_snapshot and any(k in changes and changes[k]!=values.get(k)
                                     for k in ('auto_haptics_enable','mix_native_level','ah_dsp_source'))
            and merged.get('auto_haptics_enable')==1 and merged.get('mix_native_level',0)>0
            and merged.get('ah_dsp_source')==1):
        raise ValueError(_ui_tr('네이티브 햅틱을 혼합하려면 햅틱 입력 채널을 앞 채널(Front)로 선택하세요.'))
    split=merged.get('ah_xover_hz',0)
    cutoff=merged.get('auto_haptics_lowpass_hz')
    split_edited=any(key in changes and changes[key]!=values.get(key)
                     for key in ('ah_xover_hz','auto_haptics_lowpass_hz'))
    if split and split_edited and (split<30 or (not profile_snapshot and cutoff is not None and split>=cutoff)):
        raise ValueError(_ui_tr('주파수 분리 기준은 30Hz 이상이며 저역 통과 기준보다 낮아야 합니다.'))
    return merged

def needs_reconnect(before,after,macros=None):
    if any(before.get(k)!=after.get(k) for k in ENUM_FIELDS if k in after and k in before):return True
    for key in ('gyro_output','stick_mouse','touch_mouse'):
        if bool(before.get(key,0))!=bool(after.get(key,0)):return True
    old_mask=before.get('macro_disable',0xffffffff)
    new_mask=after.get('macro_disable',0xffffffff)
    if old_mask==new_mask:return False
    # Older firmware exposes a keyboard for any enabled macro.
    if (old_mask==0xffffffff)!=(new_mask==0xffffffff):return True
    if not macros or len(macros)!=32:return True

    def interfaces(values,mask):
        keys=mouse=False
        for index,record in macros.items():
            if mask & (1<<int(index)):continue
            output=record[17]
            mouse |= 11<=output<=15
            keys |= output==0 and any(record[:5]) and any(record[7:11])
        mouse |= any(values.get(key,0) for key in ('gyro_output','stick_mouse','touch_mouse'))
        keyboard=mouse or keys or bool(values.get('enable_wake') or values.get('ps_shortcut_enabled'))
        return keyboard,mouse

    return interfaces(before,old_mask)!=interfaces(after,new_mask)

class SettingsClient(StudioClient):
    def __init__(self,device,sleep=time.sleep,cancel=lambda:False):
        super().__init__(device,sleep);self.cancel=cancel;self.bulk=None;self.deadline=None
        self.lightbar_supported=None;self._lightbar_values={}
        self._write_tags_confirmed=False
        self.guarded_profile_save=False
        self._macro_pause_owner=None
        self._macro_pause_refresh_at=0
    def check_cancel(self):
        if self.cancel():raise RuntimeError(_ui_tr('Studio 작업 취소됨'))
        if self.deadline is not None and time.monotonic()>=self.deadline:raise RuntimeError(_ui_tr('Studio 조회 제한 시간 초과 · 다른 설정창의 조회를 중지한 뒤 새로 고침을 누르세요.'))
    def command(self,command,payload=b'',report=0x81,echo=b'',echo_offset=3,*,accept=None,attempts=12):
        self.check_cancel()
        if command!=0x23 and self._macro_pause_owner and time.monotonic()>=self._macro_pause_refresh_at:
            self._macro_pause_exchange(2)
            self.check_cancel()
        if len(payload)>61:raise ValueError(_ui_tr('Studio 명령 길이 초과'))
        packet=bytes([0x80,0x66,command])+bytes(payload)
        if self.device.send_feature_report(packet.ljust(64,b'\0'))!=64:raise OSError(_ui_tr('Studio 명령 전송 실패'))
        mismatched=False
        for attempt in range(attempts):
            self.check_cancel()
            # Retry only idempotent reads; never repeat settings/flash writes.
            retry = attempt==6 and command in (4,12,13,23,0x29)
            if retry:
                if self.device.send_feature_report(packet.ljust(64,b'\0'))!=64:raise OSError(_ui_tr('Studio 재조회 전송 실패'))
            if report!=0x81 or (attempt and not retry):
                self.sleep(.06)
                self.check_cancel()
            try:raw=bytes(self.device.get_feature_report(report,64))
            except OSError:continue
            if len(raw)<5 or raw[:3]!=bytes([report,0x66,command]):
                if len(raw)>=3 and raw[:2]==bytes([report,0x66]):mismatched=True
                continue
            body=raw[1:]
            if body[2]==0xfe:continue
            # A negative bulk reply echoes only the successfully read prefix,
            # not the requested count. Waiting for a success echo here turns
            # each unsupported field into a timeout (and an unnecessary retry).
            # Accept failure only as failure; callers still validate any data.
            if command==12 and body[2]==1:return body
            if command==4 and body[2:5]==b'\xff'+bytes(payload)+b'\x01':return body
            if echo and body[echo_offset:echo_offset+len(echo)]!=echo:mismatched=True;continue
            if accept is not None and not accept(body):continue
            return body
        raise TimeoutError(_ui_tr('Studio 응답 충돌 또는 지연 · 브라우저 웹 설정의 장치 연결을 해제한 뒤 새로 고침하세요.') if mismatched else _ui_tr('Studio 응답 대기 시간 초과'))

    def conditional_studio_route_write(self, operation, token, observed, target):
        try:
            revision = bytes.fromhex(token)
            current = bytes(observed)
            proposed = bytes(target)
        except (ValueError, TypeError) as exc:
            raise ValueError('Invalid conditional Studio route request.') from exc
        if (operation not in (1, 2) or len(revision) != 8 or len(current) != 3 or len(proposed) != 3
                or any(value > bound for route in (current, proposed)
                       for value, bound in zip(route, (2, 1, 1)))):
            raise ValueError('Invalid conditional Studio route request.')

        return self._conditional_settings_write(0x25, operation, revision + current + proposed)

    def conditional_studio_intensity_write(self, operation, token, observed, target):
        try:
            revision = bytes.fromhex(token)
        except (ValueError, TypeError) as exc:
            raise ValueError('Invalid conditional Studio intensity request.') from exc
        if (operation not in (1, 2) or len(revision) != 8
                or any(type(value) is not int or not 0 <= value <= 200 for value in (observed, target))
                or observed == target or (operation == 1 and target >= observed)):
            raise ValueError('Invalid conditional Studio intensity request.')
        return self._conditional_settings_write(0x26, operation, revision + bytes((observed, target)))

    def _conditional_settings_write(self, command, operation, data):
        echo = bytes((1, operation)) + secrets.token_bytes(4)
        try:
            reply = self.command(command, echo + data, report=0x84,
                                 echo=echo, attempts=6)
        except (OSError, TimeoutError, RuntimeError) as exc:
            raise PartialApplyError('Studio write status is unknown. Refresh the profile before retrying.') from exc
        if len(reply) != 63 or reply[:2] != bytes((0x66, command)) or reply[3:9] != echo:
            raise PartialApplyError('Studio write acknowledgement is invalid. Refresh the profile.')
        if reply[2] == 1:
            raise ValueError('Studio refused the write. Check the current profile and stop audio.')
        if reply[2] != 0:
            raise PartialApplyError('Studio write status is unknown. Refresh the profile.')
        return reply[9:17].hex()

    def rear_lease_exchange(self, operation, snapshot, *, attempt=0, sequence=0):
        """Return the granted attempt and a conservative host-side deadline."""
        if operation not in (1, 2, 3) or 'rear_link_epoch' not in snapshot:
            raise ValueError('Unsupported rear-control lease operation.')
        if ((operation == 1 and (attempt or sequence or not snapshot.get('known')
                                or snapshot.get('active') or not snapshot.get('local_discard_complete')))
                or (operation != 1 and (not attempt or not snapshot.get('known') or not snapshot.get('active')))
                or (operation == 2 and sequence)):
            raise ValueError('Rear-control lease request does not match the USB state.')

        echo = bytes((1, operation)) + secrets.token_bytes(4)
        payload = echo + struct.pack('<5I', attempt, snapshot['config_revision'],
                                     snapshot['rear_link_epoch'], snapshot['generation'], sequence)
        deadline = time.monotonic() + (2.0 if operation == 1 else 1.0)
        reply = self.command(0x24, payload, report=0x84, echo=echo, attempts=6)
        if len(reply) != 63 or reply[:9] != b'\x66\x24\x00' + echo:
            raise RuntimeError('Rear-control lease was not acknowledged.')
        granted, = struct.unpack_from('<I', reply, 9)
        if not granted or (operation != 1 and granted != attempt) or time.monotonic() >= deadline:
            raise RuntimeError('Rear-control lease acknowledgement is stale or invalid.')
        return granted, deadline

    def _macro_pause_exchange(self,operation):
        started=time.monotonic()
        payload=bytes((1,operation))+self._macro_pause_owner+secrets.token_bytes(4)
        try:
            reply=self.command(0x23,payload,0x84,echo=payload)
        except (OSError,TimeoutError) as exc:
            if operation==1:
                raise RuntimeError(_ui_tr('매크로 자동 재개 기능을 확인하지 못했습니다. 연결과 펌웨어를 확인하세요.')) from exc
            raise RuntimeError(_ui_tr('매크로 일시 정지 상태를 확인할 수 없습니다.')) from exc
        if reply[2]!=0 or (operation!=3 and time.monotonic()-started>=30):
            raise RuntimeError(_ui_tr('매크로 일시 정지 상태를 확인할 수 없습니다.'))
        self._macro_pause_refresh_at=started+5

    def start_macro_pause(self):
        if self._macro_pause_owner:
            raise RuntimeError(_ui_tr('매크로 일시 정지 상태를 확인할 수 없습니다.'))
        self._macro_pause_owner=(secrets.randbelow(0xffffffff)+1).to_bytes(4,'little')
        self._macro_pause_exchange(1)

    def end_macro_pause(self):
        if not self._macro_pause_owner:return
        try:self._macro_pause_exchange(3)
        finally:self._macro_pause_owner=None

    def require_write_tags(self):
        if self._write_tags_confirmed:return
        tag=(secrets.randbelow(0xffffffff)+1).to_bytes(4,'little')
        try:
            reply=self.command(0x22,bytes(57)+tag,0x84,echo=tag,echo_offset=59,attempts=3,
                               accept=lambda r:r[2:4]==b'\x00\x01')
        except (OSError,TimeoutError) as exc:
            raise RuntimeError(_ui_tr('Pico 저장 확인 기능을 확인하지 못했습니다. 연결을 확인하고 이 앱과 함께 제공되는 펌웨어를 사용하세요.')) from exc
        self._write_tags_confirmed=True
        self._preserve_active_slot=bool(len(reply)>4 and reply[4]&1)
        self.guarded_profile_save=bool(len(reply)>4 and reply[4]&2)
        self.slot_delete_supported=bool(len(reply)>4 and reply[4]&4)
        self.catalog_guard_supported=bool(len(reply)>4 and reply[4]&8)

    def delete_slot(self, slot):
        self.require_write_tags()
        if not self.slot_delete_supported:
            raise RuntimeError(_ui_tr('슬롯을 삭제하려면 Pico 펌웨어를 업데이트하세요.'))
        revision, rows = self.catalog_page(slot.index)
        if revision != slot.catalog_revision or rows[0] != slot or slot.state != 'saved':
            raise RuntimeError(_ui_tr('슬롯이 변경되었습니다. 목록을 새로 고침하세요.'))
        reply = self._tagged_write(0x28, bytes((slot.index,)) + slot.catalog_revision.to_bytes(4, 'little'),
                                   accept=lambda r: r[3] == slot.index)
        if reply[2] != 0 or self.info(slot.index).state != 'empty':
            raise RuntimeError(_ui_tr('슬롯 삭제를 확인하지 못했습니다. 목록을 새로 고침하세요.'))

    def require_background_slot_save(self):
        self.require_write_tags()
        if not getattr(self,'_preserve_active_slot',False):
            raise RuntimeError(_ui_tr('활성 프로필을 유지하며 슬롯을 복원하려면 Pico 펌웨어를 업데이트하세요.'))

    def _tagged_write(self,command,payload=b'',*,accept=None):
        self.require_write_tags()
        tag=(secrets.randbelow(0xffffffff)+1).to_bytes(4,'little')
        return self.command(command,payload.ljust(57,b'\0')+tag,0x84,echo=tag,echo_offset=59,
                            attempts=40,accept=accept)

    def usb_serial_hidden(self, mode=None):
        return self.standby_mode(mode, command=0x21)

    def controller_ready(self):
        # Optional diagnostic evidence, separate from profile and audio output.
        from device_diagnostics import decode_status,tagged_command
        try:
            state=decode_status(tagged_command(self,0x1e,0))
            if state['ready'] and not state['connected']:return None
            return state['ready']
        except (OSError,ValueError,RuntimeError):
            if self.cancel():raise
            return None

    def dock_disconnect(self, mode=None):
        return self.standby_mode(mode, command=0x1d)

    def standby_mode(self, mode=None, *, command=0x1c):
        """Read or persist the device-wide policy, independently of profiles."""
        if mode not in (None, 0, 1):
            raise ValueError('Invalid standby mode')
        if mode is None:
            reply=self.command(command,b'\x00',0x84,attempts=3)
        else:
            reply=self._tagged_write(command,bytes([1,mode]),
                                     accept=lambda r:r[3]==1 and r[2] in (0,2) and r[4] in (0,1))
        if len(reply) < 5 or reply[3] != 1 or reply[4] not in (0, 1):
            raise ValueError(_ui_tr('USB 시리얼 설정 응답 오류') if command==0x21 else _ui_tr('충전독 정책 응답 오류') if command==0x1d else _ui_tr('Pico 절전 정책 응답 오류'))
        if reply[2] == 2:
            message=(_ui_tr('USB 시리얼 설정 저장 실패') if command==0x21 else _ui_tr('충전독 정책 저장 실패') if command==0x1d else _ui_tr('Pico 절전 정책 저장 실패'))
            raise PolicySaveError(message+_ui_tr(' · 다른 앱의 Pico 오디오 출력을 중지한 뒤 다시 시도하세요. 듀얼센스가 Windows 기본 출력 장치라면 PC 스피커 등 다른 장치로 변경하세요. 오디오 사용 중에는 저장이 제한될 수 있습니다.'),reply[4])
        if reply[2] != 0 or (mode is not None and reply[4] != mode):
            raise ValueError(_ui_tr('USB 시리얼 설정 응답 오류') if command==0x21 else _ui_tr('충전독 정책 응답 오류') if command==0x1d else _ui_tr('Pico 절전 정책 응답 오류'))
        return reply[4]

    def read_lightbar(self,refresh=False):
        if self.lightbar_supported is not None and not refresh:return dict(self._lightbar_values)
        self._lightbar_values=self._read_optional_pair('lightbar_fixed','lightbar_rgb')
        self.lightbar_supported=bool(self._lightbar_values)
        return dict(self._lightbar_values)
    def read_rumble(self,refresh=False):
        cached=getattr(self,'_rumble_values',None)
        if cached is not None and not refresh:return dict(cached)
        self._rumble_values=self._read_optional_pair('rumble_gain','rumble_release')
        return dict(self._rumble_values)

    def _read_optional_pair(self,first,second):
        fields=(FIELDS[first],FIELDS[second])
        ids=bytes(field[0] for field in fields)
        reply=self.command(12,b'\x02'+ids,echo=b'\x02'+ids[:1])
        error=_ui_tr('Studio 필드 응답 불일치')
        if len(reply)<4 or reply[2:4] not in (b'\x00\x02',b'\x01\x00',b'\x01\x01'):
            raise ValueError(error)
        count=reply[3];offset=4;values={}
        for field in fields[:count]:
            fid,key,typ,*_=field
            size=struct.calcsize('<'+FORMATS[typ])
            if reply[offset:offset+2]!=bytes([fid,size]):
                raise ValueError(error)
            offset+=2
            value=decode(field,reply[offset:offset+size])
            encode(field,value)
            values[key]=value
            offset+=size
        self.bulk=True
        return values if count==2 else {}
    def read_stored_slot(self, slot, fields):
        fields = list(fields)
        if any(field[1] not in EDITABLE for field in fields):
            raise ValueError(_ui_tr('제외된 설정은 읽지 않습니다.'))
        values = {}
        # Eight entries of at most six bytes each fit before the reply tag.
        for start in range(0, len(fields), 8):
            group = fields[start:start + 8]
            tag = secrets.token_bytes(4)
            payload = bytes((slot.index, len(group), *(f[0] for f in group)))
            reply = self.command(0x29, payload.ljust(57, b'\0') + tag, 0x84,
                                 echo=tag, echo_offset=59, accept=lambda r: r[3] == slot.index)
            if len(reply) != 63 or reply[2] != 0 or reply[4] != len(group):
                raise ValueError(_ui_tr('Studio 필드 묶음 불일치'))
            if int.from_bytes(reply[5:9], 'little') != slot.catalog_revision:
                raise ValueError(_ui_tr('백업 중 슬롯 목록이 변경되었습니다.'))
            offset = 9
            for field in group:
                size = struct.calcsize('<' + FORMATS[field[2]])
                if reply[offset:offset + 2] != bytes((field[0], size)):
                    raise ValueError(_ui_tr('Studio 필드 묶음 불일치'))
                offset += 2
                values[field[1]] = decode(field, reply[offset:offset + size], raw_slot=True)
                offset += size
        return values

    def read_one(self,field,slot=None):
        if field[1] in FIELDS and field[1] not in EDITABLE:raise ValueError(_ui_tr('제외된 설정은 읽지 않습니다.'))
        if field[1] in LIGHTBAR_FIELDS:
            values=self.read_lightbar(refresh=slot is None)
            if not values:raise ValueError(_ui_tr('라이트바 색상 고정 미지원 · 펌웨어 업데이트가 필요합니다.'))
            if slot is None:return values[field[1]]
        if field[1] in RUMBLE_FIELDS:
            values=self.read_rumble(refresh=slot is None)
            if not values:raise ValueError(_ui_tr('일반 진동 조절 미지원 · 펌웨어 확인 필요'))
            if slot is None:return values[field[1]]
        fid=field[0]
        if field[1] in (USB_MODE_FIELDS | RUMBLE_MODE_FIELDS | EDGE_SERIAL_FIELDS) and slot is None:
            if field[1] in EDGE_SERIAL_FIELDS:
                reply=self.command(12,bytes([1,fid]),echo=bytes([1,fid]),attempts=3)
                if reply[2:4]==b'\x01\x00':
                    raise EdgeSerialUnsupported(_ui_tr('USB 시리얼 숨기기'))
                if len(reply)<7 or reply[2:6]!=bytes([0,1,fid,1]) or reply[6]>1:
                    raise ValueError(_ui_tr('Studio 필드 응답 불일치'))
                self.bulk=True
                return reply[6]
            rumble_mode = field[1] in RUMBLE_MODE_FIELDS
            error = _ui_tr('일반 진동 모드 지원을 확인하지 못했습니다.') if rumble_mode else _ui_tr('XBOX 모드 지원을 확인하지 못했습니다.')
            reply=self.command(12,bytes([1,fid]),echo=bytes([1,fid]))
            if reply[2:4]==b'\x01\x00':
                raise (RumbleModeUnsupported if rumble_mode else USBModeUnsupported)(error)
            if len(reply)<7 or reply[2:6]!=bytes([0,1,fid,1]) or reply[6] > (2 if rumble_mode else 1):
                raise ValueError(error)
            self.bulk=True
            return reply[6]
        if slot is not None:
            r=self.command(13,bytes([slot,fid]),0x84,bytes([slot,fid]))
            if r[2]!=0:raise ValueError(_ui_tr('슬롯 설정 읽기 미지원'))
            return decode(field,r[5:5+struct.calcsize('<'+FORMATS[field[2]])],raw_slot=True)
        # Successful command 4 replies use the field ID in place of a status byte.
        unsupported=TouchMouseUnsupported if field[1] in TOUCH_MOUSE_FIELDS else ValueError
        if field[1] in ('ah_highpass','gyro_buttons'):
            unsupported=HapticHighpassUnsupported if field[1]=='ah_highpass' else GyroButtonsUnsupported
            r=self.command(4,bytes([fid]),accept=lambda reply:
                len(reply)>=5 and (reply[2]==fid or reply[2:5]==bytes([0xff,fid,1])))
        else:
            r=self.command(4,bytes([fid]),echo=bytes([fid]),echo_offset=2)
        if r[2]==0xff:raise unsupported(_ui_tr('Studio 필드 읽기 미지원'))
        size=struct.calcsize('<'+FORMATS[field[2]])
        data=r[3:3+size]
        if self.bulk is not False and data==bytes(size):
            try:
                reply=self.command(12,bytes([1,fid]),echo=bytes([1,fid]),attempts=3)
            except (OSError,TimeoutError):
                if self.bulk is True:raise
                return decode(field,data)
            self.bulk=True
            if reply[2:4]==b'\x01\x00':raise unsupported(_ui_tr('Studio 필드 읽기 미지원'))
            if reply[2:6]!=bytes([0,1,fid,size]):raise ValueError(_ui_tr('Studio 필드 응답 불일치'))
            data=reply[6:6+size]
        return decode(field,data)
    def read_fields(self,fields=None):
        fields=list(EDITABLE.values() if fields is None else fields)
        if any(f[1] in FIELDS and f[1] not in EDITABLE for f in fields):raise ValueError(_ui_tr('공사 중 또는 제외된 설정은 읽지 않습니다.'))
        out={};unsupported=[]
        optional=[f for f in fields if f[1] in LIGHTBAR_FIELDS]
        rumble=[f for f in fields if f[1] in RUMBLE_FIELDS]
        modes=[f for f in fields if f[1] in (USB_MODE_FIELDS | RUMBLE_MODE_FIELDS | EDGE_SERIAL_FIELDS | {'ah_highpass','gyro_buttons'})]
        fields=[f for f in fields if f[1] not in OPTIONAL_FIELDS]
        for f in modes:
            try:out[f[1]]=self.read_one(f)
            except (OSError,ValueError,TimeoutError):unsupported.append(f[1])
        for group,probe in ((rumble,self.read_rumble),(optional,self.read_lightbar)):
            if not group:continue
            try:values=probe(refresh=True)
            except (OSError,ValueError):values={}
            for f in group:
                if f[1] in values:out[f[1]]=values[f[1]]
                else:unsupported.append(f[1])
        for start in range(0,len(fields),12):
            group=fields[start:start+12];got={}
            if self.bulk is not False:
                try:
                    r=self.command(12,bytes([len(group),*[f[0] for f in group]]),echo=bytes([len(group),group[0][0]]))
                    count=r[3] if len(r)>3 else -1
                    if r[2] not in (0,1) or not 0<=count<=len(group) or r[2]==0 and count!=len(group) or r[2]==1 and count==len(group):
                        raise ValueError(_ui_tr('묶음 읽기 개수 불일치'))
                    off=4
                    for f in group[:count]:
                        if off+2>len(r):raise ValueError(_ui_tr('잘린 Studio 응답'))
                        fid,size=r[off:off+2];off+=2
                        if fid!=f[0] or off+size>len(r):raise ValueError(_ui_tr('Studio 필드 묶음 불일치'))
                        got[f[1]]=decode(f,r[off:off+size]);off+=size
                    # One unsupported field must not disable bulk reads for
                    # every later group. Retain a validated partial prefix.
                    self.bulk=True
                except (OSError,ValueError,TimeoutError):
                    if self.bulk is not True:self.bulk=False
                    got={}
            if len(got)!=len(group):
                for f in group:
                    if f[1] in got:continue
                    try:got[f[1]]=self.read_one(f)
                    except (OSError,ValueError,TimeoutError):unsupported.append(f[1])
            out.update(got)
        if not out and fields:raise RuntimeError(_ui_tr('Studio 설정을 읽지 못했습니다. 연결을 확인하고 새로 고침을 누르세요.'))
        return out,unsupported
    def _confirm_lost_bulk_ack(self, slot, revision, group, values):
        self.check_cancel()
        state=self.profile(include_revision=True)
        token=profile_save_guard(state)
        if (not state.get('guarded_bulk') or token[2]!=slot or
                int.from_bytes(token[3:7],'little') != ((revision+1)&0xffffffff)):
            return None
        checked,missing=self.read_fields([field for field,_ in group])
        if missing or not all(field_matches(f[1],checked.get(f[1]),values[f[1]]) for f,_ in group):
            return None
        return checked if profile_save_guard(self.profile(include_revision=True))==token else None

    def write_fields(self,values,baseline,*,profile_snapshot=False,expected_profile=None):
        values={k:v for k,v in values.items() if k!='disable_usb_sn'}
        if any(k not in EDITABLE for k in values):raise ValueError(_ui_tr('공사 중 또는 제외된 설정은 쓰지 않습니다.'))
        validate_changes(baseline,values,profile_snapshot=profile_snapshot)
        if 'gyro_buttons' in values or values.get('gyro_mode')==8:
            self.read_one(FIELDS['gyro_buttons'])
        serial_field=EDGE_SERIAL_STORAGE_FIELD if profile_snapshot else FIELDS['disable_usb_sn']
        for key in (USB_MODE_FIELDS | RUMBLE_MODE_FIELDS | EDGE_SERIAL_FIELDS).intersection(values):
            self.read_one(serial_field if key in EDGE_SERIAL_FIELDS else FIELDS[key])
        if RUMBLE_FIELDS.intersection(values):
            if not self.read_rumble():raise ValueError(_ui_tr('일반 진동 조절 미지원 · 새로 고침과 펌웨어 확인이 필요합니다.'))
            self.bulk=True
        if LIGHTBAR_FIELDS.intersection(values):
            if not self.read_lightbar():raise ValueError(_ui_tr('라이트바 색상 고정 미지원 · 새로 고침과 펌웨어 확인이 필요합니다.'))
            self.bulk=True
            # Set RGB/off ownership before enabling; bulk application is not rollback-safe.
            order={'lightbar_rgb':0,'lightbar_off':1,'lightbar_fixed':2}
            values=dict(sorted(values.items(),key=lambda item:order.get(item[0],3)))
        # Probe the read side before choosing the write protocol.
        if self.bulk is None and values:self.read_fields([FIELDS[next(iter(values))]])
        entries=[(serial_field if k in EDGE_SERIAL_FIELDS else FIELDS[k],encode(FIELDS[k],v))
                 for k,v in values.items()]
        guard=profile_save_guard(expected_profile)
        if guard and entries and not self.bulk:
            raise PartialApplyError(_ui_tr('외부에서 설정이 변경되었습니다. 다시 읽어 주세요.'))
        limit=56 if guard else 58
        groups=[];chunk=[];size=1
        for field,data in entries:
            if size+2+len(data)>limit:groups.append(chunk);chunk=[];size=1
            chunk.append((field,data));size+=2+len(data)
        if chunk:groups.append(chunk)
        try:
            for number,group in enumerate(groups):
                if self.bulk:
                    header=bytes([len(group)])
                    if guard:
                        revision=(int.from_bytes(guard[3:7],'little')+number)&0xffffffff
                        header=bytes([0x80|len(group),guard[2]])+revision.to_bytes(4,'little')
                    payload=header+b''.join(bytes([f[0],len(data)])+data for f,data in group)
                    try:
                        r=self.command(11,payload)
                    except TimeoutError:
                        # A lost acknowledgement never authorizes a second write.
                        if not guard:
                            raise
                        verified=self._confirm_lost_bulk_ack(guard[2],revision,group,values)
                        if verified is None:
                            raise
                        if len(groups)==1:
                            return verified
                        continue
                    if guard and r[2]==3:
                        raise PartialApplyError(_ui_tr('외부에서 설정이 변경되었습니다. 다시 읽어 주세요.'))
                    if r[2]!=0 or r[3]!=len(group):raise PartialApplyError(_ui_tr('일부 설정만 적용되었을 수 있습니다. 다시 읽어 확인하세요.'))
                else:
                    for f,data in group:
                        r=self.command(1,bytes([f[0]])+data)
                        if r[2]!=0:raise PartialApplyError(_ui_tr('설정 적용 응답 오류'))
            checked,missing=self.read_fields([f for f,_ in entries]) if entries else ({},[])
            for key,value in values.items():
                actual=checked.get(key)
                matches=field_matches(key,actual,value)
                if not matches:raise PartialApplyError(_ui_tr('장치가 값을 보정했거나 적용 결과가 다릅니다: ')+key)
            return checked
        except Exception as exc:
            raise PartialApplyError(str(exc)+_ui_tr(' · 적용 상태를 다시 읽어 확인하세요.')) from exc
    def save_flash(self, *, expected_profile=None):
        if self.cancel():raise RuntimeError(_ui_tr('Studio 저장 취소됨'))
        if expected_profile is not None:
            self.require_write_tags()
            if not self.guarded_profile_save:raise RuntimeError(_ui_tr('저장할 프로필의 설정 버전을 확인하지 못했습니다.'))
        tag=(secrets.randbelow(0xffffffff)+1).to_bytes(4,'little')
        try:
            reply=self.command(2,tag+profile_save_guard(expected_profile),0x84,echo=tag,echo_offset=4,attempts=40,
                accept=lambda r:len(r)>=8 and r[3]==1 and r[2] in (0,2,3))
        except TimeoutError as exc:
            raise TimeoutError(_ui_tr('Pico 저장 응답 미확인 · 구형 펌웨어는 저장 확인 미지원 · 다른 설정창을 닫고 상태를 확인하세요.')) from exc
        if reply[2]==3:raise ProfileSaveConflict(_ui_tr('저장 전에 설정이 바뀌었습니다. 다시 읽어 주세요.'))
        if reply[2]==2:raise RuntimeError(_ui_tr('Pico 설정 저장 실패 · 연결과 저장 상태를 확인하세요.'))
        return True

    def reconnect_usb(self):
        if self.cancel():raise RuntimeError(_ui_tr('Studio 재연결 취소됨'))
        return super().reconnect_usb()
    def save_slot(self,index,name,*,preserve_active=False,expected_profile=None):
        if not 0<=index<32:raise ValueError(_ui_tr('슬롯 범위 오류'))
        raw=name.encode('utf-8')
        if len(raw)>16:raise ValueError(_ui_tr('프로필 이름은 UTF-8 16바이트 이내로 입력하세요.'))
        if preserve_active:self.require_background_slot_save()
        if expected_profile is not None:
            self.require_write_tags()
            if not self.guarded_profile_save:raise RuntimeError(_ui_tr('저장할 프로필의 설정 버전을 확인하지 못했습니다.'))
        guard=profile_save_guard(expected_profile)
        revision=(expected_profile or {}).get('catalog_revision')
        if revision is not None:
            if getattr(self,'catalog_guard_supported',False):
                guard+=b'C1'+revision.to_bytes(4,'little')
            else:
                require_catalog(self.profile(include_revision=True),revision)
        elif getattr(self,'catalog_guard_supported',False):
            raise ProfileSaveConflict(_ui_tr('슬롯이 변경되었습니다. 목록을 새로 고침하세요.'))
        payload=bytes([index])+(raw.ljust(16,b'\0')+bytes([preserve_active])+guard if preserve_active or guard else raw)
        r=self._tagged_write(8,payload,accept=lambda r:r[3]==index and r[2] in (0,1,3))
        if r[2]==3:raise ProfileSaveConflict(_ui_tr('저장 전에 설정이 바뀌었습니다. 다시 읽어 주세요.'))
        if r[2]!=0:raise RuntimeError(_ui_tr('슬롯 저장 실패 · 적용 결과를 조회하세요.'))
    def read_effects(self,slot=None):
        raise RuntimeError(_ui_tr('커스텀 트리거는 공사 중이므로 읽지 않습니다.'))
    def write_effect(self,trig,index,state):
        raise RuntimeError(_ui_tr('커스텀 트리거는 공사 중이므로 쓰지 않습니다.'))
    def history(self):
        raise RuntimeError(_ui_tr('커스텀 트리거는 공사 중이므로 조회하지 않습니다.'))
    def read_macros(self):
        r=self.command(23,b'\xff',0x84,b'\xff')
        if r[2]!=0:raise RuntimeError(_ui_tr('매크로 테이블 조회 미지원'))
        mask=int.from_bytes(r[4:8],'little');out={}
        for index in range(32):
            if not mask&(1<<index):out[str(index)]=[0]*35;continue
            row=self.command(23,bytes([index]),0x84,bytes([index]))
            if row[2]!=0 or len(row)<39:raise RuntimeError(_ui_tr('매크로 읽기 실패'))
            out[str(index)]=list(row[4:39])
        return out
    def macro_features(self, preview=False):
        token=secrets.token_bytes(4);sub=int(preview)
        try:row=self.command(0x20,bytes([sub])+token,0x84,bytes([sub])+token,echo_offset=4)
        except TimeoutError as exc:
            raise RuntimeError(_ui_tr('시프트·프로필 전환 지원을 확인하지 못했습니다. v31 이상 실험 펌웨어를 확인하세요.')) from exc
        if preview and row[2]==2:
            raise RuntimeError(_ui_tr('듀얼센스를 연결하고 PC 절전을 해제한 뒤 미리듣기를 눌러 주세요.'))
        if row[2] or len(row)<10 or row[3]!=1 or not preview and row[9]&7!=7:
            raise RuntimeError(_ui_tr('시프트·프로필 전환은 v31 이상 실험 펌웨어가 필요합니다.'))
        if not preview:
            self._macro_extensions=True
            self._macro_feature_bits=row[9]
        return row

    def require_macro_features(self, records):
        from studio_shift import POWER_OFF,POWER_OFF_CAPABILITY,GYRO_OUTPUTS,GYRO_CAPABILITY,extended,validate_extension
        for row in records:validate_extension(row)
        needs_power_off=any(row[17] == POWER_OFF for row in records)
        power_off_error=_ui_tr('듀얼센스 전원 끄기는 지원 펌웨어 업데이트 후 사용할 수 있습니다.')
        if any(extended(row) for row in records) and not getattr(self,'_macro_extensions',False):
            try:self.macro_features()
            except RuntimeError as exc:
                if needs_power_off:raise RuntimeError(power_off_error) from exc
                raise
        if any(row[17] in GYRO_OUTPUTS for row in records) and not getattr(self,'_macro_feature_bits',0) & GYRO_CAPABILITY:
            raise RuntimeError(_ui_tr('자이로 제어 매핑을 사용하려면 펌웨어를 업데이트하세요.'))
        if needs_power_off and not getattr(self, '_macro_feature_bits', 0) & POWER_OFF_CAPABILITY:
            raise RuntimeError(power_off_error)
        if any(r[4]&128 and not r[4]&48 and r[5]&4 for r in records):
            if not hasattr(self,'_macro_feature_bits'):self.macro_features()
            if not self._macro_feature_bits&8:
                raise RuntimeError(_ui_tr('터치패드 클릭 차단은 지원 펌웨어 업데이트 후 사용할 수 있습니다.'))

    def write_macro(self,index,data):
        if not 0<=index<32 or len(data)!=35:raise ValueError(_ui_tr('매크로 형식 오류'))
        if data[4]&0x10:raise ValueError(_ui_tr('실험 기능인 모션 제스처는 편집하지 않습니다.'))
        self.require_macro_features([data])
        r=self.command(24,bytes([index])+bytes(data),0x84,bytes([index]))
        if r[2]!=0:raise RuntimeError(_ui_tr('매크로 적용 실패'))
    def commit_macros(self):
        if self._tagged_write(25,accept=lambda r:r[2] in (0,1))[2]!=0:raise RuntimeError(_ui_tr('매크로 영구 저장 실패'))
