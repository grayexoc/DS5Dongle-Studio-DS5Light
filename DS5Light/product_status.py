import re
from datetime import datetime, timezone
from localization import LANGUAGE


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def redact(value):
    if isinstance(value,dict):
        return {k:redact(v) for k,v in value.items() if k not in (
            'last_report_hex','serial','serial_number','hid_path','container_id','usb_parent_id',
            'endpoint_id','endpoint_name','path','file_path','wav_path','filename','name','profile_name')}
    if isinstance(value,(list,tuple)):return [redact(v) for v in value]
    if isinstance(value,str) and re.search(r'(?i)(?:[a-z]:[\\/]|\\\\|hid#|/users/|/home/)',value):
        return '[path omitted]'
    return value


def connection(app):
    studio=app.studio
    if getattr(studio,'operation',None)=='activate':return 'switch'
    if getattr(getattr(app,'profile_watch',None),'failures',0):
        return 'pico' if getattr(app.profile_watch,'next_check',0)==float('inf') else 'retry'
    if getattr(studio,'pico_available',None) is False or not getattr(studio,'profile_path',None):return 'pico'
    if getattr(studio,'controller_connected',None) is False:return 'pad'
    phase=getattr(app.engine,'phase',None)
    if phase=='error':return 'error'
    if phase in ('waiting','starting'):return 'audio'
    return 'ready' if getattr(studio,'controller_connected',None) else 'unknown'


def output(engine):
    if getattr(engine,'phase',None)!='running':return None
    controls=getattr(engine,'controls',None)
    if controls is None:return None
    gain=getattr(controls,'gain',1)
    allowed=getattr(engine,'studio_live',False) or getattr(engine,'allow_shared_gain',False)
    return gain if allowed else 1,not allowed and gain>1,not getattr(controls,'bypass',True)


def status_text(key):
    labels={'switch':('프로필 전환 중','Switching profile'),
            'pico':('Pico 연결 대기','Waiting for Pico'),
            'retry':('장치 응답 재확인 중','Retrying device'),
            'pad':('듀얼센스 연결 대기','Waiting for controller'),
            'audio':('오디오 준비 중','Preparing audio'),
            'error':('오디오 출력 확인 필요','Check audio output'),
            'ready':('연결됨','Connected'),
            'unknown':('Pico 인식됨','Pico detected')}
    return labels[key][LANGUAGE=='en']
