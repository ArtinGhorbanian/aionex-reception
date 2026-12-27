"""Loopback manager API. All workflows share the same salon store."""
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
import asyncio
import secrets
import sqlite3
import time
import threading

from fastapi import FastAPI, Request, Response, UploadFile, File, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field, ConfigDict

from .config import ROOT, load_config, save_connections
from .voice import create_session
from .auth import OperatorAccounts, AuthFailure, OPERATIONAL_SETTINGS, operational_payload, receptionist_allowed


class StrictBody(BaseModel):
    model_config = ConfigDict(extra='forbid')


class CustomerBody(StrictBody):
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(default='', max_length=40)
    notes: str = Field(default='', max_length=2000)


class ReviewedService(StrictBody):
    name: str = Field(min_length=1, max_length=200)
    duration_minutes: int = Field(ge=5, le=720, strict=True)
    price_toman: int | None = Field(ge=0, le=10**12, strict=True)
    buffer_after_minutes: int = Field(ge=0, le=240, strict=True)
    allowed_staff_ids: list[str] = Field(max_length=200)


class AppointmentBody(StrictBody):
    customer_id: str | int | None = None
    customer_name: str = Field(default='', max_length=120)
    phone: str = Field(default='', max_length=40)
    service_id: str | int
    start_at: str = Field(min_length=10, max_length=60)
    staff_id: str | int | None = None
    notes: str = Field(default='', max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=100)
    expected_service: ReviewedService | None = None


class AppointmentUpdate(StrictBody):
    status: Literal['scheduled', 'confirmed', 'arrived', 'completed', 'cancelled', 'no_show'] | None = None
    amount: int | None = Field(default=None, ge=0, le=10**12)
    paid_amount_toman: int | None = Field(default=None, ge=0, le=10**12)
    start_at: str | None = None
    staff_id: str | int | None = None
    notes: str | None = Field(default=None, max_length=2000)


class ChatBody(StrictBody):
    message: str = Field(min_length=1, max_length=6000)
    session_id: str = Field(default='manager', min_length=1, max_length=100, pattern=r'^[\w-]+$')
    input_source: Literal['text', 'voice'] = 'text'


class KnowledgeText(StrictBody):
    name: str = Field(min_length=1, max_length=180)
    text: str = Field(min_length=1, max_length=1_000_000)


class ServiceBody(StrictBody):
    id: str | None = Field(default=None, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    duration_minutes: int = Field(default=60, ge=5, le=720)
    buffer_after_minutes: int = Field(default=0, ge=0, le=240, strict=True)
    allowed_staff_ids: list[str] = Field(default_factory=list, max_length=200)
    price_toman: int | None = Field(default=None, ge=0, le=10**12)
    price: int | None = Field(default=None, ge=0, le=10**12)
    category: str = Field(default='', max_length=200)
    description: str = Field(default='', max_length=4000)
    active: bool = True


class StaffBody(StrictBody):
    id: str | None = Field(default=None, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    role: str = Field(default='', max_length=200)
    active: bool = True


class VoiceBody(StrictBody):
    sdp: str = Field(min_length=3, max_length=100_000)


class LiveChatModeBody(StrictBody):
    mode: Literal['auto', 'manual']
    reason: str = Field(default='', max_length=500)
    notify_customer: bool = True


class LiveChatMessageBody(StrictBody):
    text: str = Field(min_length=1, max_length=4000)
    request_id: str = Field(min_length=16, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')


class LiveChatNoteBody(StrictBody):
    text: str = Field(min_length=1, max_length=2000)


class LiveChatDeliveryBody(StrictBody):
    request_id: str = Field(min_length=16, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')


class LiveChatReadBody(StrictBody):
    through_id: int = Field(ge=0)


class LiveChatResolveBody(StrictBody):
    pass


class SetupBody(StrictBody):
    password: str = Field(min_length=12, max_length=128)


class LoginBody(StrictBody):
    role: Literal['manager', 'receptionist']
    password: str = Field(min_length=1, max_length=128)


class PasswordBody(SetupBody):
    current_password: str = Field(min_length=1, max_length=128)


def create_app(config=None, start_bot=False):
    from .store import Store, PermissionDenied
    from .knowledge import KnowledgeBase
    from .assistant import Assistant
    from .telegram import TelegramRunner
    from .local_calendar import LocalCalendar
    from .operations import BackupManager, readiness

    config = config or load_config()
    config.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(config.data_dir / 'salon.db')
    accounts = OperatorAccounts(store)
    instance_id = store.settings()['instance_id']
    knowledge = KnowledgeBase(config.data_dir / 'knowledge.db')
    calendar = LocalCalendar(store, config)
    assistant = Assistant(store, knowledge, config, calendar=calendar)
    backups = BackupManager(store, knowledge, config.data_dir)
    telegram = TelegramRunner(assistant, config)
    sessions = {}
    session_lock = threading.RLock()
    voice_requests = {}
    booking_lock = threading.RLock()

    @asynccontextmanager
    async def lifespan(app):
        if start_bot and not app.state.config.offline:
            try:
                await app.state.telegram.start()
            except ValueError:
                # Keep the dashboard available to inspect and retry a failed connection.
                pass
        watcher = asyncio.create_task(telegram.watch_loop(), name='waitlist')
        try:
            yield
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            await app.state.telegram.stop()

    app = FastAPI(title='مدیریت سالن زیبایی', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.config = config
    app.state.store = store
    app.state.knowledge = knowledge
    app.state.assistant = assistant
    app.state.calendar = calendar
    app.state.telegram = telegram
    app.state.live_chat = assistant.live_chat
    app.state.backups = backups
    app.state.accounts = accounts
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    @app.middleware('http')
    async def local_session(request, call_next):
        host = request.headers.get('host', '')
        try:
            hostname = urlsplit('http://' + host).hostname
        except ValueError:
            hostname = ''
        if hostname not in {'127.0.0.1', 'localhost', '::1', 'testserver'}:
            return JSONResponse({'detail': 'این داشبورد فقط از رایانهٔ مدیر در دسترس است.'}, 403)
        origin = request.headers.get('origin')
        if origin and origin != 'http://' + host:
            return JSONResponse({'detail': 'مبدأ درخواست معتبر نیست.'}, 403)
        try:
            body_length = int(request.headers.get('content-length') or 0)
        except ValueError:
            return JSONResponse({'detail': 'اندازه درخواست معتبر نیست.'}, 400)
        if body_length > 10 * 1024 * 1024:
            return JSONResponse({'detail': 'حجم فایل باید کمتر از ۱۰ مگابایت باشد.'}, 413)
        public_state = request.url.path in {'/api/bootstrap', '/api/auth/state'} and request.method in {'GET', 'HEAD'}
        public_action = request.url.path in {'/api/auth/setup', '/api/auth/login'} and request.method == 'POST'
        request.state.operator = None
        if request.url.path.startswith('/api/') and not public_state:
            sid = request.cookies.get('salon_session', '')
            with session_lock:
                session = sessions.get(sid)
            if not session or session['expires'] < time.time():
                return JSONResponse({'detail': 'نشست پایان یافته؛ دوباره وارد شوید.', 'code': 'session_expired'}, 401)
            if request.method not in {'GET', 'HEAD'} and not secrets.compare_digest(request.headers.get('x-csrf-token', ''), session['csrf']):
                return JSONResponse({'detail': 'نشست مدیریت معتبر نیست؛ صفحه را تازه‌سازی کنید.', 'code': 'csrf_stale'}, 403)
            if not public_action:
                if not await asyncio.to_thread(accounts.session_valid, session.get('role'), session.get('version')):
                    return JSONResponse({'detail': 'برای دسترسی به اطلاعات سالن وارد شوید.', 'code': 'authentication_required'}, 401)
                request.state.operator = {'role': session['role'], 'version': session['version']}
                if session['role'] == 'receptionist' and not receptionist_allowed(request.method, request.url.path):
                    return JSONResponse({'detail': 'این بخش فقط در دسترس مدیر سالن است.', 'code': 'role_forbidden'}, 403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Permissions-Policy'] = 'microphone=(self), camera=()'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(ValueError)
    async def bad_value(request, exc):
        return JSONResponse({'detail': str(exc)}, 400)

    @app.exception_handler(AuthFailure)
    async def bad_login(request, exc):
        headers = {'Retry-After': str(exc.retry_after)} if exc.retry_after else {}
        return JSONResponse({'detail': str(exc), 'code': 'login_throttled' if exc.retry_after else 'invalid_credentials'},
                            429 if exc.retry_after else 401, headers=headers)

    @app.exception_handler(PermissionDenied)
    async def forbidden_record(request, exc):
        return JSONResponse({'detail': str(exc), 'code': 'role_forbidden'}, 403)

    @app.exception_handler(RequestValidationError)
    async def bad_body(request, exc):
        return JSONResponse({'detail': 'اطلاعات فرم کامل یا معتبر نیست؛ فیلدهای مشخص‌شده را بررسی کنید.', 'fields': [str(e['loc'][-1]) for e in exc.errors()]}, 422)

    @app.exception_handler(sqlite3.IntegrityError)
    async def conflict(request, exc):
        return JSONResponse({'detail': 'این اطلاعات با یک رکورد موجود تداخل دارد؛ صفحه را تازه‌سازی کنید.'}, 409)

    def integration_status():
        cfg = app.state.config
        return {
            'openai': {'configured': bool(cfg.openai_api_key), 'model': cfg.consultation_model, 'source': cfg.credential_source, 'verified': False},
            'telegram': {**app.state.telegram.status(), 'configured': bool(cfg.telegram_token), 'source': cfg.telegram_source},
            'calendar': app.state.calendar.status(),
            'voice': {'configured': bool(cfg.openai_api_key), 'model': cfg.realtime_model, 'transcription_model': cfg.transcription_model, 'status': 'ready' if cfg.openai_api_key else 'unconfigured'},
            'training': {'status': 'not_trained', 'model': cfg.fine_tuned_model or None},
            'consultation': {'model': cfg.consultation_model, 'strategy': 'reviewed_answers_with_topic_classifier',
                             'budget': app.state.assistant.consultation.budget.status()},
        }

    def calendar_enabled():
        status = app.state.calendar.status()
        return bool(status.get('authorized') and status.get('last_sync_at'))

    def sync_committed_appointment(appointment):
        if not calendar_enabled():
            return appointment
        try:
            result = app.state.calendar.push_appointment(appointment['id'])
            if not result.get('synced'):
                raise ValueError('calendar_not_synced')
        except Exception:
            store.mark_calendar_sync(appointment['id'], 'error')
            appointment = store.get_appointment(appointment['id'])
            appointment['warning'] = 'نوبت در سالن ثبت شده است؛ همگام‌سازی تقویم کامل نشد. دوباره همگام‌سازی کنید.'
            return appointment
        return store.get_appointment(appointment['id'])

    def auth_payload(session):
        authenticated = accounts.session_valid(session.get('role'), session.get('version'))
        return {**accounts.status(), 'authenticated': authenticated,
                'role': session.get('role') if authenticated else None,
                'username': session.get('role') if authenticated else None}

    def replace_session(request, response, operator=None):
        with session_lock:
            old_sid = request.cookies.get('salon_session')
            sessions.pop(old_sid, None)
            voice_requests.pop(old_sid, None)
            sid = secrets.token_urlsafe(32)
            session = {'csrf': secrets.token_urlsafe(32), 'expires': time.time() + 12 * 3600, **(operator or {})}
            sessions[sid] = session
        response.set_cookie('salon_session', sid, httponly=True, samesite='strict', max_age=12*3600)
        return {'csrf_token': session['csrf'], 'auth': auth_payload(session), 'instance_id': instance_id}

    @app.get('/api/bootstrap')
    @app.get('/api/auth/state')
    def bootstrap(request: Request, response: Response):
        sid = request.cookies.get('salon_session')
        with session_lock:
            for old in [key for key, val in sessions.items() if val['expires'] < time.time()]:
                sessions.pop(old, None)
                voice_requests.pop(old, None)
            session = sessions.get(sid)
            if not session:
                if len(sessions) >= 64:
                    # Anonymous page visits should not evict active operators.
                    candidates = [key for key, val in sessions.items() if not val.get('role')] or list(sessions)
                    oldest = min(candidates, key=lambda key: sessions[key]['expires'])
                    sessions.pop(oldest, None)
                    voice_requests.pop(oldest, None)
                sid = secrets.token_urlsafe(32)
                session = {'csrf': secrets.token_urlsafe(32), 'expires': time.time() + 12 * 3600}
                sessions[sid] = session
        response.set_cookie('salon_session', sid, httponly=True, samesite='strict', max_age=12*3600)
        data = {'csrf_token': session['csrf'], 'auth': auth_payload(session), 'instance_id': instance_id,
                'runtime': {'offline': bool(app.state.config.offline),
                            'telegram_running': bool(app.state.telegram.status().get('running'))}}
        if not data['auth']['authenticated'] or request.url.path == '/api/auth/state':
            return data
        settings = store.settings()
        if data['auth']['role'] == 'receptionist':
            settings = {key: value for key, value in settings.items() if key in OPERATIONAL_SETTINGS}
        data.update(settings=settings, services=store.list_services(), staff=store.list_staff())
        if data['auth']['role'] == 'manager':
            data['integrations'] = integration_status()
        return data

    @app.post('/api/auth/setup')
    def setup_manager(request: Request, response: Response, body: SetupBody):
        operator = accounts.setup(body.password)
        return replace_session(request, response, operator)

    @app.post('/api/auth/login')
    def login(request: Request, response: Response, body: LoginBody):
        operator = accounts.authenticate(body.role, body.password)
        return replace_session(request, response, operator)

    @app.post('/api/auth/logout')
    def logout(request: Request, response: Response, body: LiveChatResolveBody):
        return replace_session(request, response)

    @app.post('/api/auth/change-password')
    def change_password(request: Request, response: Response, body: PasswordBody):
        operator = accounts.authenticate(request.state.operator['role'], body.current_password)
        operator = accounts.change_password(operator['role'], body.password, expected_version=operator['version'])
        return replace_session(request, response, operator)

    @app.post('/api/auth/receptionist-password')
    def receptionist_password(request: Request, body: PasswordBody):
        accounts.authenticate('manager', body.current_password)
        accounts.set_receptionist(body.password)
        return {'ok': True, 'auth': {**accounts.status(), 'authenticated': True, 'role': 'manager', 'username': 'manager'}}

    @app.post('/api/auth/receptionist-disable')
    def receptionist_disable(body: LiveChatResolveBody):
        accounts.disable_receptionist()
        return {'ok': True, 'auth': {**accounts.status(), 'authenticated': True, 'role': 'manager', 'username': 'manager'}}

    def for_operator(request, value):
        return operational_payload(value) if request.state.operator['role'] == 'receptionist' else value

    @app.get('/api/reception/overview')
    def reception_overview():
        return {**operational_payload(store.overview()), 'live_chats': app.state.live_chat.counts()}

    @app.get('/api/overview')
    def overview(day: str | None = None):
        result = store.overview(day)
        for stats in [result['today'], result['tomorrow'], *result['trend']]:
            stats.update(appointments=stats['reserved'], customers=stats['attended_customers'], revenue=stats['revenue_toman'], pending=stats['reserved'])
        return result

    @app.get('/api/appointments')
    def appointments(request: Request, day: str | None = None):
        return for_operator(request, store.list_appointments(day=day))

    @app.post('/api/appointments')
    def create_appointment(request: Request, body: AppointmentBody):
        with booking_lock:
            return for_operator(request, persist_appointment(body))

    def persist_appointment(body):
        values = body.model_dump(exclude_none=True)
        if body.expected_service is not None:
            values['expected_service'] = body.expected_service.model_dump()
        name = values.pop('customer_name', '')
        phone = values.pop('phone', '')
        if values.get('idempotency_key'):
            with store.connection() as db:
                existing = db.execute('SELECT id FROM appointments WHERE idempotency_key=?', (values['idempotency_key'],)).fetchone()
            if existing:
                from .store import normalize_text, normalize_phone
                prior = store.get_appointment(existing['id'])
                same_customer = str(prior['customer_id']) == str(values.get('customer_id')) if values.get('customer_id') else normalize_text(prior['customer_name']) == normalize_text(name)
                if (not same_customer or str(prior['service_id']) != str(values['service_id'])
                        or prior['start_at_utc'] != store._utc(values['start_at'])
                        or (prior['staff_id'] or None) != (values.get('staff_id') or None)
                        or (phone and normalize_phone(phone) != prior['customer_phone'])):
                    raise ValueError('این درخواست قبلاً با اطلاعات دیگری ثبت شده است؛ فرم را تازه‌سازی کنید.')
                return sync_committed_appointment(prior) if prior['calendar_sync_status'] in {'pending', 'error', 'local'} else prior
        if calendar_enabled():
            sync_result = app.state.calendar.sync()
            if sync_result.get('complete') is False:
                raise ValueError('اطلاعات تقویم کامل خوانده نشد؛ ابتدا همگام‌سازی را دوباره انجام دهید.')
        if not values.get('customer_id'):
            if not name.strip():
                raise ValueError('نام مشتری را وارد کنید.')
            customer = store.upsert_customer(name, phone=phone)
            values['customer_id'] = customer['id']
        appointment = store.create_appointment(**values)
        return sync_committed_appointment(appointment)

    @app.patch('/api/appointments/{appointment_id}')
    def update_appointment(request: Request, appointment_id: str, body: AppointmentUpdate):
        changes = body.model_dump(exclude_unset=True)
        if request.state.operator['role'] == 'receptionist' and {'amount', 'paid_amount_toman'} & changes.keys():
            raise HTTPException(403, 'ثبت یا تغییر پرداخت فقط در دسترس مدیر است.')
        if 'amount' in changes:
            changes['paid_amount_toman'] = changes.pop('amount')
        appointment = store.update_appointment(appointment_id, operator_role=request.state.operator['role'], **changes)
        return for_operator(request, sync_committed_appointment(appointment))

    @app.get('/api/slots')
    def slots(day: str, service_id: str, staff_id: str | None = None,
              appointment_id: str | None = Query(default=None, max_length=100)):
        return store.available_slots(day, service_id, staff_id, appointment_id=appointment_id)

    @app.get('/api/customers')
    def customers(request: Request, search: str = ''):
        return for_operator(request, store.list_customers(search=search[:200]))

    @app.post('/api/customers')
    def create_customer(request: Request, body: CustomerBody):
        return for_operator(request, store.upsert_customer(**body.model_dump()))

    @app.get('/api/services')
    def services():
        return store.list_services()

    @app.post('/api/services')
    def service(body: ServiceBody):
        values = body.model_dump(exclude_unset=True)
        if 'price' in values:
            values['price_toman'] = values.pop('price')
        return store.upsert_service(values)

    @app.get('/api/staff')
    def staff():
        return store.list_staff()

    @app.post('/api/staff')
    def save_staff(body: StaffBody):
        return store.upsert_staff(body.model_dump(exclude_none=True))

    @app.get('/api/settings')
    def settings():
        return {**store.settings(), 'telegram_source': app.state.config.telegram_source}

    @app.put('/api/settings')
    async def update_settings(body: dict):
        connection_names = {'telegram_source', 'chat_model', 'fine_tuned_model', 'realtime_model'}
        connection_values = {key: body.pop(key) for key in list(body) if key in connection_names}
        if body:
            await asyncio.to_thread(store.validate_settings, body)
        if connection_values:
            async with app.state.telegram.connection_change():
                if app.state.telegram.status().get('running'):
                    raise ValueError('برای تغییر اتصال، ابتدا بات را متوقف کنید.')
                app.state.config = await asyncio.to_thread(save_connections, app.state.config, connection_values)
                app.state.assistant.update_config(app.state.config)
                app.state.telegram.config = app.state.config
                app.state.calendar = LocalCalendar(store, app.state.config)
                app.state.assistant.calendar = app.state.calendar
        if body:
            await asyncio.to_thread(store.update_settings, body)
        return {**(await asyncio.to_thread(store.settings)), 'telegram_source': app.state.config.telegram_source}

    @app.post('/api/chat')
    async def manager_chat(body: ChatBody):
        return await asyncio.to_thread(app.state.assistant.respond, body.message, 'manager-' + body.session_id, role='manager')

    def live_conversation(conversation_id):
        try:
            conversation = app.state.live_chat.get_conversation(conversation_id)
        except ValueError:
            raise HTTPException(404, 'گفتگو پیدا نشد.') from None
        if not conversation:
            raise HTTPException(404, 'گفتگو پیدا نشد.')
        return conversation

    @app.get('/api/live-chats')
    def live_chats(q: str = Query(default='', max_length=200),
                   mode: Literal['auto', 'manual'] | None = None,
                   attention: bool | None = None,
                   limit: int = Query(default=100, ge=1, le=100)):
        return {'conversations': app.state.live_chat.list_conversations(
            search=q, mode=mode, needs_attention=attention, limit=limit),
            'stats': app.state.live_chat.counts()}

    @app.get('/api/live-chats/{conversation_id}')
    def live_chat_detail(request: Request, conversation_id: int, after_id: int | None = Query(default=None, ge=0),
                         before_id: int | None = Query(default=None, ge=1),
                         limit: int = Query(default=100, ge=1, le=100)):
        live_conversation(conversation_id)
        if after_id is not None and before_id is not None:
            raise ValueError('فقط یکی از جهت‌های دریافت پیام را انتخاب کنید.')
        return for_operator(request, app.state.live_chat.detail(conversation_id, after_id=after_id, before_id=before_id, limit=limit))

    @app.post('/api/live-chats/{conversation_id}/read')
    def live_chat_read(conversation_id: int, body: LiveChatReadBody):
        live_conversation(conversation_id)
        return {'conversation': app.state.live_chat.mark_read(conversation_id, body.through_id)}

    @app.put('/api/live-chats/{conversation_id}/mode')
    async def live_chat_mode(conversation_id: int, body: LiveChatModeBody):
        await asyncio.to_thread(live_conversation, conversation_id)
        return await app.state.telegram.set_chat_mode(conversation_id, body.mode,
            reason=body.reason, notify_customer=body.notify_customer)

    @app.post('/api/live-chats/{conversation_id}/messages')
    async def live_chat_send(conversation_id: int, body: LiveChatMessageBody):
        await asyncio.to_thread(live_conversation, conversation_id)
        if not body.text.strip():
            raise ValueError('متن پیام را بنویسید.')
        return await app.state.telegram.send_manager_message(conversation_id, body.text, body.request_id)

    @app.post('/api/live-chats/{conversation_id}/notes')
    def live_chat_note(conversation_id: int, body: LiveChatNoteBody):
        live_conversation(conversation_id)
        if not body.text.strip():
            raise ValueError('متن یادداشت را بنویسید.')
        return {'message': app.state.live_chat.add_note(conversation_id, body.text)}

    @app.post('/api/live-chats/{conversation_id}/delivery-status')
    async def live_chat_delivery_status(conversation_id: int, body: LiveChatDeliveryBody):
        await asyncio.to_thread(live_conversation, conversation_id)
        return await app.state.telegram.check_manager_delivery(conversation_id, body.request_id)

    @app.post('/api/live-chats/{conversation_id}/resolve')
    def live_chat_resolve(conversation_id: int, body: LiveChatResolveBody):
        live_conversation(conversation_id)
        return {'conversation': app.state.live_chat.resolve_attention(conversation_id)}

    @app.get('/api/knowledge')
    def documents():
        return {'documents': knowledge.documents()}

    @app.post('/api/knowledge/text')
    def knowledge_text(body: KnowledgeText):
        return knowledge.import_text(body.name, body.text)

    @app.post('/api/knowledge/upload')
    async def knowledge_upload(file: UploadFile = File(...)):
        data = await file.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            raise ValueError('حجم سند باید کمتر از ۸ مگابایت باشد.')
        name = (file.filename or 'document').replace('\\', '/').split('/')[-1]
        return await asyncio.to_thread(knowledge.import_file, name, data)

    @app.delete('/api/knowledge/{document_id}')
    def delete_knowledge(document_id: str):
        if not knowledge.delete_document(document_id):
            raise HTTPException(404, 'سند پیدا نشد.')
        return {'ok': True}

    @app.get('/api/integrations')
    def integrations():
        return integration_status()

    @app.get('/api/system/health')
    def system_health():
        return readiness(store, knowledge, app.state.config, app.state.telegram,
                         app.state.live_chat, app.state.assistant.consultation.budget, backups)

    @app.post('/api/system/backups')
    def create_backup(body: LiveChatResolveBody):
        return backups.create()

    @app.get('/api/system/backups/{filename}')
    def download_backup(filename: str):
        try:
            path = backups.resolve(filename)
        except (ValueError, FileNotFoundError):
            raise HTTPException(404, 'نسخهٔ پشتیبان پیدا نشد.') from None
        return FileResponse(path, media_type='application/zip', filename=path.name,
                            headers={'Cache-Control': 'no-store'})

    @app.post('/api/telegram/start')
    async def telegram_start():
        if app.state.config.offline:
            raise ValueError('در حالت آزمایش محلی، اتصال تلگرام غیرفعال است.')
        await app.state.telegram.start()
        return integration_status()

    @app.post('/api/telegram/stop')
    async def telegram_stop():
        await app.state.telegram.stop()
        return integration_status()

    @app.post('/api/calendar/sync')
    async def calendar_sync():
        return await asyncio.to_thread(app.state.calendar.sync)

    @app.get('/api/calendar/month')
    def calendar_month(request: Request, year: int | None = None, month: int | None = None):
        return for_operator(request, app.state.calendar.month(year, month))

    @app.get('/api/calendar/export.ics')
    def calendar_export(start_date: str, end_date: str):
        content = app.state.calendar.export_ics(start_date, end_date)
        return Response(content, media_type='text/calendar; charset=utf-8', headers={
            'Content-Disposition': 'attachment; filename="salon-calendar.ics"', 'Cache-Control': 'no-store'})

    @app.get('/api/training/status')
    def training_status():
        return {
            'status': 'configured_model' if app.state.config.fine_tuned_model else 'not_trained',
            'trained': False,
            'model_configured': bool(app.state.config.fine_tuned_model),
            'model': app.state.config.fine_tuned_model or None,
            'message': 'آموزش وزن مدل اجرا نشده است. ابتدا نمونه‌های صحیح و بازبینی‌شده را آماده کنید؛ دسترسی ارائه‌دهنده نیز لازم است.',
        }

    @app.post('/api/voice/session')
    async def voice_session(request: Request, body: VoiceBody):
        sid = request.cookies.get('salon_session')
        now = time.monotonic()
        if now - voice_requests.get(sid, -1000) < 5:
            raise HTTPException(429, 'چند ثانیه صبر کنید و دوباره اتصال را آغاز کنید.')
        voice_requests[sid] = now
        return await create_session(body.sdp, app.state.config)

    @app.get('/')
    @app.get('/manager/')
    @app.get('/receptionist/')
    def index(request: Request):
        # Resolve the landing page before the browser fetches either workspace.
        # API authorization still checks every request in local_session.
        headers = {'Cache-Control': 'no-store'}
        with session_lock:
            session = sessions.get(request.cookies.get('salon_session'))
        desk = request.url.path == '/receptionist/'
        if not session or session['expires'] < time.time() or not accounts.session_valid(
            session.get('role'), session.get('version')
        ):
            return RedirectResponse('/signin?role=receptionist' if desk else '/signin', headers=headers)
        if desk != (session['role'] == 'receptionist'):
            return RedirectResponse('/' if desk else '/receptionist/', headers=headers)
        return FileResponse(ROOT / session['role'] / 'index.html', headers=headers)

    def make_static_route(path, content_type):
        def static_file():
            if not path.is_file():
                raise HTTPException(404, 'فایل رابط پیدا نشد.')
            return FileResponse(path, media_type=content_type, headers={'Cache-Control': 'no-cache'})
        return static_file
    for filename, media in [('style.css', 'text/css'), ('app.js', 'application/javascript'), ('voice.js', 'application/javascript'), ('live-chat.js', 'application/javascript'), ('operations.js', 'application/javascript'), ('auth.js', 'application/javascript'), ('auth.css', 'text/css'), ('desk.js', 'application/javascript'), ('accounts.js', 'application/javascript'), ('deposits.js', 'application/javascript'), ('insights.js', 'application/javascript'), ('insights.css', 'text/css')]:
        app.add_api_route('/' + filename, make_static_route(ROOT / 'manager' / filename, media), methods=['GET'], include_in_schema=False)
    for filename, media in [('brief.js', 'application/javascript'), ('brief-ui.js', 'application/javascript'), ('brief.css', 'text/css')]:
        app.add_api_route('/' + filename, make_static_route(ROOT / 'dashboard' / filename, media), methods=['GET'], include_in_schema=False)
    app.add_api_route('/signin', make_static_route(ROOT / 'manager/signin.html', 'text/html'), methods=['GET'], include_in_schema=False)
    for filename, media in [('script.js', 'application/javascript'), ('style.css', 'text/css')]:
        app.add_api_route('/receptionist/' + filename, make_static_route(ROOT / 'receptionist' / filename, media), methods=['GET'], include_in_schema=False)
    app.mount('/assets', StaticFiles(directory=ROOT / 'manager/assets', check_dir=False), name='assets')
    from .desk import register_routes
    register_routes(app)
    from .deposits import register_routes as register_deposits
    from .insights import register_routes as register_insights
    register_deposits(app)
    register_insights(app)
    return app
