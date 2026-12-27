"""Waitlist consent belongs to the actual transport, never to a user-supplied chat ID."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
import re
import secrets

from .knowledge import normalize
from .reception_language import TimeRequest, time_request, waitlist_request
from .temporal import jalali_label

_route = ContextVar('watch_route', default=None)
CONFIRM = re.compile(r"تایید اعلان ([0-9]{5})")
STOP = {'لغو اعلان', 'لغو اعلان ها', 'لغو اعلانها', 'حذف اعلان', 'لغو فهرست انتظار',
        'لغو لیست انتظار', 'انصراف از لیست انتظار', 'انصراف از فهرست انتظار',
        'دیگه خبر نده', 'خبرم نکن', 'اطلاع نده', '/unwatch', '/stop'}
LIST = {'اعلان های من', 'اعلانهای من', 'وضعیت اعلان', '/watches'}
HELP = "مثلاً بنویسید «اگر فردا ساعت ۱۶ برای کوتاهی خالی شد خبرم کن»."


@contextmanager
def watch_route(owner):
    token = _route.set(owner)
    try:
        yield
    finally:
        _route.reset(token)


def current_owner():
    return _route.get()


def _fa(value):
    return str(value).translate(str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹'))


def _clock(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def _range(req):
    if req.wanted:
        return req.wanted, req.wanted
    if not 0 <= req.start < req.end <= 1440:
        raise ValueError
    return _clock(req.start), _clock(req.end - 1)


def _label(service, day, start, end, staff=''):
    when = start if start == end else ('همهٔ ساعت‌ها' if (start, end) == ('00:00', '23:59') else f'{start} تا {end}')
    return f"{service} · {jalali_label(day)} · {_fa(when)}" + (f" · {staff}" if staff else "")


def _reply(answer, **extra):
    return {"answer": answer, "model_status": "local", **extra}


def _pending_key(owner):
    return "watch-preview:" + owner


def clear_preview(store):
    owner = current_owner()
    if owner and store.get_session(_pending_key(owner)):
        store.set_session(_pending_key(owner), {})


def _confirm(assistant, owner, code):
    from .watch import AvailabilityWatch
    store = assistant.store
    key = _pending_key(owner)
    draft = store.get_session(key)
    if not draft or draft.get('code') != code or assistant._now().timestamp() >= draft['until']:
        return _reply("این تأیید اعلان معتبر نیست یا زمانش گذشته است. " + HELP)
    if not assistant._sync_before_confirmation():
        return _reply("تقویم متصل در دسترس نیست. اعلان فعال نشد. کمی بعد همین تأیید را دوباره بفرستید.")
    details = draft['details']
    service = next((s for s in assistant._services() if s['id'] == details['service_id']), None)
    if not service or service['name'] != draft['name']:
        clear_preview(store)
        return _reply("خدمت انتخابی تغییر کرده است. لطفاً درخواست اعلان را دوباره بفرستید.")
    watch = AvailabilityWatch(store)
    try:
        with store.connection(write=True):
            if assistant._now().timestamp() >= draft['until']:
                return _reply("مهلت تأیید اعلان تمام شد. " + HELP)
            if store.get_session(key) != draft:
                return _reply("درخواست تغییر کرده است. «اعلان‌های من» را بررسی کنید.")
            result = watch.subscribe(owner, **details, consent=True)
            store.set_session(key, {})
    except ValueError as exc:
        return _reply(f"اعلان فعال نشد. {exc}")
    if result['status'] == 'available':
        slot = result['slot']
        at = slot["start_at"] if isinstance(slot, dict) else slot
        return _reply(f"این زمان همین حالا آزاد است. {service['name']}، {jalali_label(details['day'])} ساعت {_fa(str(at)[11:16])}.\n"
                      "اعلان لازم نشد. برای رزرو، ساعت را انتخاب و جزئیات را تأیید کنید. هنوز نوبتی ثبت نشده است.")
    where = 'در همین گفت‌وگو' if owner.startswith('web:') else 'در همین چت تلگرام'
    limit = ' تا پایان این دمو' if not owner.startswith('tg:') else ''
    return _reply(f"اعلان فعال است. {draft['label']}\nاگر{limit} وقت آزاد شود، یک بار {where} خبر می‌دهم. "
                  "برای رزرو باید دوباره تأیید کنید. برای توقف پیام‌ها «لغو اعلان» را بفرستید.",
                  watch_active=True)


def watch_turn(assistant, text, state):
    n = normalize(text).lower().strip(' !؟?.،')
    code = CONFIRM.fullmatch(n)
    stop = n in STOP
    if not (waitlist_request(n) or code or stop or n in LIST or
            n.startswith(('تایید اعلان', 'لغو اعلان', 'فعال سازی اعلان')) or
            n in {'خبرم کن', 'بهم خبر بده', 'اعلان آزاد شدن وقت', 'اگر آزاد شد خبر بده'}):
        return None
    owner = current_owner()
    store = assistant.store
    if not owner:
        return _reply("هیچ نوبتی را تغییر ندادم. در این مسیر نمی‌توانم اعلان فهرست انتظار را فعال کنم. "
                      "از گفت‌وگوی خصوصی با منشی در تلگرام یا چت اصلی دمو استفاده کنید.")
    if stop or n in LIST:
        from .watch import AvailabilityWatch
        watch = AvailabilityWatch(store)
        if stop:
            clear_preview(store)
            count = watch.cancel(owner)
            return _reply(("اعلان‌های انتظار لغو شدند." if count else "اعلان فعالی برای لغو ندارید.") +
                          " نوبت‌های ثبت‌شده تغییر نکردند.", watch_active=False)
        active = watch.active(owner)
        if not active:
            return _reply("اعلان فعالی ندارید. " + HELP, watch_active=False)
        names = {s['id']: s['name'] for s in assistant._services()}
        items = []
        for row in active:
            period = _label(names.get(row['service_id'], 'خدمت'), row['day'], row['start'] or '00:00', row['end'] or '23:59')
            if row.get('date_to') and row['date_to'] != row['day']:
                period += ' تا روز ' + jalali_label(row['date_to'])
            items.append(period)
        return _reply("اعلان‌های فعال شما\n" + "\n".join(items) +
                      "\nبرای توقف همه، «لغو اعلان» را بفرستید.", watch_active=True)
    if code:
        return _confirm(assistant, owner, code[1])
    clear_preview(store)
    if n.startswith(('تایید اعلان','لغو اعلان')) or re.search(r'(?:نکن|نمی خوام|نمیخوام|نده|نفرست|لغو نوبت|لغو رزرو)', n):
        return _reply("نوبت و اعلان‌ها تغییری نکردند. برای توقف همه «لغو اعلان» و برای دیدن آن‌ها «اعلان‌های من» را بفرستید.")
    services = assistant._services()
    prev = state.get('booking') or {}
    hint = state.get('watch_offer') or {}
    if hint.get('until', 0) <= assistant._now().timestamp():
        hint = {}
    service = assistant._match_service(n, services)
    day = assistant._date(n)
    explicit = bool(service or day)
    if not service:
        previous = hint.get('service_id') or prev.get('service_id') or (state.get('service_quote') or {}).get('id')
        service = next((s for s in services if s['id'] == previous), None)
    if not day and not re.search(r'امروز|فردا|دیروز|هفته|ماه|شنبه|جمعه|\d+[/.-]\d+', n):
        day = hint.get('day') or prev.get('day')
    if not service or not day:
        return _reply("برای فهرست انتظار، نام یک خدمت و یک روز مشخص را در یک پیام بفرستید. " + HELP)
    req = time_request(n)
    if not (req.wanted or req.label) and not explicit and hint:
        req = TimeRequest(**hint['request'])
    if re.search(r'ساعت\s*\d', n) and not req.wanted and not req.label:
        return _reply("ساعت را به شکل «۱۶:۳۰» بنویسید. " + HELP)
    try:
        start, end = _range(req)
    except ValueError:
        return _reply("بازهٔ ساعت معتبر نیست. " + HELP)
    today = assistant._now().date()
    if not today.isoformat() <= str(day) <= (today + timedelta(days=store.settings()['booking_max_days'])).isoformat():
        return _reply("این روز در محدودهٔ رزرو نیست. " + HELP)
    staff = next((s for s in store.list_staff(True) if normalize(s['name']).lower() in n), None)
    staff_id = staff['id'] if staff else None
    if not staff_id and not explicit:
        staff_id = hint.get('staff_id') or prev.get('staff_id')
    if 'متخصص' in n and not staff_id and 'هر متخصص' not in n:
        return _reply("نام متخصص مشخص نیست. " + HELP)
    staff_name = next((s['name'] for s in store.list_staff(True) if s['id'] == staff_id), '')
    details = dict(service_id=service['id'], day=str(day), start=start, end=end, staff_id=staff_id)
    label = _label(service['name'], str(day), start, end, staff_name or 'هر متخصص آزاد')
    code = str(10000 + secrets.randbelow(90000))
    store.set_session(_pending_key(owner), dict(code=code, details=details, label=label, name=service['name'],
                                               until=assistant._now().timestamp() + 600))
    return _reply(f"فهرست انتظار برای {label}\nبرای یک پیام هنگام آزاد شدن وقت، «تایید اعلان {_fa(code)}» را تا ۱۰ دقیقهٔ دیگر بفرستید. "
                  "هیچ نوبتی ثبت یا لغو نمی‌شود.", watch_confirm=code)
