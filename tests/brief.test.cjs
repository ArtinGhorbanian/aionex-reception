'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {build} = require('../dashboard/brief.js');

const row = date => ({
  date, total_appointments: 8, completed: 3, reserved: 2, cancelled: 2, no_show: 1,
  revenue_toman: 520000, payments_unrecorded: 1, prices_unset: 1,
  completed_customers: 2, attended_customers: 3, reserved_customers: 2,
  expected_revenue_toman: 750000
});

function overview() {
  const trend = Array.from({length: 7}, (_, i) => row('2025-03-' + (i + 15)));
  return {
    date: '2025-03-21', today: {...trend[6]}, trend,
    tomorrow: {date: '2025-03-22', total_appointments: 5, reserved: 4, cancelled: 1, prices_unset: 2}
  };
}

test('one API for the browser and CommonJS with no DOM dependency', () => {
  const context = {window: {}};
  vm.runInNewContext(fs.readFileSync(require.resolve('../dashboard/brief.js'), 'utf8'), context);
  assert.equal(context.window.ReceptionBrief.build(overview()).csv, build(overview()).csv);
});

test('sum the exact daily aggregates once, ignoring API aliases and unrelated sales', () => {
  const input = overview();
  input.demo_sales_total_toman = 999999;
  for (const day of [input.today, ...input.trend, input.tomorrow]) {
    Object.assign(day, {revenue: 777, appointments: 987, pending: 999});
    Object.freeze(day);
  }
  const report = build(input);
  assert.deepEqual(report.week, {
    total_appointments: 56, completed: 21, reserved: 14, cancelled: 14, no_show: 7,
    revenue_toman: 3640000, payments_unrecorded: 7, prices_unset: 7
  });
  assert.equal(report.today.revenue_toman, 520000);
  assert.equal(report.tomorrow.reserved, 4);
  assert.equal(report.tomorrow.completed, 0);
  assert.match(report.text, /۱۴۰۴\/۰۱\/۰۱/);
  assert.match(report.text, /۵۲۰٬۰۰۰ تومان/);
  assert.match(report.text, /۴ نوبت رزروشده/);
  assert.match(report.text, /مبلغ پرداختی ۱ نوبت انجام‌شده هنوز ثبت نشده/);
  assert.match(report.text, /قیمت ۲ نوبت فردا/);
  assert.doesNotMatch(report.text, /بدهکار|پرداخت نکرده/);
});

test('one CSV row per date with ungrouped amounts, including the Jalali leap day', () => {
  const input = overview();
  input.trend.reverse();
  const result = build(input);
  const rows = result.csv.split('\r\n');
  assert.equal(rows.length, 9);
  assert.match(rows[0], /^تاریخ میلادی,تاریخ شمسی,/);
  assert.equal(rows[6], '2025-03-20,1403/12/30,8,3,2,2,1,520000,1,1');
  assert.equal(rows[7], '2025-03-21,1404/01/01,8,3,2,2,1,520000,1,1');
  assert.equal(rows[8], '2025-03-22,1404/01/02,5,0,4,1,0,0,0,2');
  for (const entry of rows.slice(1)) assert.match(entry, /^\d{4}-\d{2}-\d{2},\d{4}\/\d{2}\/\d{2}(,\d+){8}$/);
});

test('prioritize missing payments, open appointments, prior days and tomorrow’s prices', () => {
  const data = overview();
  assert.match(build(data).advice, /صندوق/);
  data.today.payments_unrecorded = 0;
  assert.match(build(data).advice, /۲ نوبت باز امروز/);
  data.today.reserved = 0;
  assert.match(build(data).advice, /روزهای قبل/);
  for (const day of data.trend) day.payments_unrecorded = 0;
  assert.match(build(data).advice, /قیمت ۲ نوبت/);
  data.tomorrow.prices_unset = 0;
  assert.match(build(data).advice, /همکاران/);
});

test('unknown fields, formula cells, impossible dates and untrusted values never pass through', () => {
  const secret = 'نام محرمانه 09123456789';
  const input = overview();
  Object.defineProperty(input, 'appointments', {get() { throw new Error('appointments accessed'); }});
  input.customer = secret;
  input.definitions = {revenue_toman: secret};
  input.today.customer_name = secret;
  input.today.phone = '09123456789';
  input.today.revenue_toman = '=1+9';
  input.today.note = '+cmd';
  input.today.no_show = {toString() { throw new Error('coerced'); }};
  input.today.completed = '09123456789';
  input.today.reserved = -9;
  input.today.prices_unset = NaN;
  input.today.cancelled = 1.5;
  input.today.payments_unrecorded = Infinity;
  input.tomorrow.date = '2025-02-31';
  input.trend[0].date = '2025-03-15\r\n=1+9';
  input.trend[1].date = '@cmd';
  const result = build(input);
  assert.doesNotMatch(JSON.stringify(result), /محرمانه|09123456789|=1\+9|cmd|2025-02-31/);
  assert.equal(result.tomorrow.date, '');
  for (const [key, number] of Object.entries(result.today)) {
    if (!['date', 'jalali', 'total_appointments'].includes(key)) assert.equal(number, 0);
  }
});

test('empty payloads and missing fields produce no bogus CSV dates', () => {
  const result = build(null);
  assert.equal(result.week.revenue_toman, 0);
  assert.equal(result.csv.split('\r\n').length, 1);
  assert.doesNotMatch(result.text, /undefined|null|NaN/);
  assert.equal(build({date: '2025-03-21', today: {}}).today.jalali, '1404/01/01');
});
