"""Explainable management metrics over complete local days; no model/provider calls."""
from datetime import datetime, time, timedelta

from fastapi import HTTPException, Query, Request


def performance(store, days=30):
    if days not in (7, 30, 90):
        raise ValueError('بازهٔ گزارش باید ۷، ۳۰ یا ۹۰ روز باشد.')
    now = store.now()
    today = now.date()
    end = datetime.combine(today, time(), tzinfo=store.timezone)
    start = end - timedelta(days=days)
    prior = start - timedelta(days=days)

    def window(db, first, last):
        bounds = (store._utc(first), store._utc(last))
        rows = db.execute('''SELECT status,COUNT(*) AS count,
            SUM(CASE WHEN status='completed' THEN COALESCE(paid_amount_toman,0) ELSE 0 END) AS collected,
            SUM(CASE WHEN status='completed' AND paid_amount_toman IS NULL THEN 1 ELSE 0 END) AS unrecorded
            FROM appointments WHERE start_at>=? AND start_at<? GROUP BY status''', bounds).fetchall()
        counts = {r['status']: r['count'] for r in rows}
        completed = counts.get('completed', 0)
        no_show = counts.get('no_show', 0)
        known = completed + no_show
        customers = db.execute('''SELECT COUNT(DISTINCT a.customer_id) AS completed_customers,
            COUNT(DISTINCT CASE WHEN EXISTS(SELECT 1 FROM appointments p
                WHERE p.customer_id=a.customer_id AND p.status='completed' AND p.start_at<?)
                THEN a.customer_id END) AS returning_customers
            FROM appointments a WHERE a.start_at>=? AND a.start_at<? AND a.status='completed' ''',
            (bounds[0], *bounds)).fetchone()
        total = sum(counts.values())
        cancelled = counts.get('cancelled', 0)
        return {
            'start_date': first.date().isoformat(), 'end_date': (last-timedelta(days=1)).date().isoformat(),
            'appointments': total, 'completed': completed, 'no_show': no_show, 'cancelled': cancelled,
            'outcome_unknown': sum(counts.get(s, 0) for s in ('scheduled', 'confirmed', 'arrived')),
            'reviewed_visits': known, 'no_show_rate': round(no_show/known*100, 1) if known else None,
            'cancellation_rate': round(cancelled/total*100, 1) if total else None,
            **dict(customers),
            'recorded_revenue_toman': sum(r['collected'] or 0 for r in rows),
            'payments_unrecorded': sum(r['unrecorded'] or 0 for r in rows),
        }

    with store.connection() as db:
        # A stable read snapshot prevents mixing pre/post-edit counts in one report.
        db.execute('BEGIN')
        current = window(db, start, end)
        previous = window(db, prior, start)
        service_rows = db.execute('''SELECT a.service_id,s.name AS service_name,COUNT(*) AS appointments,
            SUM(a.status='completed') AS completed,SUM(a.status='no_show') AS no_show,
            SUM(a.status='cancelled') AS cancelled
            FROM appointments a JOIN services s ON s.id=a.service_id
            WHERE a.start_at>=? AND a.start_at<? GROUP BY a.service_id
            ORDER BY appointments DESC,s.name LIMIT 20''', (store._utc(start), store._utc(end))).fetchall()
        sources = [dict(row) for row in db.execute('''SELECT source,COUNT(*) AS appointments
            FROM appointments WHERE start_at>=? AND start_at<? GROUP BY source ORDER BY appointments DESC''',
            (store._utc(start), store._utc(end)))]
        upcoming = db.execute('''SELECT COUNT(*) FROM appointments WHERE status IN ('scheduled','confirmed')
            AND start_at>=? AND start_at<? AND staff_id IS NULL''',
            (store._utc(now), store._utc(end+timedelta(days=14)))).fetchone()[0]
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        attention = db.execute('SELECT COUNT(*) FROM live_chat_conversations WHERE needs_attention=1').fetchone()[0] if 'live_chat_conversations' in tables else 0
        waiting = db.execute("SELECT COUNT(*) FROM desk_waitlist WHERE status IN ('waiting','contacted') AND date_to>=?", (today.isoformat(),)).fetchone()[0] if 'desk_waitlist' in tables else 0
        expired = db.execute("SELECT COUNT(*) FROM desk_waitlist WHERE status IN ('waiting','contacted') AND date_to<?", (today.isoformat(),)).fetchone()[0] if 'desk_waitlist' in tables else 0
    tasks = [
        {'key':'outcomes','count':current['outcome_unknown'],'title':'تعیین نتیجهٔ نوبت‌های گذشته','description':'وضعیت مراجعه یا عدم حضور این نوبت‌ها هنوز مشخص نشده؛ تا ثبت نتیجه، نرخ عدم حضور کامل نیست.','href':'#appointments'},
        {'key':'payments','count':current['payments_unrecorded'],'title':'تکمیل مبلغ خدمات انجام‌شده','description':'مبلغ این خدمات در جمع دریافتی ثبت‌شده وجود ندارد. بیعانه در گزارش درآمد جمع زده نمی‌شود.','href':'#appointments'},
        {'key':'attention','count':attention,'title':'رسیدگی به گفتگوهای ارجاع‌شده','description':'گفتگوهایی که اکنون نیازمند رسیدگی تیم سالن هستند.','href':'#live-chats'},
        {'key':'waiting','count':waiting,'title':'پیگیری درخواست‌های فهرست انتظار','description':'درخواست‌های باز با بازهٔ معتبر؛ قبل از ثبت نوبت با مشتری هماهنگ کنید.','href':'#desk'},
        {'key':'expired','count':expired,'title':'بازبینی درخواست‌های منقضی‌شده','description':'بازهٔ درخواستی گذشته است؛ وضعیت را پس از بررسی به‌روز کنید.','href':'#desk'},
        {'key':'unassigned','count':upcoming,'title':'بازبینی تخصیص همکار در ۱۴ روز پیش رو','description':'این نوبت‌ها بدون همکار مشخص ثبت شده‌اند و ظرفیت مشترک سالن را اشغال می‌کنند.','href':'#appointments'},
    ]
    return {'days':days,'generated_at':now.isoformat(),'timezone':store.timezone_name,
            'current':current,'previous':previous,'services':[dict(r) for r in service_rows],
            'sources':sources,'tasks':tasks,
            'definitions':[
                'بازه شامل روزهای کامل پیش از امروز است؛ مبنا تاریخ نوبت است، نه تاریخ ساخت رکورد. بازهٔ مقایسه بلافاصله پیش از آن و هم‌اندازه است.',
                'نرخ عدم حضور = عدم حضور ÷ (انجام‌شده + عدم حضور). نوبت‌های لغوشده و نتیجه‌نامشخص در مخرج نیستند؛ تعداد نامشخص جدا نمایش داده می‌شود.',
                'مشتری بازگشتی: مشتری دارای مراجعهٔ انجام‌شده در این بازه که پیش از شروع بازه هم حداقل یک مراجعهٔ انجام‌شده داشته است.',
                'دریافتی ثبت‌شده، مبلغ ثبت‌شدهٔ نوبت‌های انجام‌شده است؛ زمان واقعی تراکنش بانکی یا سود حسابداری نیست. بیعانه جداگانه بررسی می‌شود.',
                'منبع ثبت نوبت به معنی منبع جذب مشتری نیست. این گزارش نرخ تبدیل پیام به فروش یا اثر قطعی این نرم‌افزار بر درآمد را ادعا نمی‌کند.',
            ]}


def register_routes(app):
    @app.get('/api/insights/performance')
    def report(request: Request, days: int = Query(default=30)):
        if not request.state.operator or request.state.operator['role'] != 'manager':
            raise HTTPException(403, 'گزارش عملکرد فقط برای مدیر سالن است.')
        return performance(app.state.store, days)
