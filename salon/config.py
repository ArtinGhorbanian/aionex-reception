"""Resolve one provider credential and one Telegram identity on the server."""
from dataclasses import dataclass, field
from pathlib import Path
import json
import os
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    openai_api_key: str = field(default='', repr=False)
    openai_base_url: str = 'https://api.openai.com/v1'
    chat_model: str = 'gpt-4.1-mini'
    fine_tuned_model: str = ''
    realtime_model: str = 'gpt-realtime'
    transcription_model: str = 'gpt-4o-transcribe'
    consultation_model: str = 'gpt-4.1-nano-2025-04-14'
    consultation_user_daily_limit: int = 12
    consultation_daily_limit: int = 200
    telegram_token: str = field(default='', repr=False)
    telegram_source: str = 'sales_assistant'
    telegram_auto_start: bool = False
    telegram_proxy_url: str = field(default='', repr=False)
    proxy_url: str = field(default='', repr=False)
    calendar_credentials: dict = field(default_factory=dict, repr=False)
    credential_source: str = 'appointment_scheduler'
    data_dir: Path = ROOT / 'runtime' / 'salon'
    offline: bool = False


def load_config(data_dir=None, offline=False, telegram_source=None):
    data = Path(data_dir) if data_dir else ROOT / 'runtime' / 'salon'
    settings_file = data / 'connections.json'
    saved = json.loads(settings_file.read_text(encoding='utf-8')) if settings_file.exists() else {}
    local = {**dotenv_values(ROOT / '.env'), **os.environ}
    dedicated_token = local.get('TELEGRAM_BOT_TOKEN') or ''
    envs = {
        'appointment_scheduler': dotenv_values(ROOT / 'telegram_bots/appointment_scheduler/.env'),
        'sales_mentor': dotenv_values(ROOT / 'telegram_bots/sales_mentor/.env'),
        'clinic_assistant': dotenv_values(ROOT / 'ai_agents/clinic_assistant/.env'),
        'unified': {},
    }
    sales_file = ROOT / 'telegram_bots/sales_assistant/runtime/config.local.json'
    envs['sales_assistant'] = json.loads(sales_file.read_text(encoding='utf-8-sig')) if sales_file.exists() else {}
    source = 'unified' if dedicated_token else telegram_source or saved.get('telegram_source', 'sales_assistant')
    if source not in envs:
        source = 'sales_assistant'
    provider = envs['appointment_scheduler']
    # A standalone installation can supply its own calendar in the project .env.
    # Do not inherit a legacy OAuth identity when switching to another calendar.
    calendar_keys = ('GOOGLE_CALENDAR_ID', 'GOOGLE_TOKEN', 'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET')
    calendar = {name: local[name] for name in calendar_keys if local.get(name)}
    if not calendar:
        calendar = {name: provider[name] for name in calendar_keys if provider.get(name)}
    key = local.get('OPENAI_API_KEY') or provider.get('OPENAI_API_KEY') or ''
    model = local.get('SALON_CHAT_MODEL') or saved.get('chat_model') or provider.get('OPENAI_MODEL') or 'gpt-4.1-mini'
    base = local.get('OPENAI_BASE_URL') or 'https://api.openai.com/v1'
    return Config(
        openai_api_key='' if offline else key,
        openai_base_url=base.rstrip('/'),
        chat_model=model,
        fine_tuned_model=saved.get('fine_tuned_model', ''),
        realtime_model=local.get('SALON_REALTIME_MODEL') or saved.get('realtime_model', 'gpt-realtime'),
        transcription_model=local.get('SALON_TRANSCRIPTION_MODEL') or 'gpt-4o-transcribe',
        consultation_model=local.get('SALON_CONSULTATION_MODEL') or 'gpt-4.1-nano-2025-04-14',
        consultation_user_daily_limit=int(local.get('SALON_CONSULTATION_USER_DAILY_LIMIT') or 12),
        consultation_daily_limit=int(local.get('SALON_CONSULTATION_DAILY_LIMIT') or 200),
        telegram_token='' if offline else dedicated_token or envs[source].get('TELEGRAM_BOT_TOKEN') or '',
        telegram_source=source,
        telegram_auto_start=not offline and str(local.get('SALON_TELEGRAM_AUTO_START', '')).lower() in {'1', 'true', 'yes'},
        telegram_proxy_url=local.get('SALON_TELEGRAM_PROXY_URL') or local.get('SALON_PROXY_URL') or envs[source].get('PROXY_URL') or '',
        proxy_url=local.get('SALON_PROXY_URL') or envs[source].get('PROXY_URL') or '',
        calendar_credentials={} if offline else calendar,
        credential_source='environment' if local.get('OPENAI_API_KEY') else 'appointment_scheduler',
        data_dir=data,
        offline=offline,
    )


def save_connections(config, values):
    allowed = {'telegram_source', 'chat_model', 'fine_tuned_model', 'realtime_model'}
    if any(key not in allowed for key in values):
        raise ValueError('این تنظیم قابل تغییر نیست.')
    if 'telegram_source' in values and values['telegram_source'] not in {'unified', 'sales_assistant', 'sales_mentor', 'appointment_scheduler', 'clinic_assistant'}:
        raise ValueError('حساب تلگرام معتبر نیست.')
    if config.telegram_source == 'unified' and values.get('telegram_source', 'unified') != 'unified':
        raise ValueError('همهٔ خدمات روی ربات یکپارچهٔ تنظیم‌شده ارائه می‌شوند؛ حساب این ربات از تنظیمات اتصال برنامه تعیین می‌شود.')
    for key in ('chat_model', 'fine_tuned_model', 'realtime_model'):
        if key in values and (not isinstance(values[key], str) or len(values[key]) > 160 or any(c.isspace() for c in values[key])):
            raise ValueError('شناسهٔ مدل معتبر نیست.')
    config.data_dir.mkdir(parents=True, exist_ok=True)
    path = config.data_dir / 'connections.json'
    saved = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    saved.update(values)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)
    return load_config(config.data_dir, config.offline)
