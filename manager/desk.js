"use strict";
(()=>{const $=id=>document.getElementById(id),host=$('view-desk');if(!host)return;const api=(...a)=>window.Salon.api(...a),esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));let entries=[],closures=[],loaded=false;const fa=n=>new Intl.NumberFormat('fa-IR').format(n),date=s=>s?new Intl.DateTimeFormat('fa-IR',{dateStyle:'medium',timeZone:'Asia/Tehran'}).format(new Date(s.length===10?s+'T12:00:00+03:30':s)):'—',stateLabels={waiting:'منتظر نوبت',contacted:'تماس گرفته شد',booked:'نوبت ثبت شد',cancelled:'لغو درخواست'};
const alertLabels={
  invited:'در انتظار پذیرش دعوت در تلگرام',invite_expired:'مهلت دعوت تمام شد',
  waiting:'اعلان فعال است',sending:'در حال ارسال اعلان',sent:'اعلان در تلگرام ارسال شد',
  cancelled:'اعلان متوقف شد',expired:'مهلت اعلان تمام شد',failed:'اعلان ارسال نشد',
  unknown:'نتیجهٔ ارسال نامشخص است. پیش از دعوت دوباره با مشتری هماهنگ کنید.'
};
function alertControls(entry){
  const status=entry.alert_status;
  const label=alertLabels[status]||'';
  const text=label?`<p class="desk-alert-label">${esc(label)}</p>`:'';
  if(entry.expired||entry.status!=='waiting'||status==='sending')return text;
  const action=['waiting','invited'].includes(status)?'مدیریت اعلان':'دعوت به اعلان';
  return text+`<button type="button" class="button button-subtle" data-alert-entry="${esc(entry.id)}" aria-label="${esc(action+' برای '+entry.customer_name)}">${action}</button>`;
}

function bindAlerts(){
  const dialog=$('alertDialog'),issue=$('alertIssue'),withdraw=$('alertWithdraw');
  const code=$('alertCommand'),note=$('alertFeedback'),copy=$('alertCopy'),error=$('alertError');
  let current=null,expiryTimer=null,busy=false,dirty=false;
  function clearCommand(){
    clearTimeout(expiryTimer);
    code.value='';$('alertCodeBox').hidden=true;
    note.textContent='';error.hidden=true;
  }
  function show(entry){
    current={...entry};dirty=false;clearCommand();
    const status=current.alert_status;
    $('alertCustomer').textContent=entry.customer_name+' · '+entry.service_name+' · '+date(entry.date_from)+' تا '+date(entry.date_to);
    $('alertPolicy').textContent=status==='waiting'
      ?'مشتری پذیرفته است که یک بار در تلگرام از زمان آزاد باخبر شود. توقف اعلان، درخواست انتظار را حذف نمی‌کند.'
      :'دعوت یک‌بارمصرف است و ۱۵ دقیقه اعتبار دارد. فقط برای خود مشتری بفرستید. مشتری با فرستادن دستور به بات سالن در گفت‌وگوی خصوصی، یک اعلان زمان آزاد را می‌پذیرد. نوبتی رزرو نمی‌شود.';
    issue.hidden=status==='waiting';issue.textContent=status==='invited'?'جایگزینی دعوت قبلی':'ساخت دعوت خصوصی';
    withdraw.hidden=!['waiting','invited'].includes(status);
    withdraw.textContent=status==='waiting'?'توقف اعلان':'باطل کردن دعوت';
    dialog.showModal();
  }
  async function change(action){
    if(!current||busy)return;
    const entry=current;
    busy=true;dirty=true;error.hidden=true;
    issue.disabled=withdraw.disabled=copy.disabled=true;
    note.textContent=action==='invite'?'در حال ساخت دعوت…':'در حال ثبت تغییر…';
    try{
      const data=await api('/api/desk/waitlist/'+encodeURIComponent(entry.id)+'/'+action,
        {method:'POST',body:{expected_version:entry.version}});
      if(current!==entry||!dialog.open)return;
      if(action==='withdraw'){
        dialog.close();
        window.Salon.toast('دعوت یا اعلان متوقف شد. درخواست انتظار باقی ماند.');
        return;
      }
      entry.version=data.version;
      code.value=data.command;
      const until=new Intl.DateTimeFormat('fa-IR',{hour:'2-digit',minute:'2-digit',timeZone:'Asia/Tehran'}).format(new Date(data.expires_at));
      $('alertDestination').textContent=(data.bot_username?'بات @'+data.bot_username:'بات سالن')+' · معتبر تا '+until+' به وقت تهران';
      $('alertCodeBox').hidden=false;
      issue.hidden=true;withdraw.hidden=false;withdraw.textContent='باطل کردن دعوت';
      note.textContent='پس از بستن این پنجره، کد دوباره نمایش داده نمی‌شود.';
      expiryTimer=setTimeout(()=>{clearCommand();issue.hidden=false;withdraw.hidden=true;note.textContent='مهلت این دعوت تمام شد.';},15*60*1000);
    }catch(e){
      if(current===entry){clearCommand();error.textContent=e.message;error.hidden=false;}
    }finally{
      busy=false;issue.disabled=withdraw.disabled=copy.disabled=false;
      if(current===entry&&dialog.open&&code.value)copy.focus();
      if(!current)refresh();
    }
  }
  host.addEventListener('click',e=>{
    const button=e.target.closest('[data-alert-entry]');
    if(!button||busy)return;
    const entry=entries.find(x=>x.id===button.dataset.alertEntry);
    if(entry)show(entry);
  });
  issue.onclick=()=>change('invite');withdraw.onclick=()=>change('withdraw');
  copy.onclick=async()=>{
    if(!code.value)return;
    try{await navigator.clipboard.writeText(code.value);note.textContent='دستور کپی شد. فقط برای همین مشتری بفرستید.';}
    catch{code.focus();code.select();note.textContent='کپی خودکار ممکن نشد. متن انتخاب‌شده را کپی کنید.';}
  };
  $('alertClose').onclick=()=>dialog.close();
  dialog.addEventListener('close',()=>{
    clearCommand();current=null;
    if(dirty&&!busy)refresh();
  });
  window.addEventListener('pagehide',()=>{clearCommand();if(dialog.open)dialog.close();});
}
function init(){if(loaded)return;loaded=true;const manager=window.Salon.state.auth?.role==='manager';host.innerHTML=`<div class="page-heading"><div><h1>پیگیری و زمان‌های بسته</h1><p>درخواست‌های بدون نوبت را نگه دارید و برنامهٔ واقعی سالن را مشخص کنید.</p></div><button id="deskRefresh" class="button button-subtle">تازه‌سازی</button></div><p id="deskError" class="global-error" role="alert" hidden></p><div class="desk-columns"><section class="panel"><div class="panel-heading"><div><h2>فهرست انتظار</h2><p>ثبت این درخواست، نوبت قطعی ایجاد نمی‌کند.</p></div><span id="waitCount" class="status-tag neutral"></span></div><label class="field">وضعیت درخواست<select id="waitFilter"><option value="waiting">منتظر نوبت</option><option value="contacted">تماس گرفته شد</option><option value="booked">نوبت ثبت شد</option><option value="cancelled">لغوشده</option><option value="">همه</option></select></label><div id="waitEntries" aria-live="polite"></div></section><section class="panel"><h2>افزودن درخواست</h2><form id="waitForm" class="desk-form"><div class="form-grid"><label class="field">نام مشتری<input name="customer_name" required maxlength="100"></label><label class="field">تلفن<input name="phone" type="tel" required maxlength="30" dir="ltr"></label></div><label class="field">خدمت<select name="service_id" required></select></label><label class="field">متخصص دلخواه<select name="staff_id"><option value="">هر متخصص آزاد</option></select></label><div class="form-grid"><label class="field">از تاریخ<input name="date_from" type="date" required></label><label class="field">تا تاریخ<input name="date_to" type="date" required></label></div><label class="field">توضیح مشتری<textarea name="notes" rows="2" maxlength="2000"></textarea></label><p class="form-error" role="alert" hidden></p><button class="button button-primary">ثبت در فهرست انتظار</button></form></section></div><section class="panel desk-closures"><div class="panel-heading"><div><h2>تعطیلی و مرخصی متخصص‌ها</h2><p>${manager?'بازه‌ای که با نوبت فعال تداخل دارد پذیرفته نمی‌شود.':'این زمان‌ها توسط مدیر تعیین می‌شوند و قابل رزرو نیستند.'}</p></div></div><div id="closureEntries"></div>${manager?`<details><summary>افزودن زمان بسته</summary><form id="closureForm" class="desk-form"><label class="field">عنوان<input name="title" required maxlength="200" placeholder="مثلاً مرخصی متخصص رنگ"></label><label class="field">محدوده<select name="staff_id"><option value="">تمام سالن</option></select></label><div class="form-grid"><label class="field">شروع (ساعت تهران)<input name="start_at" type="datetime-local" required></label><label class="field">پایان (ساعت تهران)<input name="end_at" type="datetime-local" required></label></div><p class="form-error" role="alert" hidden></p><button class="button button-primary">ثبت زمان بسته</button></form></details>`:''}</section>${manager?'<section class="panel desk-audit"><h2>تاریخچهٔ تغییرات پیگیری و تعطیلی</h2><div id="deskAudit"></div></section>':''}<dialog id="waitDialog" class="action-dialog"><div class="dialog-heading"><h2>پیگیری درخواست</h2><button type="button" class="button button-subtle" id="waitClose">بستن</button></div><form id="waitUpdateForm" class="desk-form"><label class="field">وضعیت<select name="status">${Object.entries(stateLabels).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label><label class="field">شناسهٔ نوبت قطعی<input name="appointment_id" placeholder="فقط برای وضعیت «نوبت ثبت شد»" maxlength="100"></label><p class="field-hint">ابتدا نوبت را در دفتر نوبت‌ها ثبت کنید؛ شناسهٔ همان نوبت اینجا بررسی می‌شود.</p><label class="field">یادداشت پیگیری<textarea name="notes" rows="3" maxlength="2000"></textarea></label><p class="form-error" role="alert" hidden></p><button class="button button-primary">ذخیرهٔ پیگیری</button></form></dialog><dialog id="alertDialog" class="action-dialog" aria-labelledby="alertTitle" aria-describedby="alertPolicy">
<div class="dialog-heading"><h2 id="alertTitle">اعلان زمان آزاد</h2><button type="button" class="button button-subtle" id="alertClose" autofocus>بستن</button></div>
<p id="alertCustomer"></p><p id="alertPolicy"></p>
<div id="alertCodeBox" hidden><label class="field"><span id="alertDestination"></span>
<input id="alertCommand" dir="ltr" readonly autocomplete="off" spellcheck="false" aria-label="دستور خصوصی تلگرام"></label>
<button type="button" class="button button-primary" id="alertCopy">کپی دستور</button></div>
<p id="alertFeedback" role="status"></p><p id="alertError" class="form-error" role="alert" hidden></p>
<div class="desk-row-actions"><button type="button" class="button button-primary" id="alertIssue">ساخت دعوت خصوصی</button>
<button type="button" class="button button-subtle" id="alertWithdraw" hidden>توقف اعلان</button></div></dialog>`;
const style=document.createElement('style');style.textContent='.desk-columns{display:grid;grid-template-columns:1.25fr 1fr;gap:24px}.desk-form{display:grid;gap:16px;margin-top:20px}.desk-closures,.desk-audit{margin-top:24px}.desk-row{display:flex;align-items:center;justify-content:space-between;gap:16px;border-bottom:1px solid var(--border);padding:20px 0}.desk-row p{color:var(--muted);font-size:12px;margin-top:5px;overflow-wrap:anywhere}.desk-row strong{display:block}.desk-row-actions{display:flex;flex-wrap:wrap;gap:8px}.desk-empty{padding:36px 16px;text-align:center;color:var(--muted)}.desk-closures summary{cursor:pointer;padding:16px 0;color:var(--primary);min-height:44px}.desk-audit p{font-size:12px;border-bottom:1px solid var(--border);padding:12px 0}.desk-form input,.desk-form select,.desk-form textarea{font-size:16px}@media(max-width:1000px){.desk-columns{grid-template-columns:1fr}}@media(max-width:520px){.desk-row{align-items:flex-start;flex-direction:column}}';document.head.append(style);
style.textContent+='#view-desk .panel{padding:24px}#view-desk .panel-heading{padding:0 0 20px}.desk-columns{align-items:start}.desk-form .field{margin-bottom:0}.desk-row>div{min-width:0}.desk-row strong{overflow-wrap:anywhere}.desk-row p,.desk-audit p{font-size:14px}.desk-row .desk-warning{color:var(--warning)}.desk-row button{min-height:44px}#waitDialog{width:min(520px,calc(100vw - 32px));padding:24px;max-height:calc(100dvh - 32px);overflow:auto;background:var(--surface);color:var(--text);border:1px solid var(--border);border-radius:var(--radius)}#waitDialog::backdrop{background:color-mix(in srgb,var(--text) 35%,transparent)}@media(max-width:520px){#view-desk .panel{padding:18px}.desk-form .form-grid{grid-template-columns:1fr}}';
style.textContent+='#alertDialog{width:min(480px,calc(100vw - 32px));padding:22px;max-height:calc(100dvh - 32px);overflow:auto;background:var(--surface);color:var(--text);border:1px solid var(--border);border-radius:var(--radius)}#alertDialog::backdrop{background:color-mix(in srgb,var(--text) 35%,transparent)}#alertDialog p{margin-block:14px;overflow-wrap:anywhere;line-height:1.9}#alertDialog button{min-height:44px}#alertDialog [hidden]{display:none}#alertCommand{font:16px monospace;max-width:100%;width:100%;text-align:left}#alertPolicy,#alertFeedback{font-size:14px;color:var(--muted)}#alertDialog :focus-visible,#waitEntries button:focus-visible{outline:2px solid currentColor;outline-offset:3px}#alertCustomer{font-weight:600}.desk-row .desk-alert-label{color:var(--text);width:100%}.desk-row-actions{align-items:center}.desk-row>.desk-row-actions{flex:0 1 43%}@media(max-width:520px){.desk-row>.desk-row-actions{width:100%;flex-basis:auto}}';
bindAlerts();updateCatalog();
$('waitForm').elements.service_id.addEventListener('change',updateCatalog);
$('waitForm').elements.staff_id.addEventListener('change',updateCatalog);
$('deskRefresh').onclick=refresh;$('waitFilter').onchange=refresh;$('waitClose').onclick=()=>$('waitDialog').close();$('waitDialog').addEventListener('click',e=>{if(e.target===$('waitDialog'))e.target.close();});
bind('waitForm',async body=>{body.staff_id=body.staff_id||null;return api('/api/desk/waitlist',{method:'POST',body});},true);
bind('closureForm',async body=>{body.staff_id=body.staff_id||null;for(const field of ['start_at','end_at']){if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(body[field]))throw Error('تاریخ و ساعت شروع و پایان را کامل وارد کنید.');body[field]+=(body[field].length===16?':00':'')+'+03:30';}return api('/api/desk/closures',{method:'POST',body});},true);
function bookingField(){const form=$('waitUpdateForm'),input=form.elements.appointment_id,booked=form.elements.status.value==='booked';input.disabled=!booked;input.required=booked;input.inputMode='numeric';input.setAttribute('aria-describedby','waitBookingHint');}
$('waitUpdateForm').elements.status.addEventListener('change',bookingField);$('waitUpdateForm').querySelector('.field-hint').id='waitBookingHint';
bind('waitUpdateForm',async body=>{const form=$('waitUpdateForm');const current=entries.find(x=>String(x.id)===form.dataset.entry);if(!current)throw Error('درخواست پیدا نشد؛ فهرست را تازه‌سازی کنید.');let appointmentId=null;if(body.status==='booked'){const normalized=String(body.appointment_id||'').replace(/[۰-۹٠-٩]/g,c=>String('۰۱۲۳۴۵۶۷۸۹'.includes(c)?'۰۱۲۳۴۵۶۷۸۹'.indexOf(c):'٠١٢٣٤٥٦٧٨٩'.indexOf(c))).trim();appointmentId=Number(normalized);if(!/^\d+$/.test(normalized)||!Number.isSafeInteger(appointmentId)||appointmentId<1)throw Error('شناسهٔ نوبت باید یک عدد صحیح مثبت باشد.');}return api('/api/desk/waitlist/'+encodeURIComponent(current.id),{method:'PATCH',body:{status:body.status,notes:body.notes,appointment_id:appointmentId,expected_version:Number(form.dataset.version)}});},false,()=>$('waitDialog').close());
host.addEventListener('click',async e=>{const edit=e.target.closest('[data-wait-edit]'),del=e.target.closest('[data-closure-delete]');if(edit){const entry=entries.find(x=>String(x.id)===edit.dataset.waitEdit),form=$('waitUpdateForm');if(!entry)return;form.dataset.entry=String(entry.id);form.dataset.version=String(entry.version);form.elements.status.value=entry.status;form.elements.notes.value=entry.notes||'';form.elements.appointment_id.value=entry.appointment_id||'';form.querySelector('[role=alert]').hidden=true;bookingField();$('waitDialog').showModal();}if(del&&!del.disabled&&confirm('این زمان دوباره برای رزرو باز شود؟')){del.disabled=true;try{await api('/api/desk/closures/'+encodeURIComponent(del.dataset.closureDelete),{method:'DELETE'});await refresh();}catch(e){showError(e);del.disabled=false;}}});}
function bind(id,perform,creation,done){const form=$(id);if(!form)return;let key=crypto.randomUUID(),busy=false;form.addEventListener('submit',async e=>{e.preventDefault();if(busy)return;busy=true;const error=form.querySelector('[role=alert]'),body=Object.fromEntries(new FormData(form)),controls=Array.from(form.elements).map(control=>[control,control.disabled]);controls.forEach(([control])=>control.disabled=true);form.setAttribute('aria-busy','true');error.hidden=true;try{if(creation)body.idempotency_key=key;await perform(body);key=crypto.randomUUID();if(creation)form.reset();done?.();await refresh();window.Salon.toast('تغییرات ذخیره شد.');}catch(e){error.textContent=e.message;error.hidden=false;}finally{controls.forEach(([control,disabled])=>control.disabled=disabled);form.removeAttribute('aria-busy');busy=false;}});form.addEventListener('input',()=>{if(!busy)key=crypto.randomUUID();});}
function showError(e){$('deskError').textContent=e.message;$('deskError').hidden=false;}
function updateCatalog(){
  if(!loaded)return;
  for(const field of ['service_id','staff_id']){
    const list=window.Salon.state[field==='service_id'?'services':'staff']||[];
    host.querySelectorAll('[name='+field+']').forEach(select=>{
      const previous=select.value,previousLabel=select.selectedOptions[0]?.textContent||'انتخاب قبلی';
      const restriction=field==='staff_id'&&select.closest('#waitForm')?(window.Salon.state.services.find(s=>String(s.id)===$('waitForm').elements.service_id.value)?.allowed_staff_ids||[]):[];
      const active=list.filter(item=>item.active!==false&&item.active!==0&&(!restriction.length||restriction.includes(String(item.id))));
      const placeholder=field==='service_id'?'انتخاب خدمت':select.closest('#closureForm')?'تمام سالن':restriction.length?'بدون ترجیح؛ هر متخصص مجاز':'هر متخصص آزاد';
      const options='<option value="">'+placeholder+'</option>'+active.map(item=>`<option value="${esc(item.id)}">${esc(item.name)}</option>`).join('');
      // Preserve a draft's unavailable choice explicitly: clearing it could
      // turn a staff-only closure into a whole-salon closure on submission.
      const unavailable=previous&&!active.some(item=>String(item.id)===previous);
      select.innerHTML=options+(unavailable?`<option value="${esc(previous)}">${esc(previousLabel.replace(/ — (?:غیرفعال|غیرفعال یا غیرمجاز)؛ انتخاب تازه لازم است$/,''))} — غیرفعال یا غیرمجاز؛ انتخاب تازه لازم است</option>`:'');
      select.value=previous;
      if(select.closest('#waitForm'))select.setCustomValidity(unavailable?'این انتخاب برای خدمت فعلی مجاز نیست؛ مورد دیگری را انتخاب کنید.':'');
    });
  }
}
let refreshVersion=0;
async function refresh(){
  if(!window.Salon?.state.ready)return;
  init();updateCatalog();const revision=++refreshVersion;
  $('deskError').hidden=true;$('deskRefresh').disabled=true;host.setAttribute('aria-busy','true');
  if(!entries.length)$('waitEntries').innerHTML='<p class="desk-empty">در حال دریافت درخواست‌ها…</p>';
  try{
    const filter=$('waitFilter').value;
    const path='/api/desk/waitlist'+(filter?'?'+new URLSearchParams({status:filter}):'');
    const [wait,closed]=await Promise.all([api(path),api('/api/desk/closures')]);
    if(revision!==refreshVersion)return;
    entries=wait.entries||[];closures=closed.closures||[];
    $('waitCount').textContent=fa(entries.length)+' درخواست';
    $('waitEntries').innerHTML=entries.length?entries.map(x=>`<article class="desk-row"><div><strong>${esc(x.customer_name)}</strong><p>${esc(x.service_name)} · ${esc(x.staff_name||'هر متخصص آزاد')}</p><p>${esc(date(x.date_from))} تا ${esc(date(x.date_to))}</p><a href="tel:${esc(x.phone)}" dir="ltr">${esc(x.phone)}</a><p>${esc(x.notes)}</p>${x.appointment_id?`<p>شناسهٔ نوبت: ${esc(fa(x.appointment_id))}</p>`:''}${x.expired?'<p class="desk-warning">بازهٔ این درخواست گذشته است؛ برای پیگیری، درخواست تازه‌ای ثبت کنید.</p>':''}${x.booking_needs_review?'<p class="desk-warning">نوبت متصل تغییر کرده یا لغو شده است؛ درخواست نیاز به بررسی دارد.</p>':''}</div><div class="desk-row-actions"><span class="status-tag neutral">${esc(stateLabels[x.status]||'نیازمند بررسی')}</span><button class="button button-small" data-wait-edit="${esc(x.id)}" aria-label="${esc('پیگیری درخواست '+x.customer_name)}">پیگیری</button>${alertControls(x)}</div></article>`).join(''):'<p class="desk-empty">در این وضعیت، درخواستی ثبت نشده است.</p>';
    $('closureEntries').innerHTML=closures.length?closures.map(x=>`<article class="desk-row"><div><strong>${esc(x.title)}</strong><p>${esc(x.staff_name||'تمام سالن')} · ${esc(date(x.start_at))} ${esc(x.start_at.slice(11,16))} تا ${esc(date(x.end_at))} ${esc(x.end_at.slice(11,16))}</p></div>${window.Salon.state.auth?.role==='manager'?`<button class="button button-small" data-closure-delete="${esc(x.id)}" aria-label="${esc('باز کردن زمان '+x.title)}">باز کردن زمان</button>`:''}</article>`).join(''):'<p class="desk-empty">زمان بسته‌ای ثبت نشده است.</p>';
    if($('deskAudit')){
      const audit=await api('/api/desk/audit');if(revision!==refreshVersion)return;
      const names={closure_created:'ثبت زمان بسته',closure_deleted:'باز کردن زمان',waitlist_created:'ثبت درخواست انتظار',waitlist_updated:'پیگیری درخواست',invite_created:'ساخت دعوت خصوصی',invite_withdrawn:'توقف دعوت یا اعلان'};
      const stamp=s=>new Intl.DateTimeFormat('fa-IR',{dateStyle:'medium',timeStyle:'short',timeZone:'Asia/Tehran'}).format(new Date(s));
      const events=audit.events||[];
      $('deskAudit').innerHTML=(events.length>20?'<p>۲۰ تغییر اخیر نمایش داده می‌شود.</p>':'')+events.slice(0,20).map(x=>{const details=x.details||{},statusChange=details.from_status!==details.to_status&&details.to_status?` · از «${stateLabels[details.from_status]||''}» به «${stateLabels[details.to_status]||''}»`:'';return `<p>${esc(names[x.action]||'تغییر ثبت‌شده')}${x.entity_label?' · '+esc(x.entity_label):''} · ${esc(x.actor_role==='system'?'اعلان خودکار':x.actor_role==='receptionist'?'منشی':'مدیر')} · ${esc(stamp(x.created_at))}${esc(statusChange)}${details.notes_changed?' · یادداشت ویرایش شد':''}</p>`;}).join('')||'<p class="desk-empty">هنوز تغییری ثبت نشده است.</p>';
    }
  }catch(e){if(revision===refreshVersion){showError(e);if(!entries.length)$('waitEntries').innerHTML='<p class="desk-empty">دریافت اطلاعات انجام نشد؛ دوباره تازه‌سازی کنید.</p>';}}
  finally{if(revision===refreshVersion){$('deskRefresh').disabled=false;host.removeAttribute('aria-busy');}}
}
window.SalonDesk={refresh,updateCatalog};
const deskActive=()=>window.Salon?.state.ready&&window.Salon.state.view==='desk';
// Manager routes already load this view. The reception workspace relies on the shared component.
function loadReception(){if(deskActive()&&window.Salon.state.auth?.role==='receptionist')refresh();}
window.addEventListener('salon-ready',loadReception);
window.addEventListener('hashchange',()=>{
  loadReception();
  if(!deskActive()&&$('alertDialog')?.open)$('alertDialog').close();
});
if(deskActive())refresh();
})();
