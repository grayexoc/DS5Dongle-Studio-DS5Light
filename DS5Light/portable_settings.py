"""Keep portable preferences unless the owner chooses a per-installation fallback."""
from pathlib import Path
import hashlib
import tempfile
from file_write import replace_text


def writable(path):
    try:
        if path.exists():
            with path.open('r+b'):
                pass
        with tempfile.NamedTemporaryFile(dir=path.parent):
            return True
    except OSError:
        return False


def choose_path(path, user_root, confirm):
    key=hashlib.sha256(str(path.resolve()).casefold().encode('utf8')).hexdigest()[:16]
    target=Path(user_root)/'preferences'/key/path.name
    if writable(path):
        return path
    if target.exists():
        return target
    if not confirm():
        return path
    target.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():
        replace_text(target,path.read_text(encoding='utf8'))
    return target
