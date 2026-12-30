"""Publish immutable validated images. A database pointer is visible only after commit."""
import io
import os
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from services import update_http

MAX_BYTES = 8 * 1024 * 1024


def filename(prefix):
    return f'{prefix}-{uuid.uuid4().hex}.png'


def publish(raw, path):
    from PIL import Image
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError('Invalid image size')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with Image.open(io.BytesIO(raw), formats=('JPEG', 'PNG', 'WEBP')) as image:
            if image.width * image.height > 16000000 or getattr(image, 'is_animated', False):
                raise ValueError('Invalid image dimensions or format')
            image.load()
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                try:
                    image.convert('RGBA').save(tmp, format='PNG')
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError('Invalid image') from exc


def download(url, path, headers, hosts):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.hostname not in hosts or parsed.username or parsed.port not in (443, None):
        raise ValueError('Untrusted image origin')
    response = update_http.request(url, headers=headers, allow_redirects=False, max_bytes=MAX_BYTES)
    if response.status_code != 200:
        raise ValueError(f'HTTP {response.status_code}')
    publish(response.content, path)
    return True


def discard(folder, name):
    if name and Path(name).name == name:
        (Path(folder) / name).unlink(missing_ok=True)
