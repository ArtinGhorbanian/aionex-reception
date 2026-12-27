"use strict";
(() => {
  const box=document.getElementById('shiftBrief');
  if(!box)return;
  const demo=document.body.classList.contains('public-demo');
  const number=new Intl.NumberFormat('fa-IR');
  const fmt=v=>number.format(v);
  let latest=null;
  let previous='';
  const heading=demo?'گزارش پذیرش':'گزارش شیفت';
  const markup=`<header><span>${heading}</span><small data-brief-date></small></header>
    <div class="brief-data"><div><strong data-count="reserved">–</strong>فعال امروز</div>
    <div><strong data-count="tomorrow">–</strong>رزرو فردا</div>
    <div><strong data-count="completed">–</strong>انجام‌شده امروز</div></div>
    <p data-advice>در حال بررسی دفتر نوبت‌ها…</p>
    <div class="brief-actions"><button type="button" data-report="copy" disabled>کپی خلاصه</button>
    <button type="button" data-report="csv" disabled>دریافت CSV</button></div>
    <span role="status" data-brief-status></span>`;
  box.innerHTML=markup;
  const $=sel=>box.querySelector(sel);
  function refresh(data){
    const summary=data?window.ReceptionBrief.build(data):null;
    latest=summary;
    if(!summary){
      previous='';box.innerHTML=markup;return;
    }
    const {today,tomorrow,advice}=summary;
    if(previous===summary.text+summary.csv)return;
    previous=summary.text+summary.csv;
    $('[data-brief-date]').textContent=today.jalali.replace(/[0-9]/g,n=>fmt(n));
    $('[data-count="reserved"]').textContent=fmt(today.reserved);
    $('[data-count="tomorrow"]').textContent=fmt(tomorrow.reserved);
    $('[data-count="completed"]').textContent=fmt(today.completed);
    $('[data-advice]').textContent=advice;
    box.querySelectorAll('button').forEach(button=>button.disabled=false);
    $('[data-brief-status]').textContent='';
    if(!demo)document.getElementById('reportSummary').textContent='گزارش شیفت و خروجی هفتگی';
  }
  function save(content,type,extension){
    const a=document.createElement('a');
    const blob=new Blob(['\ufeff',content],{type:type+';charset=utf-8'});
    const url=URL.createObjectURL(blob);
    a.href=url;
    a.download=(demo?'aionex-demo-':'aionex-reception-')+latest.today.date+'.'+extension;
    document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),2000);
  }
  box.addEventListener('click',async event=>{
    const action=event.target.closest('button')?.dataset.report;
    if(!action||!latest)return;
    const report=latest;
    const status=$('[data-brief-status]');
    if(action==='csv'){
      save(report.csv,'text/csv','csv');
      status.textContent='گزارش هفت روز گذشته و فردا، بدون نام و شماره.';
    }else{
      const text=(demo?'دموی آزمایشی آیونکس\n':'')+report.text;
      try{
        await navigator.clipboard.writeText(text);
        if(report===latest)status.textContent='خلاصه بدون نام و شماره کپی شد.';
      }catch{
        if(report===latest){
          save(text,'text/plain','txt');
          status.textContent='دسترسی به کپی نبود. خلاصهٔ متنی برای دانلود آماده شد.';
        }
      }
    }
  });
  window.addEventListener('salon-report',e=>refresh(e.detail));
  window.addEventListener('salon-session-expired',()=>refresh(null));
  window.addEventListener('salon-session-cleared',()=>refresh(null));
  refresh(window.Salon?.state?.overview);
})();