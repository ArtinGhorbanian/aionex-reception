"""Local readiness checks and verified snapshots; never calls a model/provider."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
import uuid
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED


BACKUP_NAME = re.compile(r"salon-backup-\d{8}T\d{6}Z-[a-f0-9]{12}\.zip\Z")


class BackupManager:
    def __init__(self, store, knowledge, data_dir):
        self.store, self.knowledge = store, knowledge
        self.directory = Path(data_dir) / 'backups'
        self._lock = threading.Lock()
        self._verified = {}

    def _valid_archive(self, path):
        try:
            stat = path.stat()
            identity = (str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            if identity in self._verified:
                return self._verified[identity]
            with ZipFile(path) as archive:
                if sorted(archive.namelist()) != ['knowledge.db', 'manifest.json', 'salon.db']:
                    return False
                if archive.getinfo('manifest.json').file_size > 16384:
                    return False
                manifest = json.loads(archive.read('manifest.json'))
                if manifest.get('format_version') != 1:
                    return False
                for name in ('salon.db', 'knowledge.db'):
                    expected = manifest['files'][name]
                    if archive.getinfo(name).file_size != expected['size_bytes']:
                        return False
                    digest = sha256()
                    with archive.open(name) as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b''):
                            digest.update(block)
                    if digest.hexdigest() != expected['sha256']:
                        return False
            if len(self._verified) >= 64:
                self._verified.clear()
            self._verified[identity] = True
            return True
        except (OSError, BadZipFile, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            return False

    def latest(self):
        if not self.directory.is_dir():
            return None
        candidates = sorted((p for p in self.directory.iterdir()
                             if BACKUP_NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink()),
                            key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
        return next((self._metadata(path) for path in candidates if self._valid_archive(path)), None)

    def _metadata(self, path):
        return {'filename': path.name, 'size_bytes': path.stat().st_size,
                'created_at': datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
                'download_url': '/api/system/backups/' + path.name}

    def resolve(self, filename):
        if not BACKUP_NAME.fullmatch(filename):
            raise ValueError('نام نسخهٔ پشتیبان معتبر نیست.')
        path = self.directory / filename
        if path.is_symlink() or not path.is_file() or not self._valid_archive(path):
            raise FileNotFoundError(filename)
        return path

    @staticmethod
    def _snapshot(source, target):
        deadline = time.monotonic() + 45
        def progress(status, remaining, total):
            if time.monotonic() > deadline:
                raise ValueError('پشتیبان‌گیری طول کشید؛ کمی بعد دوباره تلاش کنید.')
        with closing(sqlite3.connect(target)) as destination:
            source.backup(destination, pages=256, progress=progress, sleep=0.05)
            if destination.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('بررسی سلامت نسخهٔ پشتیبان موفق نبود؛ نسخه ذخیره نشد.')

    def create(self):
        if not self._lock.acquire(blocking=False):
            raise ValueError('پشتیبان‌گیری دیگری در حال انجام است؛ کمی صبر کنید.')
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            now = datetime.now(timezone.utc)
            name = f'salon-backup-{now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:12]}.zip'
            # Temporary files and final zip are on one volume for atomic publication.
            with tempfile.TemporaryDirectory(prefix='.building-', dir=self.directory) as work:
                work = Path(work)
                with self.store.connection() as source:
                    self._snapshot(source, work / 'salon.db')
                with self.knowledge._connect() as source:
                    self._snapshot(source, work / 'knowledge.db')
                files = {}
                for filename in ('salon.db', 'knowledge.db'):
                    path = work / filename
                    with path.open('rb') as handle:
                        digest = sha256()
                        for block in iter(lambda: handle.read(1024 * 1024), b''):
                            digest.update(block)
                    files[filename] = {'sha256': digest.hexdigest(), 'size_bytes': path.stat().st_size}
                manifest = {'format_version': 1, 'created_at': now.isoformat(), 'files': files,
                            'contents': 'Salon records, conversations, settings and approved knowledge databases.',
                            'excluded': ['.env', 'connections.json', 'provider credentials', 'application source'],
                            'consistency': 'Each database is an independent SQLite online snapshot.',
                            'restore': 'Stop the application, preserve current databases, verify checksums, then replace salon.db and knowledge.db in the data directory. Credentials and application files are configured separately.'}
                archive = work / name
                with ZipFile(archive, 'w', ZIP_DEFLATED) as bundle:
                    for filename in files:
                        bundle.write(work / filename, filename)
                    bundle.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
                with ZipFile(archive) as bundle:
                    if bundle.testzip() is not None:
                        raise ValueError('فایل پشتیبان کامل نشد؛ دوباره تلاش کنید.')
                final = self.directory / name
                archive.replace(final)
            return self._metadata(final)
        except (OSError, sqlite3.Error):
            raise ValueError('پشتیبان‌گیری انجام نشد؛ فضای آزاد و دسترسی پوشهٔ داده‌ها را بررسی کنید.') from None
        finally:
            self._lock.release()


def readiness(store, knowledge, config, telegram, live_chat, budget, backups):
    """Return facts and actionable gaps, without customer data or credential values."""
    checks = []
    def add(key, title, status, detail, target):
        checks.append({'id': key, 'title': title, 'status': status, 'detail': detail, 'target': target})
    settings = store.settings()
    hours = bool(settings.get('business_hours_confirmed'))
    add('hours', 'برنامهٔ کاری', 'ok' if hours else 'warning',
        'روزها و ساعت‌های کاری تأیید شده‌اند.' if hours else 'برای رزرو خودکار، روزها و ساعت‌های کاری را تأیید کنید.', '#settings')
    phone = bool(settings.get('phone', '').strip())
    add('phone', 'راه تماس با سالن', 'ok' if phone else 'warning',
        'شمارهٔ تنظیمات در راهنمایی مشتری استفاده می‌شود.' if phone else 'شمارهٔ سالن را وارد کنید تا دستیار بتواند مشتری را ارجاع دهد.', '#settings')
    services = [item for item in store.list_services() if item['active']]
    missing_prices = sum(item['price_toman'] is None for item in services)
    add('services', 'خدمات و قیمت‌ها', 'ok' if services and not missing_prices else 'warning',
        ('همهٔ خدمات فعال، قیمت ثبت‌شده دارند.' if not missing_prices else
         f'{missing_prices} خدمت فعال قیمت ثبت‌شده ندارد؛ دستیار برای آن‌ها قیمت حدس نمی‌زند.') if services else 'هنوز خدمت فعالی برای رزرو ندارید.', '#services')
    state = telegram.status()
    telegram_ok = state.get('running') and not state.get('error') and not config.offline
    add('telegram', 'دریافت پیام‌های تلگرام', 'ok' if telegram_ok else 'warning',
        'دریافت پیام فعال است.' if telegram_ok else ('حالت آزمایش محلی فعال است.' if config.offline else
        'دریافت پیام فعال نیست یا خطای اتصال دارد؛ اتصال‌ها را بررسی کنید. اگر بات جای دیگری اجراست، ابتدا آن اجرا را متوقف کنید.'), '#settings')
    documents = knowledge.documents()
    usable = sum(d['chunk_count'] - d['quarantined_count'] for d in documents)
    quarantined = sum(d['quarantined_count'] for d in documents)
    add('knowledge', 'دانش اختصاصی سالن', 'ok' if usable and not quarantined else 'warning',
        (f'{usable} بخش قابل استفاده و {quarantined} بخش کنارگذاشته‌شده به‌علت متن دستوری ثبت شده است.' if documents else
         'منبع اختصاصی سالن وارد نشده است؛ قوانین و توضیح خدمات را در دانش دستیار اضافه کنید.'), '#knowledge')
    counts = live_chat.counts()
    add('attention', 'گفتگوهای نیازمند رسیدگی', 'warning' if counts['needs_attention'] else 'ok',
        f"{counts['needs_attention']} گفتگو منتظر رسیدگی مدیر است؛ {counts['high_priority']} مورد اولویت بالا دارد.", '#live-chats')
    usage = budget.status()
    add('budget', 'سقف مصرف مشاوره', 'ok' if usage['remaining'] else 'warning',
        f"امروز {usage['used']} از {usage['global_limit']} درخواست تشخیص موضوع استفاده شده؛ سقف هر مشتری {usage['per_user_limit']} درخواست است. پاسخ‌های آماده هزینهٔ مدل ندارند.", '#settings')
    latest = backups.latest()
    recent = latest and (datetime.now(timezone.utc) - datetime.fromisoformat(latest['created_at'])).total_seconds() < 7 * 86400
    add('backup', 'نسخهٔ پشتیبان داده‌ها', 'ok' if recent else 'warning',
        'نسخه‌ای در هفت روز گذشته ذخیره شده است.' if recent else 'از داده‌های سالن و دانش دستیار یک نسخهٔ پشتیبان بگیرید.', '#systemBackup')
    return {'checked_at': datetime.now(timezone.utc).isoformat(), 'checks': checks,
            'attention_count': sum(c['status'] != 'ok' for c in checks),
            'budget': usage, 'latest_backup': latest, 'offline': config.offline}
