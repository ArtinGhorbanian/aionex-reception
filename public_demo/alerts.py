"""Private demo inbox and Telegram delivery. The browser never supplies a recipient."""
import asyncio
import logging
import secrets
import sqlite3
from contextlib import closing
import time

from salon.watch import AvailabilityWatch

WEB = "web:demo-customer"
SESSION = "customer:demo-customer"


def state(store):
    return {'watch_active': bool(AvailabilityWatch(store).active(WEB)),
            'last_alert': store.get_session('watch-inbox').get('last', 0)}


def register(registry, tenant, owner, result):
    if not result.get("watch_active"):
        return
    try:
        with registry.connection(True) as db:
            db.execute("INSERT OR REPLACE INTO watch_routes VALUES(?,?,?)",
                       (tenant.id, owner, secrets.token_hex(8)))
    except sqlite3.OperationalError:
        # Consent has already committed in the tenant DB. Rebuild the index
        # on the next sweep, including if this process stops between commits.
        registry.watch_repair.set()


def repair_routes(registry):
    with registry.connection() as db:
        ids = [row[0] for row in db.execute("SELECT id FROM tenants WHERE expires>?", (time.time(),))]
    for tid in ids:
        path = registry._directory(tid) / "salon.db"
        if not path.is_file() or path.is_symlink():
            continue
        try:
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='availability_watch'").fetchone():
                    continue
                owners = [row[0] for row in db.execute("""SELECT DISTINCT owner FROM availability_watch
                           WHERE status='waiting' AND expires>?""", (time.time(),))]
            if owners:
                with registry.connection(True) as db:
                    for owner in owners:
                        if owner == WEB or owner.startswith('demo:'):
                            db.execute("""INSERT OR IGNORE INTO watch_routes SELECT id,?,? FROM tenants
                                       WHERE id=? AND expires>?""", (owner, secrets.token_hex(8), tid, time.time()))
        except sqlite3.OperationalError:
            registry.watch_repair.set()


def telegram_owner(registry, tenant, bot, uid):
    if not hasattr(registry, "connection") or not tenant.store.get_session("demo:consent").get("accepted"):
        return None
    with registry.connection() as db:
        row = db.execute("""SELECT b.generation FROM telegram_links l
             JOIN watch_bindings b ON b.tenant_id=l.tenant_id AND b.telegram_id=l.telegram_id
             JOIN tenants t ON t.id=l.tenant_id WHERE t.expires>? AND t.id=? AND l.telegram_id=?""",
                         (time.time(), tenant.id, str(uid))).fetchone()
    return f"demo:{bot}:{uid}:{row[0]}" if row else None


def _inbox(tenant):
    store = tenant.store
    watch = AvailabilityWatch(store)
    if not watch.active(WEB):
        return
    with tenant.web_assistant._session_turn(SESSION) if hasattr(tenant, 'web_assistant') else tenant.lock:
        # A committed alert and the visible chat message are inseparable.
        with store.connection(write=True):
            claim = watch.claim(WEB)
            if claim:
                mid = store.add_message(SESSION, "assistant", claim["message"], channel="web")
                store.set_session('watch-inbox', {'last': mid})
                if not watch.finish(claim["token"]):
                    raise ValueError("watch revoked")


def _routes(registry):
    with registry.connection() as db:
        return db.execute("""SELECT r.* FROM watch_routes r JOIN tenants t ON r.tenant_id=t.id
                            WHERE t.expires>? ORDER BY r.rowid""", (time.time(),)).fetchall()


def _unregister(registry, row):
    with registry.connection(True) as db:
        db.execute("DELETE FROM watch_routes WHERE tenant_id=? AND owner=? AND revision=?", tuple(row))


async def _telegram(registry, tenant, owner, gateway):
    if time.monotonic() < getattr(gateway, '_watch_paused_until', 0):
        return
    parts = owner.split(':')
    if len(parts) != 4 or parts[0] != "demo" or not parts[2].isdecimal():
        return
    uid = int(parts[2])
    watch = AvailabilityWatch(tenant.store)

    def valid():
        return (gateway.running and str(gateway.bot_id) == parts[1] and gateway._lease() and
                telegram_owner(registry, tenant, gateway.bot_id, uid) == owner)

    if not await asyncio.to_thread(valid):
        return
    claim = await asyncio.to_thread(watch.claim, owner)
    if not claim:
        return
    outcome, delay = "unknown", 0
    try:
        if not await asyncio.to_thread(lambda: valid() and watch.can_send(owner, claim["token"])):
            outcome = "failed"
            return
        response = await gateway._call("sendMessage", {"chat_id": uid, "text": claim["message"],
                                                       "link_preview_options": {"is_disabled": True}})
        if type(response.get('message_id')) is int and response['message_id'] > 0:
            outcome = "sent"
            await asyncio.to_thread(tenant.store.add_message, f"customer:telegram:{uid}",
                                    "assistant", claim["message"], channel="telegram")
    except Exception as exc:
        if getattr(exc, 'rate_limited', False):
            outcome = "retry"
            delay = getattr(exc, 'retry_after', 0)
            gateway._watch_paused_until = time.monotonic() + delay
        gateway.last_error = "waitlist_delivery_" + outcome
    finally:
        await asyncio.shield(asyncio.to_thread(watch.finish, claim["token"], outcome, retry_after=delay))


async def dispatch(registry, gateway=None):
    for row in await asyncio.to_thread(_routes, registry):
        try:
            tenant = await asyncio.to_thread(registry.get_tenant, row['tenant_id'])
            if not tenant:
                continue
            with registry.lease(tenant):
                owner = row['owner']
                if owner == WEB:
                    await asyncio.to_thread(_inbox, tenant)
                elif gateway and gateway.running:
                    await _telegram(registry, tenant, owner, gateway)
                if not await asyncio.to_thread(AvailabilityWatch(tenant.store).active, owner):
                    await asyncio.to_thread(_unregister, registry, row)
        except Exception:
            logging.getLogger(__name__).warning("Could not check a demo waitlist")


async def loop(registry, gateway):
    while True:
        await asyncio.sleep(6)
        try:
            if registry.watch_repair.is_set():
                registry.watch_repair.clear()
                await asyncio.to_thread(repair_routes, registry)
            await dispatch(registry, gateway)
        except Exception:
            registry.watch_repair.set()
            logging.getLogger(__name__).warning("Demo waitlist will retry")
