"""Dedicated demo configuration. Never reads legacy .env or runtime files."""
from dataclasses import dataclass, field
from pathlib import Path
import os
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
HOSTED_BOT = 'Aionex_project_bot'
HOSTED_ORIGIN = 'https://aionex-ai.com'


@dataclass(frozen=True)
class DemoConfig:
    data_dir: Path = field(default_factory=lambda: ROOT / 'state' / 'public-demo')
    public_origin: str = HOSTED_ORIGIN
    base_path: str = '/demo'
    secure_cookies: bool = True
    allowed_hosts: tuple = ('aionex-ai.com', '127.0.0.1', 'localhost', 'testserver')
    ttl_seconds: int = 24 * 3600
    max_sessions: int = 256
    creations_per_ip_hour: int = 10
    max_body_bytes: int = 2 * 1024 * 1024 + 65536
    max_upload_bytes: int = 2 * 1024 * 1024
    max_documents: int = 10
    max_text_characters: int = 100_000
    max_tenant_bytes: int = 20 * 1024 * 1024
    max_records: int = 500
    telegram_username: str = HOSTED_BOT

    def __post_init__(self):
        if self.telegram_username and not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{1,28}bot', self.telegram_username, re.I | re.ASCII):
            raise ValueError('DEMO_TELEGRAM_USERNAME must be a bot username without @')
        if self.telegram_username.lower() == HOSTED_BOT.lower() and self.public_origin != HOSTED_ORIGIN:
            raise ValueError('Set DEMO_TELEGRAM_USERNAME to your own dedicated bot')


def demo_port():
    port = os.environ.get('DEMO_PORT', '8767')
    if not re.fullmatch(r'[0-9]{1,5}', port) or not 1 <= int(port) <= 65535:
        raise ValueError('DEMO_PORT must be a port number between 1 and 65535')
    return int(port)


def from_environment():
    port = demo_port()
    origin = os.environ.get('DEMO_PUBLIC_ORIGIN', f'http://127.0.0.1:{port}').rstrip('/')
    try:
        parsed = urlsplit(origin)
        host = parsed.hostname
        local = origin in (f'http://127.0.0.1:{port}', f'http://localhost:{port}')
        secure = (parsed.scheme == 'https' and host and parsed.username is None
                  and not (parsed.path or parsed.query or parsed.fragment)
                  and parsed.port != 0 and not re.search(r'[\s\\]', origin))
    except ValueError:
        raise ValueError('Invalid DEMO_PUBLIC_ORIGIN') from None
    if not local and not secure:
        raise ValueError('Use an HTTPS origin without a path or the local loopback origin')
    username = os.environ.get('DEMO_TELEGRAM_USERNAME', HOSTED_BOT if origin == HOSTED_ORIGIN else '').strip()
    return DemoConfig(data_dir=Path(os.environ.get('DEMO_DATA_DIR', str(ROOT / 'state' / 'public-demo'))),
                      public_origin=origin, secure_cookies=bool(secure), telegram_username=username,
                      allowed_hosts=(host, '127.0.0.1', 'localhost'))
