(function () {
  'use strict';

  // Only these aggregates may leave the overview. Never copy a source object,
  // even when building a report intended only for the current operator.
  const columns = {
    total_appointments: 'کل نوبت‌ها',
    completed: 'انجام‌شده',
    reserved: 'نوبت‌های باز',
    cancelled: 'لغوشده',
    no_show: 'عدم مراجعه',
    revenue_toman: 'دریافتی ثبت‌شده (تومان)',
    payments_unrecorded: 'نوبت انجام‌شده بدون مبلغ پرداختی ثبت‌شده',
    prices_unset: 'نوبت باز بدون قیمت'
  };
  const keys = Object.keys(columns);
  const fa = new Intl.NumberFormat('fa-IR-u-nu-arabext').format;
  const calendar = new Intl.DateTimeFormat('en-US-u-ca-persian-nu-latn', {
    timeZone: 'UTC', year: 'numeric', month: '2-digit', day: '2-digit'
  });

  function iso(value) {
    if (typeof value !== 'string' || !/^[1-9]\d{3}-\d{2}-\d{2}$/.test(value)) return '';
    const time = Date.parse(value + 'T00:00:00Z');
    return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === value ? value : '';
  }

  function jalali(date) {
    if (!date || calendar.resolvedOptions().calendar !== 'persian') return '';
    const parts = calendar.formatToParts(new Date(date + 'T00:00:00Z'));
    const part = type => parts.find(item => item.type === type).value;
    return [part('year'), part('month'), part('day')].join('/');
  }

  function day(row, fallback) {
    const date = iso(row?.date) || iso(fallback);
    const result = {date, jalali: jalali(date)};
    for (const key of keys) {
      const value = row?.[key];
      result[key] = Number.isSafeInteger(value) && value > 0 ? value : 0;
    }
    return result;
  }

  function nextStep(today, week, tomorrow) {
    if (today.payments_unrecorded) {
      return 'قبل از تحویل شیفت، مبلغ دریافتی ' + fa(today.payments_unrecorded) + ' نوبت امروز را با صندوق تطبیق دهید و ثبت کنید.';
    }
    if (today.reserved) return 'وضعیت ' + fa(today.reserved) + ' نوبت باز امروز را پیش از تحویل شیفت بررسی کنید.';
    if (week.payments_unrecorded) return 'مبلغ‌های ثبت‌نشدهٔ روزهای قبل را با صندوق تطبیق دهید.';
    if (tomorrow.prices_unset) return 'پیش از تأیید نوبت‌های فردا، قیمت ' + fa(tomorrow.prices_unset) + ' نوبت را مشخص کنید.';
    if (tomorrow.reserved) return 'زمان نوبت‌های فردا را با برنامهٔ همکاران تطبیق دهید.';
    if (today.no_show) return 'برای نوبت‌های بدون مراجعه، نیاز به پیگیری را بررسی کنید.';
    return 'ساعت‌های کاری فردا را پیش از پذیرش نوبت‌های جدید بررسی کنید.';
  }

  function build(data) {
    const today = day(data?.today, data?.date);
    const tomorrow = day(data?.tomorrow);
    const trend = Array.isArray(data?.trend) ? data.trend.map(row => day(row)) : [];
    const week = {};
    for (const key of keys) week[key] = trend.reduce((sum, row) => sum + row[key], 0);
    const advice = nextStep(today, week, tomorrow);

    const label = (today.jalali || today.date).replace(/\d/g, digit => '۰۱۲۳۴۵۶۷۸۹'[digit]);
    const lines = [
      label ? 'گزارش شیفت | ' + label : 'گزارش شیفت',
      '',
      'امروز | ' + fa(today.total_appointments) + ' نوبت',
      fa(today.completed) + ' انجام‌شده، ' + fa(today.reserved) + ' باز، ' + fa(today.cancelled) + ' لغوشده و ' + fa(today.no_show) + ' عدم مراجعه',
      'دریافتی ثبت‌شدهٔ امروز | ' + fa(today.revenue_toman) + ' تومان'
    ];
    if (today.payments_unrecorded) {
      lines.push('مبلغ پرداختی ' + fa(today.payments_unrecorded) + ' نوبت انجام‌شده هنوز ثبت نشده است.');
    }
    if (trend.length) {
      lines.push('', 'جمع ' + fa(trend.length) + ' روز منتهی به امروز | ' + fa(week.completed) +
        ' نوبت انجام‌شده و ' + fa(week.revenue_toman) + ' تومان دریافتی ثبت‌شده');
    }
    lines.push('', 'فردا | ' + fa(tomorrow.reserved) + ' نوبت رزروشده');
    if (tomorrow.prices_unset) lines.push('قیمت ' + fa(tomorrow.prices_unset) + ' نوبت فردا هنوز مشخص نیست.');
    lines.push('', 'پیشنهاد برای تحویل شیفت', advice);

    // The trend already ends today. Prefer the explicit daily snapshot and
    // keep the CSV at one numeric row per day, with no overlapping subtotals.
    const rows = new Map();
    for (const row of [...trend, today, tomorrow]) if (row.date) rows.set(row.date, row);
    const csv = [['تاریخ میلادی', 'تاریخ شمسی', ...Object.values(columns)].join(',')];
    for (const date of [...rows.keys()].sort()) {
      const row = rows.get(date);
      csv.push([date, row.jalali, ...keys.map(key => row[key])].join(','));
    }
    return {today, week, tomorrow, advice, text: lines.join('\n'), csv: csv.join('\r\n')};
  }

  const api = Object.freeze({build});
  if (typeof window !== 'undefined') window.ReceptionBrief = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
