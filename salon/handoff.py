"""Local, evidence-based routing to a human; no sentiment or medical diagnosis.

Only explicit requests, concrete service complaints and observable unsuccessful
exchanges can latch a conversation into manual mode. No provider is called here.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .knowledge import normalize


HANDOFF_NOTICE = (
    "گفت‌وگوی شما برای بررسی توسط مسئول سالن در بخش پشتیبانی قرار گرفت. "
    "پاسخ‌گویی خودکار فعلاً متوقف است؛ پاسخ مسئول ممکن است با تأخیر همراه باشد."
)
SUPPORT_COMMANDS = frozenset({"/support", "پشتیبانی", "ارتباط با پشتیبانی", "ارتباط با مدیر"})


@dataclass(frozen=True)
class HandoffDecision:
    reason: str
    evidence: str

    def as_dict(self):
        return {"reason": self.reason, "evidence": self.evidence}


_HYPOTHETICAL = re.compile(r"(?:^|\s)(?:اگر|اگه|فرض کن|فرض کنیم|مثلا|مثلاً|ممکنه|ممکن است)(?:\s|$)")
_NEGATIVE_REQUEST = re.compile(r"نمی\s*خوام|نمی\s*خواهم|نمی\s*خواستم|نمی\s*خواهیم|نمی\s*خواد|نمی\s*خواهد|نمی\s*خواستم|نیازی?\s+ندار|لازم\s+نیست|وصل\s+نکن|نمی\s*خواد|نکنید|نکنین")
_PERSON = r"(?:مدیر|پشتیبان|اپراتور|مسئول|کارشناس|انسان|آدم|یه نفر واقعی|یک نفر واقعی)"
_HUMAN_REQUEST = re.compile(
    rf"(?:با\s+(?:خود\s+|یک\s+|یه\s+)?{_PERSON}.{{0,45}}(?:حرف|صحبت|ارتباط))|"
    rf"(?:{_PERSON}.{{0,24}}(?:می\s*خوام|می\s*خواهم|جواب\s+بده|پاسخ\s+بده))|"
    rf"(?:(?:وصل|ارجاع).{{0,24}}{_PERSON})|(?:{_PERSON}.{{0,24}}وصل\s+کن)|"
    r"\b(?:human|operator|manager|support agent)\b.{0,25}\b(?:please|talk|speak)\b|"
    r"\b(?:talk|speak|connect)\b.{0,30}\b(?:human|operator|manager)\b", re.I,
)
_NONCURRENT_CONTACT = re.compile(
    rf"با\s+(?:خود\s+|یک\s+|یه\s+)?{_PERSON}.{{0,35}}?"
    r"(?:صحبت\s+(?:نمی\s*کنم|نکنم|نکردم|کردم|کرده\s*ام)|"
    r"حرف\s+(?:نمی\s*زنم|نزنم|نزدم|زدم|زده\s*ام))(?=\s|$|[،,])"
)
_SERVICE = re.compile(r"خدمات(?:تون|تان)?|کار(?:تون|تان)|سالن|رنگ|دکلره|کراتین|کوتاهی|موهام|موهامو|ناخن|مژه|ابرو|رزرو|نوبت|رفتار(?:تون|تان)?")
_SEVERE = re.compile(
    r"افتضاح|فاجعه|بسیار\s+بد|خیلی\s+بد|شدیدا\s+ناراضی|کاملا\s+ناراضی|"
    r"(?:خراب|داغون|نابود|سوزوند|سوخت).{0,20}(?:کردید|کردین|کرده|شده|شد)|"
    r"(?:خراب|داغون|نابود)\s+کردین|سوزوندین|سوزاندید|"
    r"(?:موهام|پوستم|ناخنم).{0,18}(?:سوخته|سوخت|شکسته)|"
    r"(?:بی\s*احترامی|توهین).{0,15}(?:کرد|شد)"
)
_COMPLAINT_REQUEST = re.compile(r"(?:می\s*خوام|می\s*خواهم|قصد\s+دارم).{0,20}شکایت|شکایت\s+دارم|پولم(?:و|\s+را).{0,15}پس\s+(?:بد|بده|می\s*خوام)")
_DISCONTENT = re.compile(
    r"(?:جواب|پاسخ|توضیح)(?:ت|تون|تان|\s+شما)?.{0,20}(?:به\s+دردم\s+نخورد|کمک\s+نکرد|مفید\s+نبود|نامربوط|اشتباه)|"
    r"(?:باز|دوباره|هنوز).{0,20}(?:نفهمیدی|متوجه\s+نشد|جوابم\s+را\s+نداد|جوابمو\s+نداد)|"
    r"سوال(?:م|مو|\s+من).{0,20}(?:جواب\s+نداد|متوجه\s+نشد)|"
    r"منظورم\s+رو\s+نفهمیدی|این\s+جواب\s+من\s+نیست"
)
_NEGATED_COMPLAINT = re.compile(r"ناراضی\s+نیستم|بد\s+نبود|افتضاح\s+نبود|خراب\s+نکرد|شکایت\s+ندار|شکایتی\s+ندار|کمک\s+نکرده\s+نیست|عصبانی.{0,8}نیستم|خرد\s+نکرده|داغون\s+نکرده")
_THIRD_PERSON = re.compile(r"مشتری(?:م|مان|مون|\s+من)|دوست(?:م|\s+من)|خواهر(?:م|\s+من)|برادر(?:م|\s+من)|یکی\s+(?:می\s*گه|گفت)|اون\s+(?:گفت|می\s*گه)")
_STRONG_CURRENT_ANGER = re.compile(r"(?:خیلی|واقعا|شدیدا)\s+(?:عصبان(?:ی\s*(?:ام|هستم|شدم)|یم)|ناراحت(?:م|\s+هستم|\s+شدم))|اعصابم.{0,24}(?:خرد|داغون|به\s+هم\s+ریخته)")
_CURRENT_TARGET = re.compile(r"از\s+شما|از\s+نتیجه|جواب(?:\s*ها)?(?:تون|تان)|پاسخ(?:\s*ها)?(?:تون|تان)|این\s+(?:بات|گفتگو|گفت\s+وگو)|ربات|بات|خدمات(?:تون|تان)|کارتون|رزرو|نوبت")
_FALLBACKS = (
    "پاسخ دقیق و تاییدشده ای در راهنمای من نیست",
    "پاسخ دقیق و تأییدشده ای در راهنمای من نیست",
    "اطلاعات تاییدشده ای در دانش سالن ثبت نشده",
    "اطلاعات تأییدشده ای در دانش سالن ثبت نشده",
    "متاسفانه الان امکان پاسخگویی ندارم",
    "پاسخ دقیق در اطلاعات ثبت شده پیدا نکردم",
)


def _clauses(text):
    return [p.strip() for p in re.split(r"(?:\s+(?:اما|ولی|با این حال)\s+)|[؛\n.!؟?]", normalize(text).lower()) if p.strip()]


def _evidence(text):
    """Keep a short literal excerpt, with contact-like details obscured."""
    value = re.sub(r"(?<!\d)(?:\+?98|0)?9\d{9}(?!\d)|\S+@\S+", "[اطلاعات تماس]", normalize(text))
    return value[:180]


def _hypothetical(clause):
    # A polite "if possible, connect me" is a current request. A conditional
    # "if I wanted to complain" is not evidence of a current complaint.
    clause = re.sub(r"^(?:اگر|اگه)\s+(?:می\s*شه|میشه|ممکنه|ممکن\s+است|امکانش\s+هست)[،,\s]*", "", clause)
    return bool(_HYPOTHETICAL.search(clause))


def is_unhelpful_reply(text):
    value = normalize(text).lower()
    return any(normalize(phrase).lower() in value for phrase in _FALLBACKS)


def _discontent(text):
    return next((c for c in _clauses(text) if not _hypothetical(c)
                 and not _NEGATED_COMPLAINT.search(c) and not _THIRD_PERSON.search(c)
                 and (_DISCONTENT.search(c) or (_STRONG_CURRENT_ANGER.search(c) and _CURRENT_TARGET.search(c)))), None)


def detect_handoff(text, recent_messages=(), *, urgent_topic=None):
    """Return a supported handoff or None, using only actual recent messages.

    ``recent_messages`` is chronological. Only sent bot messages count as
    fallbacks. A manager reply resets repeated-exchange evidence. Callers also
    bound history to the last explicit automatic-mode resume.
    """
    value = normalize(text).lower()
    if urgent_topic in {"urgent_allergic_reaction", "urgent_eye_symptoms"}:
        return HandoffDecision("urgent_service_concern", _evidence(text))
    if value in SUPPORT_COMMANDS:
        return HandoffDecision("customer_requested_human", _evidence(text))
    for clause in _clauses(text):
        if _hypothetical(clause) or _NEGATIVE_REQUEST.search(clause) or _THIRD_PERSON.search(clause):
            continue
        # Reporting a previous conversation or declining one is not a new
        # request. Remove only that span so a later explicit request survives.
        if _HUMAN_REQUEST.search(_NONCURRENT_CONTACT.sub("", clause)):
            return HandoffDecision("customer_requested_human", _evidence(clause))
        if (_STRONG_CURRENT_ANGER.search(clause) and _CURRENT_TARGET.search(clause)
                and not _NEGATED_COMPLAINT.search(clause)):
            return HandoffDecision("strong_frustration", _evidence(clause))
        if not _NEGATED_COMPLAINT.search(clause) and (
            _COMPLAINT_REQUEST.search(clause) or (_SERVICE.search(clause) and _SEVERE.search(clause))
        ):
            return HandoffDecision("service_complaint", _evidence(clause))

    recent = []
    for item in list(recent_messages)[-16:]:
        author = item.get("sender_role", item.get("sender", item.get("role")))
        if author == "manager" and item.get("status", item.get("delivery_status")) == "sent":
            recent = []
        else:
            recent.append((author, item))
    # The caller may already have persisted this incoming message. Do not count
    # that exact current row twice as repeated customer dissatisfaction.
    current = _discontent(text)
    customers = [item for author, item in recent if author == "customer"]
    if customers and normalize(customers[-1].get("text", customers[-1].get("content", ""))).lower() == value:
        customers = customers[:-1]
    if current:
        previous = next((_discontent(item.get("text", item.get("content", ""))) for item in reversed(customers[-5:])
                         if _discontent(item.get("text", item.get("content", "")))), None)
        if previous:
            return HandoffDecision("repeated_unhelpful_exchange", _evidence(previous + " | " + current))
    bot = [item for author, item in recent if author in {"bot", "assistant"}
           and item.get("status", item.get("delivery_status")) == "sent"]
    if len(bot) >= 2 and all(is_unhelpful_reply(item.get("text", item.get("content", ""))) for item in bot[-2:]):
        return HandoffDecision("repeated_fallback", "دو پاسخ متوالی اخیر نتوانستند اطلاعات تأییدشده‌ای برای مشتری فراهم کنند.")
    return None
