"""Explicit, lazy Google Calendar synchronization for the shared salon store.

Constructing this adapter or reading status has no network side effects. Unknown
external events only reserve busy time: titles never become invented customers,
visits or paid revenue. OAuth tokens stay on the server and outside API output.
"""
from contextlib import contextmanager
from datetime import datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
import threading

from .store import ACTIVE_STATUSES, StoreError, SlotUnavailable


class CalendarError(StoreError):
    pass


class CalendarSync:
    def __init__(self, store, config):
        self.store = store
        self.config = config
        self.credentials = dict(getattr(config, "calendar_credentials", {}) or {})
        self.calendar_id = self.credentials.get("GOOGLE_CALENDAR_ID") or "primary"
        self.runtime_dir = Path(config.data_dir)
        self.token_file = self.runtime_dir / "google_calendar_token.json"
        self.state_file = self.runtime_dir / "calendar_status.json"
        self.instance_id = self.store.settings()["instance_id"]
        self._lock = threading.RLock()

    def _read_state(self):
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
            if not isinstance(state, dict) or state.get("calendar_identity") != self._identity():
                return {}
            return state
        except (OSError, ValueError):
            return {}

    def _identity(self):
        """Bind the explicit activation to this calendar and OAuth identity."""
        try:
            raw = (json.loads(self.token_file.read_text(encoding="utf-8")) if self.token_file.exists()
                   else json.loads(self.credentials.get("GOOGLE_TOKEN") or "{}"))
            identity = {"calendar_id": self.calendar_id, "client_id": raw.get("client_id", ""),
                        "refresh_token": raw.get("refresh_token", "")}
        except (OSError, ValueError, AttributeError):
            identity = {"calendar_id": self.calendar_id, "invalid": True}
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def _save_json(self, path, data):
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(path)

    def status(self):
        state = self._read_state()
        configured = bool(self.token_file.is_file() or self.credentials.get("GOOGLE_TOKEN")
                          or (self.credentials.get("GOOGLE_CLIENT_ID") and self.credentials.get("GOOGLE_CLIENT_SECRET")))
        authorized = bool(self.token_file.is_file() or self.credentials.get("GOOGLE_TOKEN")) and not getattr(self.config, "offline", False)
        with self.store.connection() as db:
            counts = db.execute("""SELECT
                COALESCE(SUM(calendar_sync_status IN ('pending','error')),0) AS unsynced,
                COALESCE(SUM(calendar_sync_status='local'),0) AS local_only FROM appointments""").fetchone()
        return {
            "configured": configured, "authorized": authorized,
            "connected": bool(authorized and state.get("last_sync_at") and not state.get("error")),
            "last_sync_at": state.get("last_sync_at"), "error": state.get("error"),
            "imported_events": state.get("imported_events", 0), "conflicts": state.get("conflicts", 0),
            "invalid_events": state.get("invalid_events", 0),
            "unsynced_appointments": counts["unsynced"], "local_only_appointments": counts["local_only"],
            "mode": "offline" if getattr(self.config, "offline", False) else "explicit", "source": "google_calendar",
            "message": ("همگام‌سازی فقط با درخواست مدیر انجام می‌شود." if authorized else
                        "مجوز Google Calendar هنوز ثبت نشده است."),
        }

    @contextmanager
    def _client(self):
        if getattr(self.config, "offline", False):
            raise CalendarError("اتصال تقویم در حالت آفلاین غیرفعال است.")
        if not self.status()["authorized"]:
            raise CalendarError("مجوز Google Calendar موجود نیست؛ ابتدا اتصال تقویم را تکمیل کنید.")
        try:
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
            import google_auth_httplib2
            import httplib2
        except ImportError:
            raise CalendarError("وابستگی‌های Google Calendar نصب نیستند.") from None
        http = httplib2.Http(timeout=20)
        try:
            raw = (json.loads(self.token_file.read_text(encoding="utf-8")) if self.token_file.exists()
                   else json.loads(self.credentials["GOOGLE_TOKEN"]))
            credentials = Credentials.from_authorized_user_info(raw)
            if not credentials.valid:
                if not credentials.refresh_token:
                    raise CalendarError("مجوز تقویم منقضی شده؛ اتصال تقویم را دوباره برقرار کنید.")
                credentials.refresh(google_auth_httplib2.Request(http))
                self._save_json(self.token_file, json.loads(credentials.to_json()))
            authorized_http = google_auth_httplib2.AuthorizedHttp(credentials, http=http, max_refresh_attempts=1)
            yield build("calendar", "v3", http=authorized_http, cache_discovery=False)
        except (CalendarError, SlotUnavailable):
            raise
        except Exception:
            raise CalendarError("دسترسی به تقویم ممکن نشد؛ اتصال اینترنت و مجوز Google Calendar را بررسی کنید.") from None
        finally:
            http.close()

    def sync(self):
        """Pull a bounded complete time window; no sync runs during startup."""
        with self._lock:
            now = self.store.now()
            start = datetime.combine(now.date() - timedelta(days=90), time.min, self.store.timezone)
            end = datetime.combine(now.date() + timedelta(days=self.store.settings()["booking_max_days"] + 1), time.min, self.store.timezone)
            events = []
            try:
                # A manual sync also retries explicit booking writes that failed;
                # old local-only records are never silently published in bulk.
                with self.store.connection() as db:
                    pending = [row[0] for row in db.execute(
                        "SELECT id FROM appointments WHERE calendar_sync_status IN ('pending','error') ORDER BY id LIMIT 500")]
                outgoing_synced, outgoing_failed = 0, 0
                for appointment_id in pending:
                    try:
                        result = self.push_appointment(appointment_id)
                        outgoing_synced += int(bool(result.get("synced")))
                        outgoing_failed += int(not result.get("synced"))
                    except (CalendarError, SlotUnavailable):
                        outgoing_failed += 1
                with self._client() as client:
                    page = None
                    for _ in range(25):
                        response = client.events().list(
                            calendarId=self.calendar_id, timeMin=start.isoformat(), timeMax=end.isoformat(),
                            singleEvents=True, showDeleted=True, maxResults=250, pageToken=page,
                            timeZone=self.store.timezone_name,
                        ).execute(num_retries=0)
                        if not isinstance(response, dict) or not isinstance(response.get("items", []), list):
                            raise CalendarError("پاسخ کامل از تقویم دریافت نشد.")
                        events.extend(response.get("items", []))
                        page = response.get("nextPageToken")
                        if not page:
                            break
                    else:
                        raise CalendarError("تعداد رویدادهای تقویم از بازه همگام‌سازی بیشتر است.")
                imported, conflicts, invalid_events, seen = 0, outgoing_failed, 0, set()
                for event in events:
                    event_id = event.get("id") if isinstance(event, dict) else None
                    if event_id:
                        seen.add(f"google:{self.calendar_id}:{event_id}")
                    try:
                        result = self.store.import_calendar_event(event, calendar_id=self.calendar_id)
                        conflicts += int(bool(result.get("conflict")))
                        imported += 1
                    except StoreError:
                        conflicts += 1
                        invalid_events += 1
                # Only remove vanished busy blocks after all remote pages arrived.
                # Real appointments are canceled only by explicit cancelled events.
                lower, upper = self.store._utc(start), self.store._utc(end)
                with self.store.connection(write=True) as db:
                    rows = db.execute("SELECT external_id FROM calendar_blocks WHERE start_at<? AND end_at>?",
                                      (upper, lower)).fetchall()
                    prefix = f"google:{self.calendar_id}:"
                    for row in rows:
                        if row["external_id"].startswith(prefix) and row["external_id"] not in seen:
                            db.execute("DELETE FROM calendar_blocks WHERE external_id=?", (row["external_id"],))
                state = {"last_sync_at": now.isoformat(timespec="seconds"), "imported_events": imported,
                         "calendar_identity": self._identity(),
                         "conflicts": conflicts, "invalid_events": invalid_events,
                         "error": "برخی رویدادها با نوبت محلی تداخل دارند یا کامل دریافت نشده‌اند؛ تقویم را بررسی کنید." if conflicts else None}
                self._save_json(self.state_file, state)
                return {**self.status(), "synced": imported, "conflicts": conflicts,
                        "outgoing_synced": outgoing_synced, "outgoing_failed": outgoing_failed,
                        "complete": invalid_events == 0}
            except CalendarError as error:
                self._save_json(self.state_file, {**self._read_state(), "calendar_identity": self._identity(), "error": str(error)})
                raise

    def _event_id(self, appointment):
        external = appointment.get("external_id") or ""
        prefix = f"google:{self.calendar_id}:"
        if external:
            if not external.startswith(prefix):
                raise CalendarError("این نوبت به تقویم دیگری متصل است.")
            return external[len(prefix):]
        return "s" + hashlib.sha256(f"{self.instance_id}:{appointment['id']}".encode()).hexdigest()

    def _get_event(self, client, event_id):
        from googleapiclient.errors import HttpError
        try:
            return client.events().get(calendarId=self.calendar_id, eventId=event_id).execute(num_retries=0)
        except HttpError as error:
            if error.resp.status in (404, 410):
                return None
            raise

    def _owns_event(self, event, appointment):
        private = event.get("extendedProperties", {}).get("private", {})
        return (private.get("salon_owner") == self.instance_id
                and private.get("salon_appointment_id") == str(appointment["id"]))

    def _verify_event(self, event, appointment, event_id):
        try:
            return (isinstance(event, dict) and event.get("id") == event_id
                and event.get("status") == "confirmed" and self._owns_event(event, appointment)
                and event.get("visibility") == "private" and event.get("transparency", "opaque") == "opaque"
                and self.store._utc(event["start"]["dateTime"]) == appointment["start_at_utc"]
                and self.store._utc(event["end"]["dateTime"]) == appointment["end_at_utc"])
        except (KeyError, TypeError, StoreError):
            return False

    def push_appointment(self, appointment_id):
        """Publish an explicit local reservation intent with a stable event id.

        Local confirmation remains durable if the remote outcome is uncertain;
        callers show calendar_sync_status and may retry this exact appointment.
        Google offers no atomic cross-application check-and-insert guarantee.
        """
        with self._lock:
            appointment = self.store.get_appointment(appointment_id)
            if not self.status()["authorized"]:
                return {"synced": False, "appointment_id": appointment_id,
                        "message": "نوبت در سالن ثبت شد؛ تقویم هنوز متصل نیست."}
            event_id = self._event_id(appointment)
            external_id = f"google:{self.calendar_id}:{event_id}"
            self.store.mark_calendar_sync(appointment_id, "pending")
            try:
                with self._client() as client:
                    existing = self._get_event(client, event_id)
                    if existing and not self._owns_event(existing, appointment):
                        raise CalendarError("شناسه نوبت با رویداد دیگری تداخل دارد؛ همگام‌سازی متوقف شد.")
                    if appointment["status"] in ("cancelled", "no_show"):
                        if existing and existing.get("status") != "cancelled":
                            client.events().delete(calendarId=self.calendar_id, eventId=event_id).execute(num_retries=0)
                        matched = self.store.mark_calendar_sync(appointment_id, "synced", external_id, expected=appointment)
                        return {"synced": matched, "appointment_id": appointment_id, "cancelled": True}
                    body = {
                        "id": event_id, "summary": appointment["service_name"] + " — " + appointment["customer_name"],
                        "description": "نوبت ثبت‌شده در مدیریت سالن؛ اطلاعات پرداخت فقط در داشبورد نگهداری می‌شود.",
                        "visibility": "private", "transparency": "opaque", "status": "confirmed",
                        "start": {"dateTime": appointment["start_at"], "timeZone": self.store.timezone_name},
                        "end": {"dateTime": appointment["end_at"], "timeZone": self.store.timezone_name},
                        "extendedProperties": {"private": {"salon_owner": self.instance_id,
                            "salon_appointment_id": str(appointment_id)}},
                        "reminders": {"useDefault": False},
                    }
                    # Query events instead of freebusy so the event being updated
                    # can be excluded without ignoring any other concurrent event.
                    response = client.events().list(calendarId=self.calendar_id,
                        timeMin=appointment["start_at"], timeMax=appointment["end_at"],
                        singleEvents=True, maxResults=250, showDeleted=False).execute(num_retries=0)
                    if response.get("nextPageToken") or not isinstance(response.get("items", []), list):
                        raise CalendarError("بررسی کامل تداخل‌های تقویم ممکن نشد.")
                    if any(event.get("id") != event_id and event.get("status") != "cancelled"
                           and event.get("transparency") != "transparent" for event in response.get("items", [])):
                        raise SlotUnavailable("نوبت محلی ثبت است اما با Google Calendar تداخل دارد؛ مدیر باید زمان را اصلاح کند.")
                    if existing:
                        result = client.events().update(calendarId=self.calendar_id, eventId=event_id, body=body).execute(num_retries=0)
                    else:
                        try:
                            result = client.events().insert(calendarId=self.calendar_id, body=body).execute(num_retries=0)
                        except Exception as error:
                            if getattr(getattr(error, "resp", None), "status", None) != 409:
                                raise
                            # A second process or an earlier timed-out attempt may
                            # have inserted this exact stable id. Adopt only a
                            # fully matching event, never an unrelated conflict.
                            result = self._get_event(client, event_id)
                    if not self._verify_event(result, appointment, event_id):
                        raise CalendarError("تأیید ثبت رویداد از تقویم دریافت نشد؛ همگام‌سازی همین نوبت را دوباره اجرا کنید.")
                matched = self.store.mark_calendar_sync(appointment_id, "synced", external_id, expected=appointment)
                return {"synced": matched, "appointment_id": appointment_id,
                        "message": "نوبت همگام شد." if matched else "نوبت هم‌زمان تغییر کرده است؛ تغییر جدید هنوز همگام نشده است."}
            except (CalendarError, SlotUnavailable):
                self.store.mark_calendar_sync(appointment_id, "error")
                raise
