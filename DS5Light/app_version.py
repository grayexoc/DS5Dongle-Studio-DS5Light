"""DS5Light application and release package version."""
APP_VERSION = "1.2.11"


def build_id():
    import sys
    from pathlib import Path
    if not getattr(sys,'frozen',False):return 'source'
    try:return Path(sys._MEIPASS,'build-id.txt').read_text(encoding='ascii').strip()
    except OSError:return 'unknown'


def firmware_build(raw):
    if raw[33:36]!=b'ID1':return ''
    return raw[36:].split(bytes(1),1)[0].decode('ascii','replace')


BUILD_ID=build_id()
