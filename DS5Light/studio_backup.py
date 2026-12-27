"""Explicit slot backup/restore jobs. Excluded experimental fields are never written."""
import json
import os
from pathlib import Path
from studio_i18n import text as _ui_tr
from studio_scope import EDITABLE

# Custom effect records are excluded, so their enable flags must be excluded too.
FIELDS = {key: field for key, field in EDITABLE.items() if not key.startswith('ce_')}
from studio_scope import LIGHTBAR_FIELDS,RUMBLE_FIELDS,USB_MODE_FIELDS,RUMBLE_MODE_FIELDS,OPTIONAL_FIELDS,TOUCH_MOUSE_FIELDS,config_version
from studio_settings_protocol import EDGE_SERIAL_STORAGE_FIELD,EdgeSerialUnsupported,USBModeUnsupported,RumbleModeUnsupported,TouchMouseUnsupported,HapticHighpassUnsupported,GyroButtonsUnsupported,checked_save_profile,encode,validate_changes
from studio_records import effect_states,macro_records


class RestoreInterrupted(RuntimeError):
    def __init__(self,message,original,pending):
        super().__init__(message)
        self.original=original
        self.pending=pending

    def read_recovery(self,client,snapshot):
        from studio_recommended import equal_value
        values=snapshot['values']
        live_ok=all(equal_value(values.get(key),value) for key,value in self.original.items())
        status=[_ui_tr('복원 전 실시간 설정 일치') if live_ok else _ui_tr('복원 전 실시간 설정 불일치 또는 미확인')]
        if self.pending is not None:
            index,name,expected=self.pending
            slot=client.info(index)
            matches=slot.state=='saved' and slot.name==name and all(
                equal_value(client.read_one(FIELDS[key],index),value)
                for key,value in expected.items() if key in FIELDS)
            status.append(_ui_tr('중단된 슬롯 저장값 일치') if matches else _ui_tr('중단된 슬롯 저장값 불일치'))
        return ' · '.join(status)

# The slot wire command reads flash directly. Missing legacy tails are
# filled with 0xFF; use the defaults from the firmware's config validation.
_SLOT_DEFAULTS = {
    'auto_haptics_enable': 0, 'auto_haptics_gain': 100, 'auto_haptics_smooth': 15,
    'auto_haptics_gate': 16, 'mix_native_level': 0, 'mix_native_filter': 1,
    'ah_dsp_source': 0, 'auto_haptics_lowpass_hz': 120, 'ah_low_gain': 100,
    'ah_high_gain': 45, 'ah_highpass': 0, 'auto_haptics_slope': 24, 'auto_mute_replace': 1,
    'auto_mute_mix': 0, 'rumble_haptic_strength': 100, 'haptics_gain': 1.0,
    'speaker_volume': 100, 'headset_volume': 100, 'speaker_gain': 2,
    'sync_spk_headset_volume': 1, 'lock_volume': 0, 'disable_mic': 0,
    'disable_speaker': 0, 'controller_mode': 2, 'polling_rate_mode': 0,
    'audio_buffer_length': 64, 'inactive_time': 30, 'disable_inactive_disconnect': 0,
    'disable_pico_led': 0, 'lightbar_off': 0, 'lightbar_fixed': 0,
    'player_led_mode': 0, 'player_led_bright': 0, 'enable_wake': 0,
    'rumble_gain': 100, 'rumble_release': 0, 'rumble_mode': 0, 'haptics_aa': 1, 'trigger_reduce': 0,
    'r2t_mode': 0, 'r2t_on_press': 0, 'r2t_strength': 100, 'r2t_frequency': 60,
    'synth_force': 0, 'gyro_mode': 0, 'gyro_buttons': 0, 'gyro_sens': 50, 'gyro_axis': 0,
    'gyro_invert': 0, 'gyro_sens_y': 0, 'gyro_output': 0, 'flick_angle': 90,
    'flick_counts_360': 6500, 'gyro_sens_mode': 1, 'gyro_natural_x10': 10,
    'gyro_natural_y_x10': 0, 'gyro_scale_trim_x100': 100, 'rstick_invert': 0,
    'stick_mouse': 0, 'stick_mouse_sens': 0, 'stick_mouse_sens_y': 0,
    'stick_mouse_deadzone': 8, 'stick_mouse_curve': 18, 'stick_mouse_invert': 0,
    'touch_mouse': 0, 'touch_mouse_sens': 100, 'touch_mouse_min': 1,
    'touch_mouse_invert': 0, 'touch_mouse_trackball': 0, 'touch_mouse_friction': 10,
}

_SLOT_DEFAULTS['ps_shortcut_enabled']=0
_SLOT_DEFAULTS['disable_usb_sn']=0
_SLOT_DEFAULTS.update(dict.fromkeys(('t2_mode','t2_pos','t2_button','t2_l2_mode','t2_l2_pos','t2_l2_button'),0))

_SLOT_DEFAULTS.update({'at_mode': 0, 'at_strength': 70, 'at_threshold': 30, 'at_start_pos': 0, 'at_shape': 0, 'at_strength_b': 70, 'at_detent_pos': 5, 'at_pushback': 0, 'at_kick_style': 0, 'at_pushback_freq': 35, 'at_l2_mode': 0, 'at_l2_strength': 70, 'at_l2_threshold': 30, 'at_l2_start_pos': 0, 'at_l2_shape': 0, 'at_l2_strength_b': 70, 'at_l2_detent_pos': 5, 'at_l2_pushback': 0, 'at_l2_kick_style': 0, 'at_l2_pushback_freq': 35, 'at_pushback_src': 2, 'ce_r2_enable': 0, 'ce_l2_enable': 0, 'ce_r2_yield': 0, 'ce_l2_yield': 0})

def _slot_value(field,value,raw):
    key=field[1]
    if key=='ah_xover_hz':
        if value == 0xffff:
            cutoff = _slot_value(FIELDS['auto_haptics_lowpass_hz'], raw['auto_haptics_lowpass_hz'], raw)
            return 55 if cutoff > 55 else 0
        if value == 0:return 0
        return min(200,max(30,value))
    try:
        encode(field,value)
    except ValueError:
        if key not in _SLOT_DEFAULTS:raise
        return _SLOT_DEFAULTS[key]
    return value

def backup_all(client,progress=lambda text:None,*,indices=None):
    slots=[]
    lightbar=bool(getattr(client,'read_lightbar',lambda **_: {})(refresh=True))
    rumble=bool(getattr(client,'read_rumble',lambda **_: {})(refresh=True))
    available={k:f for k,f in FIELDS.items() if (lightbar or k not in LIGHTBAR_FIELDS) and (rumble or k not in RUMBLE_FIELDS)}
    try:client.read_one(FIELDS['usb_gamepad_mode'])
    except USBModeUnsupported:available.pop('usb_gamepad_mode',None)
    try:client.read_one(FIELDS['gyro_buttons'])
    except GyroButtonsUnsupported:available.pop('gyro_buttons',None)
    try:client.read_one(FIELDS['ah_highpass'])
    except HapticHighpassUnsupported:available.pop('ah_highpass',None)
    try:client.read_one(FIELDS['rumble_mode'])
    except RumbleModeUnsupported:available.pop('rumble_mode',None)
    try:client.read_one(FIELDS['touch_mouse'])
    except TouchMouseUnsupported:
        for key in TOUCH_MOUSE_FIELDS:available.pop(key,None)
    targets=client.slots() if indices is None else [client.info(index) for index in indices]
    bulk = getattr(client, 'bulk_stored_slot', False)
    if bulk and len({slot.catalog_revision for slot in targets}) > 1:
        raise ValueError(_ui_tr('백업 중 슬롯 목록이 변경되었습니다.'))
    for slot in targets:
        if slot.state not in ('saved','empty'):
            raise RuntimeError(_ui_tr('슬롯 {0}의 원래 상태를 확인하지 못했습니다.').format(f'{slot.index + 1:02d}'))
        if slot.state!='saved':slots.append(dict(index=slot.index,valid=False));continue
        progress(_ui_tr('슬롯 {0} 백업 중').format(f'{slot.index + 1:02d}'))
        raw = {}
        if bulk:
            raw = client.read_stored_slot(slot, available.values())
        else:
            for key, field in available.items():
                try:
                    raw[key] = client.read_one(field, slot.index)
                except (ValueError, OSError) as exc:
                    raise ValueError(f"{slot.index + 1:02d} / {key} · {exc}") from exc
        fields={}
        for key,field in available.items():
            try:
                fields[key]=_slot_value(field,raw[key],raw)
            except ValueError as exc:
                raise ValueError(f"{slot.index + 1:02d} / {key} · {exc}") from exc
        validate_changes({},fields,profile_snapshot=True)
        effects={} # excluded construction area
        slots.append(dict(index=slot.index,valid=True,name=slot.name,cfgVersion=config_version(fields),fields=fields,effects={('r2' if k=='0' else 'l2'):v for k,v in effects.items()}))
    return dict(format='ds5dongle-slots',version=2,scope='native-editor-fields-only',slots=slots,macros=client.read_macros())

def validate_backup(data):
    if not isinstance(data,dict) or not isinstance(data.get('slots'),list) or len(data['slots'])>32:raise ValueError(_ui_tr('슬롯 백업 형식 오류'))
    if ('format' in data or 'version' in data or 'scope' in data) and not (
        data.get('format')=='ds5dongle-slots' and type(data.get('version')) is int
        and (data['version'],data.get('scope')) in ((2,'native-editor-fields-only'),(3,None))
    ):raise ValueError(_ui_tr('지원하지 않는 슬롯 백업 형식입니다.'))
    rows=[];seen=set();macros=macro_records(data.get('macros',{}))
    for slot in data['slots']:
        if not isinstance(slot,dict):raise ValueError(_ui_tr('슬롯 항목 오류'))
        index=slot.get('index')
        if type(index)is not int or not 0<=index<32 or index in seen:raise ValueError(_ui_tr('슬롯 번호 중복/범위 오류'))
        seen.add(index)
        if type(slot.get('valid')) is not bool:raise ValueError(_ui_tr('슬롯 유효 상태 형식 오류'))
        if not slot['valid']:continue
        raw=slot.get('fields',{});name=slot.get('name','')
        if not isinstance(raw,dict) or not isinstance(name,str) or len(name.encode('utf-8'))>16:raise ValueError(_ui_tr('슬롯 이름/필드 형식 오류'))
        values={k:v for k,v in raw.items() if k in FIELDS};validate_changes({},values,profile_snapshot=True)
        if not values:raise ValueError(_ui_tr('슬롯 설정이 비어 있습니다.'))
        values.setdefault('lightbar_fixed',0)
        effects={}
        # Legacy files may contain custom-effect flags without effect records.
        # Preserve the connected device's excluded custom effects on restore.
        enabled=(~int(values.get('macro_disable',0xffffffff)))&0xffffffff
        if enabled and any(str(i) not in macros for i in range(32) if enabled&(1<<i)):raise ValueError(_ui_tr('활성 매크로 정의가 없는 백업입니다.'))
        rows.append(dict(index=index,name=name,fields=values,effects=effects))
    if not rows:raise ValueError(_ui_tr('복원할 유효 슬롯이 없습니다.'))
    return rows,macros

def restore_all(client,rows,macros,progress=lambda text:None,*,recovery_path):
    if rows:client.require_background_slot_save()
    elif macros:client.require_write_tags()
    from studio_shift import extended
    if any(extended(row) for row in macros.values()):
        client.require_macro_features(list(macros.values()))
    supports_guard=getattr(client,'guarded_profile_save',False) is True
    from studio_settings_protocol import write_profile_fields,require_catalog
    owned_profile=client.profile(include_revision=True) if supports_guard else None
    original,missing=client.read_fields()
    if set(missing)-OPTIONAL_FIELDS-TOUCH_MOUSE_FIELDS:raise RuntimeError(_ui_tr('현재 설정을 완전히 읽지 못해 복원을 시작하지 않습니다.'))
    if any(TOUCH_MOUSE_FIELDS.intersection(row['fields']).difference(original) for row in rows):
        raise RuntimeError(_ui_tr('복원 대상에서 터치패드 마우스 설정을 읽지 못했습니다.'))
    if 'gyro_buttons' in original:
        rows=[dict(row,fields={'gyro_buttons':0,**row['fields']}) for row in rows]
    elif any(row['fields'].get('gyro_mode')==8 or row['fields'].get('gyro_buttons',0) for row in rows):
        raise GyroButtonsUnsupported(_ui_tr('다중 버튼을 지원하는 펌웨어가 필요합니다.'))
    else:
        rows=[dict(row,fields={k:v for k,v in row['fields'].items() if k!='gyro_buttons'}) for row in rows]
    if 'ah_highpass' in original:
        rows=[dict(row,fields={'ah_highpass':0,**row['fields']}) for row in rows]
    elif any(row['fields'].get('ah_highpass',0) for row in rows):
        raise RuntimeError(_ui_tr('복원 대상 펌웨어에서 극저음 차단을 지원하지 않습니다.'))
    else:
        rows=[dict(row,fields={k:v for k,v in row['fields'].items() if k!='ah_highpass'}) for row in rows]
    if not LIGHTBAR_FIELDS.issubset(original):
        if any('lightbar_rgb' in row['fields'] or row['fields'].get('lightbar_fixed',0) for row in rows):
            raise RuntimeError(_ui_tr('복원 대상 펌웨어에서 라이트바 색상 고정을 지원하지 않습니다.'))
        rows=[dict(row,fields={k:v for k,v in row['fields'].items() if k not in LIGHTBAR_FIELDS}) for row in rows]
    if not RUMBLE_FIELDS.issubset(original) and any(RUMBLE_FIELDS.intersection(row['fields']) for row in rows):
        raise RuntimeError(_ui_tr('복원 대상 펌웨어에서 일반 진동 조절을 지원하지 않습니다.'))
    if 'usb_gamepad_mode' not in original:
        if any(row['fields'].get('usb_gamepad_mode',0) for row in rows):
            raise RuntimeError(_ui_tr('복원 대상 펌웨어에서 XInput 전환을 지원하지 않습니다.'))
        rows=[dict(row,fields={k:v for k,v in row['fields'].items() if k not in USB_MODE_FIELDS}) for row in rows]
    else:
        rows=[dict(row,fields={'usb_gamepad_mode':0,**row['fields']}) for row in rows]
    rows=[dict(row,fields={k:v for k,v in row['fields'].items() if k!='disable_usb_sn'}) for row in rows]
    original.pop('disable_usb_sn',None)
    if 'rumble_mode' in original:
        rows=[dict(row,fields={'rumble_mode':0,**row['fields']}) for row in rows]
    elif any(row['fields'].get('rumble_mode',0) for row in rows):
        raise RuntimeError(_ui_tr('일반 진동 모드 지원을 확인하지 못했습니다.'))
    else:
        rows=[dict(row,fields={k:v for k,v in row['fields'].items() if k not in RUMBLE_MODE_FIELDS}) for row in rows]
    recovery=backup_all(client,progress,indices=[row['index'] for row in rows])
    if any(recovery['macros'].get(key,[0]*35)[4]&16 for key in macros):raise RuntimeError(_ui_tr('복원 대상 번호에 제외된 모션 매크로가 있습니다. 원본 Studio에서 관리하세요.'))
    with Path(recovery_path).open('x',encoding='utf-8') as file:
        json.dump(recovery,file,ensure_ascii=False,indent=2)
        file.flush()
        os.fsync(file.fileno())

    client.check_cancel()
    done=[];pending_slot=None;pending=None;live_changed=False;errors=[]
    if supports_guard and client.profile(include_revision=True)!=owned_profile:
        raise RuntimeError(_ui_tr('복원 중 외부에서 설정이 변경되었습니다.'))
    macro_state=_ui_tr('변경 시도 없음')
    try:
        client.start_macro_pause()
        if macros:
            macro_state=_ui_tr('변경 결과 미확인')
            for key,data in macros.items():client.write_macro(int(key),data)
            observed=client.read_macros()
            if any(observed.get(key)!=data for key,data in macros.items()):
                raise RuntimeError(_ui_tr('공유 매크로 적용값 불일치 · 새로 고침으로 확인하세요.'))
            client.commit_macros()
            macro_state=_ui_tr('저장 확인')
        for row in rows:
            progress(_ui_tr('슬롯 {0} 복원 중').format(f"{row['index'] + 1:02d}"))
            current,_=client.read_fields()
            if owned_profile is not None and client.profile(include_revision=True)!=owned_profile:
                raise RuntimeError(_ui_tr('복원 중 외부에서 설정이 변경되었습니다.'))
            live_changed=True
            staged=dict(original,**row['fields'])
            write_profile_fields(client,staged,current,owned_profile,profile_snapshot=True)
            for trig,states in row['effects'].items():
                for index,state in enumerate(states):client.write_effect(int(trig),index,state)
            if supports_guard:
                profile=client.profile(include_revision=True)
                require_catalog(profile,owned_profile.get('catalog_revision'))
                if (profile['index'],profile['name'])!=(owned_profile['index'],owned_profile['name']):
                    raise RuntimeError(_ui_tr('복원 중 외부에서 설정이 변경되었습니다.'))
                owned_profile=checked_save_profile(client,profile,staged)
            pending_slot=row['index'];pending=(pending_slot,row['name'],staged)
            if supports_guard:
                client.save_slot(pending_slot,row['name'],preserve_active=True,expected_profile=owned_profile)
            else:client.save_slot(pending_slot,row['name'],preserve_active=True)
            done.append(pending_slot);pending_slot=None;pending=None
            if supports_guard:
                after=client.profile(include_revision=True)
                # Saving the active slot may update its name and clean baseline, but never its live config.
                expected_name=row['name'] if owned_profile['index']==row['index'] else owned_profile['name']
                if (after['index'],after['name'],after.get('config_token'))!=(
                        owned_profile['index'],expected_name,owned_profile['config_token']):
                    raise RuntimeError(_ui_tr('복원 중 외부에서 설정이 변경되었습니다.'))
                owned_profile=after
    except Exception as exc:
        errors.append(str(exc))
    finally:
        # Use the same open handle for best-effort cleanup after cancellation.
        cancelled=client.cancel;client.cancel=lambda:False
        try:
            if live_changed:
                try:
                    current,_=client.read_fields()
                    if supports_guard and client.profile(include_revision=True)!=owned_profile:
                        raise RuntimeError(_ui_tr('외부 설정을 덮어쓰지 않도록 복구를 중지했습니다.'))
                    write_profile_fields(client,original,current,owned_profile,profile_snapshot=True)
                except Exception as exc:
                    errors.append(_ui_tr('복원 전 임시 설정을 되돌리지 못했습니다.')+' '+str(exc))
            try:
                client.end_macro_pause()
            except Exception as exc:
                errors.append(_ui_tr('매크로 재개를 확인하지 못했습니다.')+' '+str(exc))
        finally:
            client.cancel=cancelled
    if not errors and macros:
        try:client.reconnect_usb()
        except Exception as exc:errors.append(str(exc))
    if errors:
        confirmed=', '.join(f'{index+1:02d}' for index in done) or '—'
        pending=f'{pending_slot+1:02d}' if pending_slot is not None else '—'
        status=_ui_tr('저장 확인 슬롯 {0} · 저장 미확인 슬롯 {1} · 공유 매크로 {2}').format(confirmed,pending,macro_state)
        recovery_hint=_ui_tr('같은 Pico의 현재 상태를 새로 고침하세요. 복원 전 백업 파일')
        raise RestoreInterrupted('\n'.join((status,*errors,recovery_hint,str(recovery_path))),original,pending)
    return done
