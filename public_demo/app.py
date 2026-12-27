"""Public, per-visitor demo API. No original manager API is mounted."""
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
import asyncio
import json
import logging
import secrets
import sqlite3
import time
import uuid
from . import alerts
from salon.watch_chat import watch_route
from datetime import timedelta

from fastapi import FastAPI, Request, Response, HTTPException, UploadFile, File, Form
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from salon.api import (StrictBody, CustomerBody, AppointmentBody, AppointmentUpdate,
                       ChatBody, ServiceBody, StaffBody)
from salon.store import NotFound, normalize_phone, normalize_text
from .config import ROOT, from_environment
from .seed import NOTICE
from .state import Registry, CapacityError, extract_pdf, stamp

COOKIE = 'aionex_demo_session'


class KnowledgeText(StrictBody):
    name: str = Field(min_length=1, max_length=180)
    text: str = Field(min_length=1, max_length=100_000)
    consent: bool = False


class DemoChatBody(ChatBody):
    consent: bool = False


class ConsentFlag(StrictBody):
    consent: bool = False


class ConsentBody(StrictBody):
    accepted: bool


class SaleBody(StrictBody):
    customer_id: int | None = None
    customer_name: str = Field(default='', max_length=120)
    title: str = Field(min_length=1, max_length=200)
    amount_toman: int = Field(ge=0, le=1_000_000_000_000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=100)


class SaleUpdate(StrictBody):
    customer_name: str | None = Field(default=None, max_length=120)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    amount_toman: int | None = Field(default=None, ge=0, le=1_000_000_000_000)


def create_app(config=None, *, assistant_factory=None):
    config = config or from_environment()
    registry = Registry(config, assistant_factory=assistant_factory)
    rate = {}

    async def cleanup_once():
        await asyncio.to_thread(registry.prune)
        gateway = getattr(app.state, 'telegram', None)
        if gateway:
            await asyncio.to_thread(gateway.prune)

    @asynccontextmanager
    async def lifespan(app):
        async def cleanup():
            while True:
                await asyncio.sleep(60)
                try:
                    await cleanup_once()
                except Exception:
                    logging.getLogger(__name__).warning('Demo cleanup will retry')
        cleanup_task = asyncio.create_task(cleanup())
        gateway = getattr(app.state, 'telegram', None)
        if gateway and getattr(app.state, 'telegram_enabled', False):
            try:
                await gateway.start(consent=True)
            except Exception:
                logging.getLogger(__name__).warning('Demo Telegram startup unavailable')
        watch_task = asyncio.create_task(alerts.loop(registry, gateway))
        try:
            with registry.keep_open():
                yield
        finally:
            watch_task.cancel()
            await asyncio.gather(watch_task, return_exceptions=True)
            cleanup_task.cancel()
            try:
                await cleanup_task
            except asyncio.CancelledError:
                pass
            if gateway:
                await gateway.stop()
            ai_gateway = getattr(app.state, 'ai_gateway', None)
            if ai_gateway:
                await asyncio.to_thread(ai_gateway.close)
            registry.prune()

    app = FastAPI(title='AIONEX isolated public demo', docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    app.state.registry = registry
    app.state.config = config
    app.state.telegram = None
    app.state.telegram_enabled = False
    app.state.cleanup_once = cleanup_once

    def decorate(response, api=False):
        response.headers.update({
            'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
            'Referrer-Policy': 'no-referrer', 'Permissions-Policy': 'microphone=(), camera=()',
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
        })
        if api:
            response.headers['Cache-Control'] = 'no-store, private'
        return response

    def error(message, code):
        return decorate(JSONResponse({'detail': message}, code), True)

    @app.middleware('http')
    async def boundary(request, call_next):
        path = request.scope['path']
        if request.method == 'GET' and (path == config.base_path or (not config.secure_cookies and path == '/')):
            return decorate(RedirectResponse(config.base_path + '/'))
        # Supports both a strip-prefix Nginx proxy and local /demo/ URLs.
        if path == config.base_path or path.startswith(config.base_path + '/'):
            path = path[len(config.base_path):] or '/'
            request.scope['path'] = path
            request.scope['raw_path'] = path.encode('utf-8')
        is_api = path.startswith('/api/')
        host_header = request.headers.get('host', '')
        try:
            host = urlsplit('http://' + host_header).hostname
        except ValueError:
            host = None
        if host not in config.allowed_hosts:
            return error('میزبان درخواست معتبر نیست.', 403)
        origin = request.headers.get('origin')
        local_origin = request.url.scheme + '://' + host_header
        valid_origins = {config.public_origin}
        if host in {'127.0.0.1', 'localhost', 'testserver'}:
            valid_origins.add(local_origin)
        if origin and origin not in valid_origins:
            return error('مبدأ درخواست معتبر نیست.', 403)
        if request.headers.get('sec-fetch-site') == 'cross-site' and is_api:
            return error('درخواست بین‌سایتی مجاز نیست.', 403)
        try:
            declared = int(request.headers.get('content-length') or 0)
            if declared < 0:
                raise ValueError()
        except ValueError:
            return error('اندازهٔ درخواست معتبر نیست.', 400)
        if declared > config.max_body_bytes:
            return error('حجم درخواست بیش از سقف آزمایش است.', 413)
        if request.method not in {'GET', 'HEAD'}:
            pieces, length = [], 0
            async for piece in request.stream():
                length += len(piece)
                if length > config.max_body_bytes:
                    return error('حجم درخواست بیش از سقف آزمایش است.', 413)
                pieces.append(piece)
            request._body = b''.join(pieces)
        if is_api:
            token = request.cookies.get(COOKIE, '')
            tenant = registry.resolve(token)
            request.state.tenant = tenant
            if path != '/api/bootstrap':
                if not tenant:
                    return error('نشست آزمایش پایان یافته است؛ صفحه را تازه‌سازی کنید.', 401)
                if request.method not in {'GET', 'HEAD'}:
                    csrf = registry.csrf(token)
                    if not csrf or not secrets.compare_digest(request.headers.get('x-csrf-token', ''), csrf):
                        return error('درخواست معتبر نیست؛ صفحه را تازه‌سازی کنید.', 403)
                window = int(time.time() // 60)
                bucket = rate.get(tenant.id, (window, 0))
                count = bucket[1] if bucket[0] == window else 0
                if count >= 120:
                    return error('تعداد درخواست‌ها زیاد است؛ یک دقیقه صبر کنید.', 429)
                rate[tenant.id] = (window, count + 1)
                if len(rate) > config.max_sessions * 2:
                    rate.clear()
                if request.method not in {'GET', 'HEAD', 'DELETE'} and registry.storage_size(tenant) >= config.max_tenant_bytes and path not in {'/api/demo/reset', '/api/demo/consent'}:
                    return error('فضای آزمایش پر شده است؛ سندی را حذف یا آزمایش را بازنشانی کنید.', 413)
        try:
            t = getattr(request.state, 'tenant', None)
            if t:
                with registry.lease(t):
                    response = await call_next(request)
            else:
                response = await call_next(request)
        except Exception:
            logging.getLogger(__name__).warning('Demo request failed safely')
            return error('پردازش درخواست ممکن نشد؛ دوباره تلاش کنید.', 500)
        return decorate(response, is_api)

    @app.exception_handler(CapacityError)
    async def capacity_error(request, exc):
        return error(str(exc), 429)

    @app.exception_handler(NotFound)
    async def not_found(request, exc):
        return error('رکورد در این آزمایش پیدا نشد.', 404)

    @app.exception_handler(ValueError)
    async def bad_value(request, exc):
        # Only validation errors from owned code are returned; never provider text.
        return error(str(exc)[:400], 400)

    @app.exception_handler(sqlite3.Error)
    async def database_error(request, exc):
        return error('ذخیره‌سازی موقتاً در دسترس نیست؛ دوباره تلاش کنید.', 503)

    @app.exception_handler(RequestValidationError)
    async def invalid_body(request, exc):
        return error('اطلاعات فرم معتبر نیست؛ فیلدها را بررسی کنید.', 422)

    def tenant(request):
        return request.state.tenant

    def require_consent(t, accepted=False):
        if accepted:
            registry.set_consent(t, True)
        if not t.store.get_session('demo:consent').get('accepted'):
            raise HTTPException(403, 'ابتدا شیوهٔ پردازش داده‌های آزمایشی را تأیید کنید.')

    def integration_status(t):
        runner = getattr(app.state, 'telegram', None)
        telegram = runner.status() if runner else {'running': False, 'configured': False}
        return {'telegram': {**telegram, 'username': config.telegram_username, 'source': 'public_demo', 'linked': registry.linked_telegram(t.id) is not None},
                'openai': {'configured': bool(getattr(getattr(app.state, 'ai_gateway', None), 'configured', False)), 'model': 'budgeted-demo', 'verified': False},
                'calendar': t.calendar.status(), 'voice': {'configured': False, 'status': 'disabled_in_demo'},
                'training': {'status': 'disabled_in_demo'}}

    def status(t):
        result = {'demo': True, 'expires_at': stamp(t.expires_at), 'seed_notice': NOTICE,
                  'consent': bool(t.store.get_session('demo:consent').get('accepted')),
                  'telegram': integration_status(t)['telegram'],
                  'limits': {'documents': config.max_documents, 'upload_bytes': config.max_upload_bytes,
                             'text_characters': config.max_text_characters, 'storage_bytes': config.max_tenant_bytes,
                             'ai_calls_per_visitor_day': 12, 'daily_budget_usd': .10, 'monthly_budget_usd': 1.00},
                  'storage_bytes': registry.storage_size(t)}
        budget = getattr(app.state, 'ai_budget', None)
        if budget:
            try:
                result['budget'] = budget.summary()
            except Exception:
                result['budget'] = {'available': False}
        return result

    def bootstrap_payload(t, csrf):
        return {'csrf_token': csrf, 'settings': t.store.settings(), 'services': t.store.list_services(),
                'staff': t.store.list_staff(), 'integrations': integration_status(t), 'demo': {**status(t), **alerts.state(t.store)}}

    def set_cookie(response, value):
        response.set_cookie(COOKIE, value, httponly=True, secure=config.secure_cookies,
                            samesite='strict', max_age=config.ttl_seconds, path=config.base_path)

    def cap(t, table, maximum=None):
        allowed = {'customers', 'appointments', 'services', 'staff', 'demo_sales'}
        if table not in allowed:
            raise ValueError('Invalid record type')
        with t.store.connection() as db:
            count = db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
        if count >= (maximum or config.max_records):
            raise CapacityError('تعداد رکوردهای این آزمایش به سقف رسیده است.')

    def customer_capacity(t, phone):
        normalized = normalize_phone(phone)
        with t.store.connection() as db:
            existing = db.execute('SELECT id FROM customers WHERE phone=?', (normalized,)).fetchone() if normalized else None
        if not existing:
            cap(t, 'customers')

    @app.get('/api/bootstrap')
    def bootstrap(request: Request, response: Response):
        t = tenant(request)
        if t:
            csrf = registry.csrf(request.cookies.get(COOKIE, ''))
        else:
            token, csrf, t = registry.create_session(request.client.host if request.client else 'unknown')
            set_cookie(response, token)
        return bootstrap_payload(t, csrf)

    @app.get('/api/demo/status')
    def demo_status(request: Request):
        return status(tenant(request))

    @app.post('/api/demo/consent')
    def consent(request: Request, body: ConsentBody):
        t = tenant(request)
        registry.set_consent(t, body.accepted)
        return {'accepted': body.accepted}

    @app.post('/api/demo/telegram-link')
    def telegram_link(request: Request, body: ConsentFlag = ConsentFlag()):
        t = tenant(request)
        require_consent(t, body.consent)
        gateway = app.state.telegram
        info = gateway.status() if gateway else {}
        if not (app.state.telegram_enabled and info.get('running') and info.get('verified')
                and config.telegram_username and info.get('username') == config.telegram_username):
            raise HTTPException(503, 'اتصال ربات تلگرام هنوز تأیید نشده است.')
        return registry.issue_link(t.id)

    @app.post('/api/demo/reset')
    def reset(request: Request, response: Response):
        previous = tenant(request)
        token, csrf, t = registry.create_session(request.client.host if request.client else 'unknown')
        registry.invalidate(previous.id)
        set_cookie(response, token)
        return bootstrap_payload(t, csrf)

    @app.get('/api/overview')
    def overview(request: Request, day: str | None = None):
        result = tenant(request).store.overview(day)
        for row in [result['today'], result['tomorrow'], *result['trend']]:
            row.update(appointments=row['reserved'], customers=row['attended_customers'], revenue=row['revenue_toman'], pending=row['reserved'])
        with tenant(request).store.connection() as db:
            sales = db.execute('SELECT COUNT(*) AS count,COALESCE(SUM(amount_toman),0) AS total FROM demo_sales').fetchone()
        result.update(demo_sales_count=sales['count'], demo_sales_total_toman=sales['total'])
        return result

    @app.get('/api/appointments')
    def appointments(request: Request, day: str | None = None):
        return tenant(request).store.list_appointments(day=day)

    @app.post('/api/appointments')
    def create_appointment(request: Request, body: AppointmentBody):
        t = tenant(request)
        with t.lock, t.store.atomic():
            values = body.model_dump(exclude_none=True)
            name, phone = values.pop('customer_name', ''), values.pop('phone', '')
            if values.get('idempotency_key'):
                with t.store.connection() as db:
                    old = db.execute('SELECT id FROM appointments WHERE idempotency_key=?', (values['idempotency_key'],)).fetchone()
                if old:
                    prior = t.store.get_appointment(old['id'])
                    same_customer = str(prior['customer_id']) == str(values.get('customer_id')) if values.get('customer_id') else normalize_text(prior['customer_name']) == normalize_text(name)
                    if not same_customer or str(prior['service_id']) != str(values['service_id']) or prior['start_at_utc'] != t.store._utc(values['start_at']) or (prior['staff_id'] or None) != (values.get('staff_id') or None) or (phone and normalize_phone(phone) != prior['customer_phone']):
                        raise ValueError('شناسهٔ درخواست قبلاً با اطلاعات دیگری استفاده شده است.')
                    return prior
            cap(t, 'appointments')
            if not values.get('customer_id'):
                customer_capacity(t, phone)
                values['customer_id'] = t.store.upsert_customer(name, phone=phone)['id']
            return t.store.create_appointment(**values)

    @app.patch('/api/appointments/{appointment_id}')
    def update_appointment(request: Request, appointment_id: str, body: AppointmentUpdate):
        changes = body.model_dump(exclude_unset=True)
        if 'amount' in changes:
            changes['paid_amount_toman'] = changes.pop('amount')
        return tenant(request).store.update_appointment(appointment_id, **changes)

    @app.get('/api/slots')
    def slots(request: Request, day: str, service_id: str, staff_id: str | None = None):
        return tenant(request).store.available_slots(day, service_id, staff_id)

    @app.get('/api/customers')
    def customers(request: Request, search: str = ''):
        return tenant(request).store.list_customers(search=search[:200], limit=config.max_records)

    @app.post('/api/customers')
    def customer(request: Request, body: CustomerBody):
        t = tenant(request)
        with t.lock, t.store.atomic():
            customer_capacity(t, body.phone)
            return t.store.upsert_customer(**body.model_dump())

    @app.get('/api/services')
    def services(request: Request):
        return tenant(request).store.list_services()

    @app.post('/api/services')
    def service(request: Request, body: ServiceBody):
        t = tenant(request)
        with t.lock:
            values = body.model_dump(exclude_unset=True)
            if not values.get('id') or not any(s['id'] == values['id'] for s in t.store.list_services()):
                cap(t, 'services', 40)
            if 'price' in values:
                values['price_toman'] = values.pop('price')
            return t.store.upsert_service(values)

    @app.get('/api/staff')
    def staff(request: Request):
        return tenant(request).store.list_staff()

    @app.post('/api/staff')
    def save_staff(request: Request, body: StaffBody):
        t = tenant(request)
        with t.lock:
            if not body.id or not any(s['id'] == body.id for s in t.store.list_staff()):
                cap(t, 'staff', 20)
            return t.store.upsert_staff(body.model_dump(exclude_none=True))

    @app.get('/api/settings')
    def settings(request: Request):
        return {**tenant(request).store.settings(), 'telegram_source': 'public_demo'}

    @app.put('/api/settings')
    def update_settings(request: Request, body: dict):
        # No provider, model, token, Telegram lifecycle or global settings allowed.
        return tenant(request).store.update_settings(body)

    async def bounded_chat(t, message, session_id, responder=None, **kwargs):
        if not t.chat_slots.acquire(blocking=False):
            raise HTTPException(429, 'پاسخ پیام قبلی هنوز آماده نشده است؛ کمی صبر کنید.')
        try:
            return await asyncio.to_thread((responder or t.assistant).respond, message, session_id, **kwargs)
        finally:
            t.chat_slots.release()

    @app.post('/api/chat')
    async def manager_chat(request: Request, body: DemoChatBody):
        t = tenant(request)
        require_consent(t, body.consent)
        return await bounded_chat(t, body.message, 'demo-manager', role='manager')

    @app.post('/api/customer-chat')
    async def customer_chat(request: Request, body: DemoChatBody):
        t = tenant(request)
        require_consent(t, body.consent)
        linked = registry.linked_telegram(t.id)
        kwargs = {'role': 'customer', 'telegram_id': linked}
        if getattr(t.assistant, 'supports_channel', False):
            kwargs['channel'] = 'web'
        result = await bounded_chat(t, body.message, 'demo-customer', **kwargs)
        registry.record_interaction(t, body.message, result['answer'], 'telegram' if linked else 'web', linked)
        return result

    @app.post('/api/demo/web-chat')
    async def browser_chat(request: Request, body: DemoChatBody):
        """An offline customer lane: no Telegram account or paid provider needed."""
        t = tenant(request)
        if not body.consent:
            raise HTTPException(403, 'ابتدا با نگهداری پیام آزمایشی موافقت کنید.')
        from .ai import DemoAssistant
        with t.lock:
            if not hasattr(t, 'web_assistant'):
                t.web_assistant = DemoAssistant(t.store, t.knowledge, {}, calendar=t.calendar,
                                               tenant_id=t.id, api_key='')
        with watch_route(alerts.WEB):
            result = await bounded_chat(t, body.message, 'demo-customer', responder=t.web_assistant,
                                        role='customer', channel='web')
        alerts.register(registry, t, alerts.WEB, result)
        registry.record_interaction(t, body.message, result['answer'], 'web')
        return {**result, 'demo_mode': 'local'}

    @app.get('/api/demo/alerts')
    def browser_alerts(request: Request):
        return alerts.state(tenant(request).store)

    @app.post('/api/demo/sample-data')
    def sample_data(request: Request, body: ConsentBody):
        """Only explicit opt-in adds illustrative records, once, in this tenant."""
        if not body.accepted:
            raise HTTPException(400, 'افزودن اطلاعات نمونه باید تأیید شود.')
        t = tenant(request)
        with t.lock, t.store.atomic():
            previous = t.store.get_session('demo:sample-data')
            if previous.get('loaded'):
                return {**previous, 'already_loaded': True}
            for table in ('customers', 'appointments', 'demo_sales'):
                cap(t, table)
            services = [s for s in t.store.list_services() if s.get('active', True)]
            if not services:
                raise ValueError('ابتدا یک خدمت فعال اضافه کنید، سپس اطلاعات نمونه را بسازید.')
            service = services[0]
            slot = None
            for offset in range(1, 8):
                day = (t.store.now() + timedelta(days=offset)).date().isoformat()
                available = t.store.available_slots(day, service['id'])
                if available:
                    slot = available[0]
                    break
            if not slot:
                raise ValueError('در هفتهٔ آینده زمان خالی ندارید؛ ساعت کاری یا نوبت‌ها را بررسی کنید.')
            customer = t.store.upsert_customer('مشتری نمونه — ساختگی', notes='رکورد نمونه؛ شخص واقعی نیست.')
            appointment = t.store.create_appointment(customer['id'], service['id'], slot['start_at'],
                notes='نوبت نمونه؛ رزرو واقعی نیست.', source='sample', idempotency_key='demo-sample-booking')
            t.store.add_message('sample-demo', 'user', 'این گفت‌وگوی نمونه است؛ می‌خواهم خدمات سالن را ببینم.', channel='sample')
            t.store.add_message('sample-demo', 'assistant', 'این یک نمونهٔ ساختگی برای بررسی داشبورد است. برای امتحان واقعی سامانه، از چت داخل سایت استفاده کنید.', channel='sample')
            with t.store.connection(write=True) as db:
                db.execute('INSERT INTO demo_sales VALUES(?,?,?,?,?,?,?,?)',
                    (uuid.uuid4().hex, customer['id'], customer['name'], 'فروش نمونه — بدون پرداخت',
                     400000, 'recorded', stamp(time.time()), 'demo-sample-sale'))
            result = {'loaded': True, 'appointment_id': appointment['id'], 'day': day}
            t.store.set_session('demo:sample-data', result)
            return result

    @app.get('/api/knowledge')
    def knowledge(request: Request):
        return {'documents': tenant(request).knowledge.documents()}

    def knowledge_capacity(t):
        if len(t.knowledge.documents()) >= config.max_documents:
            raise CapacityError('حداکثر ۱۰ سند در هر آزمایش مجاز است؛ یک سند را حذف کنید.')

    @app.post('/api/knowledge/text')
    def knowledge_text(request: Request, body: KnowledgeText):
        t = tenant(request)
        require_consent(t, body.consent)
        with t.lock:
            knowledge_capacity(t)
            return t.knowledge.import_text(body.name, body.text)

    @app.post('/api/knowledge/upload')
    async def knowledge_upload(request: Request, file: UploadFile = File(...), consent: bool = Form(False)):
        t = tenant(request)
        require_consent(t, consent)
        knowledge_capacity(t)
        data = await file.read(config.max_upload_bytes + 1)
        if len(data) > config.max_upload_bytes:
            raise HTTPException(413, 'حداکثر حجم فایل ۲ مگابایت است.')
        name = (file.filename or 'document').replace('\\', '/').split('/')[-1][:180]
        suffix = Path(name).suffix.lower()
        if suffix == '.pdf':
            if not data.startswith(b'%PDF-'):
                raise ValueError('ساختار PDF معتبر نیست.')
            content = await asyncio.to_thread(extract_pdf, data)
        elif suffix in {'.txt', '.md', '.csv', '.json'}:
            try:
                content = data.decode('utf-8-sig')
                if suffix == '.json':
                    json.loads(content)
            except (UnicodeError, json.JSONDecodeError):
                raise ValueError('فایل متنی باید UTF-8 و دارای ساختار معتبر باشد.') from None
        else:
            raise ValueError('فقط PDF متنی، TXT، MD، CSV یا JSON پذیرفته می‌شود.')
        if len(content) > config.max_text_characters:
            raise ValueError('حداکثر متن قابل پذیرش ۱۰۰ هزار نویسه است.')
        def save():
            with t.lock:
                knowledge_capacity(t)
                return t.knowledge.import_text(name, content)
        return await asyncio.to_thread(save)

    @app.delete('/api/knowledge/{document_id}')
    def delete_knowledge(request: Request, document_id: str):
        if not tenant(request).knowledge.delete_document(document_id):
            raise HTTPException(404, 'سند در این آزمایش پیدا نشد.')
        return {'ok': True}

    @app.get('/api/integrations')
    def integrations(request: Request):
        return integration_status(tenant(request))

    @app.post('/api/calendar/sync')
    def calendar_sync(request: Request):
        return tenant(request).calendar.sync()

    @app.get('/api/calendar/month')
    def calendar_month(request: Request, year: int | None = None, month: int | None = None):
        return tenant(request).calendar.month(year, month)

    @app.get('/api/calendar/export.ics')
    def calendar_export(request: Request, start_date: str, end_date: str):
        return Response(tenant(request).calendar.export_ics(start_date, end_date), media_type='text/calendar; charset=utf-8',
                        headers={'Content-Disposition': 'attachment; filename="aionex-demo-calendar.ics"'})

    @app.get('/api/training/status')
    def training_status(request: Request):
        return {'status': 'disabled_in_demo', 'trained': False, 'model_configured': False}

    @app.get('/api/conversations')
    def conversations(request: Request):
        return [{**row, 'id': row['session_id']} for row in tenant(request).store.list_conversations()]

    @app.get('/api/conversations/{conversation_id}')
    def conversation(request: Request, conversation_id: str):
        messages = tenant(request).store.get_messages(conversation_id, limit=200)
        if not messages:
            raise HTTPException(404, 'گفتگو در این آزمایش پیدا نشد.')
        return {'id': conversation_id, 'messages': messages}

    @app.get('/api/leads')
    def leads(request: Request):
        t = tenant(request)
        with t.store.connection() as db:
            rows = [dict(row) for row in db.execute('SELECT id,name,phone,source,status,interested_service,created_at FROM demo_leads ORDER BY created_at DESC')]
        phones = {row['phone'] for row in rows if row['phone']}
        for customer in t.store.list_customers(limit=config.max_records):
            if customer['phone'] and customer['phone'] in phones:
                continue
            rows.append({'id': 'customer:' + str(customer['id']), 'name': customer['name'], 'phone': customer['phone'],
                         'source': 'telegram' if customer.get('telegram_id') else 'dashboard', 'status': 'customer',
                         'interested_service': '', 'created_at': customer['created_at']})
        return rows

    @app.get('/api/sales')
    def sales(request: Request):
        with tenant(request).store.connection() as db:
            return [dict(row) for row in db.execute('SELECT * FROM demo_sales ORDER BY created_at DESC')]

    @app.post('/api/sales')
    def create_sale(request: Request, body: SaleBody):
        t = tenant(request)
        with t.lock:
            values = body.model_dump()
            if body.customer_id is not None:
                values['customer_name'] = t.store.get_customer(body.customer_id)['name']
            with t.store.connection() as db:
                old = db.execute('SELECT * FROM demo_sales WHERE idempotency_key=?', (body.idempotency_key,)).fetchone() if body.idempotency_key else None
            if old:
                if any(old[key] != values[key] for key in ('customer_id', 'customer_name', 'title', 'amount_toman')):
                    raise ValueError('شناسهٔ درخواست فروش قبلاً با اطلاعات دیگری استفاده شده است.')
                return dict(old)
            cap(t, 'demo_sales')
            row = {'id': uuid.uuid4().hex, **values, 'status': 'recorded', 'created_at': stamp(time.time())}
            with t.store.connection(write=True) as db:
                db.execute('INSERT INTO demo_sales(id,customer_id,customer_name,title,amount_toman,status,created_at,idempotency_key) VALUES(:id,:customer_id,:customer_name,:title,:amount_toman,:status,:created_at,:idempotency_key)', row)
            return row

    @app.patch('/api/sales/{sale_id}')
    def update_sale(request: Request, sale_id: str, body: SaleUpdate):
        values = body.model_dump(exclude_unset=True)
        if not values or any(value is None for value in values.values()):
            raise ValueError('فیلدهای ویرایش فروش معتبر نیستند.')
        t = tenant(request)
        with t.lock, t.store.connection(write=True) as db:
            old = db.execute('SELECT * FROM demo_sales WHERE id=?', (sale_id,)).fetchone()
            if not old:
                raise HTTPException(404, 'فروش در این آزمایش پیدا نشد.')
            # Field names are exclusively the strict Pydantic model fields.
            db.execute('UPDATE demo_sales SET ' + ','.join(key + '=?' for key in values) + ' WHERE id=?', (*values.values(), sale_id))
            return dict(db.execute('SELECT * FROM demo_sales WHERE id=?', (sale_id,)).fetchone())

    @app.delete('/api/sales/{sale_id}')
    def delete_sale(request: Request, sale_id: str):
        with tenant(request).store.connection(write=True) as db:
            if not db.execute('DELETE FROM demo_sales WHERE id=?', (sale_id,)).rowcount:
                raise HTTPException(404, 'فروش در این آزمایش پیدا نشد.')
        return {'ok': True}

    @app.get('/')
    def index():
        return FileResponse(ROOT / 'dashboard' / 'index.html', headers={'Cache-Control': 'no-cache'})

    for filename, content_type in [('app.js', 'application/javascript'), ('style.css', 'text/css'), ('demo.js', 'application/javascript'), ('browser-demo.js', 'application/javascript'), ('demo.css', 'text/css'), ('brief.js', 'application/javascript'), ('brief-ui.js', 'application/javascript'), ('brief.css', 'text/css')]:
        def make_static(name, media):
            def static_file():
                path = ROOT / 'dashboard' / name
                if not path.is_file():
                    raise HTTPException(404, 'فایل رابط پیدا نشد.')
                return FileResponse(path, media_type=media, headers={'Cache-Control': 'no-cache'})
            return static_file
        app.add_api_route('/' + filename, make_static(filename, content_type), methods=['GET'])
    app.mount('/assets', StaticFiles(directory=ROOT / 'dashboard' / 'assets', check_dir=False))
    return app
