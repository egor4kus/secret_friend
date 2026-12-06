import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from .store import INVITE


@dataclass(frozen=True)
class Config:
    token: str
    invite: str
    admin: str
    welcome: str
    db_path: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    smtp_mode: str

    @property
    def mail_configured(self):
        return bool(self.smtp_host and self.smtp_from and self.smtp_user and self.smtp_password)


def load_config():
    path = Path(os.environ.get('CONFIG_PATH', '/app/config/config.toml'))
    try:
        with path.open('rb') as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        raise ValueError('Не удалось прочитать config.toml') from None
    admin = data.get('admin_username', '')
    welcome = data.get('welcome', '')
    token = os.environ.get('BOT_TOKEN', '').strip()
    invite = os.environ.get('INITIAL_INVITE', '').strip()
    if not isinstance(admin, str) or not re.fullmatch(r'@?[A-Za-z0-9_]{5,32}', admin):
        raise ValueError('Укажите admin_username в config.toml')
    if not isinstance(welcome, str) or not welcome.strip() or len(welcome) > 2500:
        raise ValueError('Укажите welcome в config.toml (до 2500 символов)')
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]{20,}', token):
        raise ValueError('Проверьте BOT_TOKEN в .env')
    if not INVITE.fullmatch(invite):
        raise ValueError('Проверьте INITIAL_INVITE в .env')
    try:
        port = int(os.environ.get('SMTP_PORT', '587'))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError('Проверьте SMTP_PORT') from None
    mode = os.environ.get('SMTP_MODE', 'starttls').strip().lower()
    if mode not in ('starttls', 'ssl'):
        raise ValueError('SMTP_MODE должен быть starttls или ssl')
    return Config(token, invite, admin, welcome.strip(), os.environ.get('DB_PATH', '/data/game.sqlite'), os.environ.get('SMTP_HOST', '').strip(), port, os.environ.get('SMTP_USER', '').strip(), os.environ.get('SMTP_PASSWORD', ''), os.environ.get('SMTP_FROM', '').strip(), mode)
