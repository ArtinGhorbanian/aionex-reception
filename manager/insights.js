(() => {
  'use strict';
  const root=document.getElementById('view-insights');if(!root)return;
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fa=value=>new Intl.NumberFormat('fa-IR',{maximumFractionDigits:1}).format(value);
  const date=value=>new Intl.DateTimeFormat('fa-IR',{day:'numeric',month:'long',year:'numeric',timeZone:'Asia/Tehran'}).format(new Date(value+'T12:00:00+03:30'));
  let serial=0;
  root.innerHTML=`<div class="page-heading"><div><h1>عملکرد و فرصت‌های پیگیری</h1><p>نتیجهٔ نوبت‌های ثبت‌شده را بررسی کنید و کار بعدی را بشناسید.</p></div></div>
    <div class="insights-toolbar"><label class="field">بازهٔ گزارش<select id="insightsDays"><option value="7">۷ روز کامل گذشته</option><option value="30" selected>۳۰ روز کامل گذشته</option><option value="90">۹۰ روز کامل گذشته</option></select></label><button id="insightsRefresh" class="button button-subtle">تازه‌سازی گزارش</button><p id="insightsPeriod" class="muted"></p></div>
    <p id="insightsError" class="form-error" role="alert" hidden></p><div id="insightsContent" aria-live="polite"></div>`;
  const $=id=>document.getElementById(id);
  const fields=[['appointments','نوبت‌های ثبت‌شده'],['completed','خدمات انجام‌شده'],['no_show','عدم حضور ثبت‌شده'],['cancelled','نوبت‌های لغوشده'],['outcome_unknown','نتیجهٔ مراجعه نامشخص'],['completed_customers','مشتری یکتای خدمات انجام‌شده'],['returning_customers','مشتری با سابقهٔ مراجعه پیش از بازه'],['recorded_revenue_toman','دریافتی ثبت‌شدهٔ خدمات انجام‌شده (تومان)'],['payments_unrecorded','خدمات انجام‌شده بدون مبلغ دریافتی']];
  function render(data){
    const c=data.current,p=data.previous;
    $('insightsPeriod').textContent=date(c.start_date)+' تا '+date(c.end_date)+' · امروز در گزارش نیست';
    const rows=fields.map(([key,label])=>{const delta=c[key]-p[key];return `<tr><th scope="row">${label}</th><td data-label="بازهٔ انتخابی">${fa(c[key])}</td><td data-label="بازهٔ قبل">${fa(p[key])}</td><td data-label="تغییر">${delta===0?'بدون تغییر':fa(Math.abs(delta))+(delta>0?' بیشتر':' کمتر')}</td></tr>`;}).join('');
    const tasks=data.tasks.filter(t=>t.count>0);
    $('insightsContent').innerHTML=`<section class="panel insights-comparison" aria-labelledby="insightsCompareTitle"><div class="panel-heading"><div><h2 id="insightsCompareTitle">مقایسه با بازهٔ قبل</h2><p>بازهٔ قبل: ${date(p.start_date)} تا ${date(p.end_date)}. تغییر عددی، به‌تنهایی نشانهٔ بهتر یا بدتر شدن عملکرد نیست.</p></div></div>${c.appointments===0?'<p class="insights-empty">در بازهٔ انتخابی نوبتی ثبت نشده است؛ بازهٔ دیگری را بررسی کنید.</p>':''}<div class="table-wrap"><table class="data-table insights-table"><thead><tr><th scope="col">شاخص</th><th scope="col">بازهٔ انتخابی</th><th scope="col">بازهٔ قبل</th><th scope="col">تغییر</th></tr></thead><tbody>${rows}</tbody></table></div><div class="insights-rates"><p><strong>نرخ عدم حضور: ${c.no_show_rate==null?'دادهٔ کافی نداریم':fa(c.no_show_rate)+'٪'}</strong><span>${fa(c.no_show)} عدم حضور از ${fa(c.reviewed_visits)} مراجعهٔ با نتیجهٔ مشخص؛ ${fa(c.outcome_unknown)} نوبت هنوز نتیجهٔ نهایی ندارد.</span></p><p><strong>سهم لغو: ${c.cancellation_rate==null?'دادهٔ کافی نداریم':fa(c.cancellation_rate)+'٪'}</strong><span>${fa(c.cancelled)} نوبت لغوشده از ${fa(c.appointments)} نوبت بازه.</span></p></div></section>
    <section class="panel insights-work" aria-labelledby="insightsWorkTitle"><div class="panel-heading"><div><h2 id="insightsWorkTitle">کارهای قابل پیگیری</h2><p>موارد عملیاتی، وضعیت فعلی سالن را نشان می‌دهند؛ نتیجهٔ نامشخص و مبلغ ثبت‌نشده مربوط به بازهٔ گزارش‌اند.</p></div></div>${tasks.length?tasks.map(t=>`<a class="insights-task" href="${esc(t.href)}"><div><h3>${esc(t.title)}</h3><p>${esc(t.description)}</p></div><span>${fa(t.count)} مورد<span aria-hidden="true"> ←</span></span></a>`).join(''):'<p class="insights-empty">در بررسی‌های این بخش، مورد بازی پیدا نشد.</p>'}</section>
    <section class="panel insights-services" aria-labelledby="insightsServicesTitle"><div class="panel-heading"><div><h2 id="insightsServicesTitle">تقاضا و نتیجه، به تفکیک خدمت</h2><p>حداکثر ۲۰ خدمت دارای بیشترین نوبت در همین بازه.</p></div></div>${data.services.length?`<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">خدمت</th><th scope="col">نوبت</th><th scope="col">انجام‌شده</th><th scope="col">عدم حضور</th><th scope="col">لغو</th></tr></thead><tbody>${data.services.map(s=>`<tr><th scope="row">${esc(s.service_name)}</th><td>${fa(s.appointments)}</td><td>${fa(s.completed)}</td><td>${fa(s.no_show)}</td><td>${fa(s.cancelled)}</td></tr>`).join('')}</tbody></table></div>`:'<p class="insights-empty">پس از ثبت نوبت، گزارش خدمات اینجا شکل می‌گیرد.</p>'}</section>
    <details class="insights-definitions"><summary>تعریف شاخص‌ها و محدودیت داده‌ها</summary><ul>${data.definitions.map(d=>`<li>${esc(d)}</li>`).join('')}</ul><h3>منبع ثبت نوبت‌ها</h3><p>${data.sources.length?data.sources.map(s=>esc(({dashboard:'داشبورد',telegram:'بات تلگرام',calendar:'تقویم'})[s.source]||s.source)+': '+fa(s.appointments)).join(' · '):'داده‌ای برای این بازه ثبت نشده است.'}</p><p>از این آمار برای سنجش وضعیت پیش و پس از استقرار استفاده کنید؛ افزایش فروش تضمین‌شده نیست.</p></details>`;
  }
  async function refresh(){
    const salon=window.Salon;if(!salon?.state.ready)return;
    const request=++serial;$('insightsRefresh').disabled=true;$('insightsError').hidden=true;$('insightsContent').setAttribute('aria-busy','true');
    $('insightsContent').innerHTML='<div class="loading-state">در حال محاسبه از دفتر نوبت‌ها…</div>';
    try{const data=await salon.api('/api/insights/performance?days='+$('insightsDays').value);if(request===serial)render(data);}
    catch(error){if(request===serial){$('insightsContent').innerHTML='';$('insightsPeriod').textContent='گزارش دریافت نشد';$('insightsError').textContent=error.message+' با دکمهٔ تازه‌سازی دوباره تلاش کنید.';$('insightsError').hidden=false;}}
    finally{if(request===serial){$('insightsRefresh').disabled=false;$('insightsContent').removeAttribute('aria-busy');}}
  }
  $('insightsDays').addEventListener('change',refresh);$('insightsRefresh').addEventListener('click',refresh);
  window.SalonInsights={refresh};
})();
