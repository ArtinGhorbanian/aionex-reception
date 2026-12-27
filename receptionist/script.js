"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const icons = {
    flower:'<ellipse cx="12" cy="12" rx="4" ry="9"/><ellipse cx="12" cy="12" rx="4" ry="9" transform="rotate(60 12 12)"/><ellipse cx="12" cy="12" rx="4" ry="9" transform="rotate(120 12 12)"/><circle cx="12" cy="12" r="1.5"/>',
    overview:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    calendar:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 11h18M8 15h2M14 15h2M8 18h2"/>',
    'calendar-next':'<path d="M21 12V7a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h7M16 3v4M8 3v4M3 11h18M16 18h6M19 15l3 3-3 3"/>',
    users:'<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/><circle cx="9" cy="7" r="4"/>',
    scissors:'<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="m8.1 8.1 12.4 12.4M8.1 15.9 20.5 3.5M14 14l-2-2"/>',
    book:'<path d="M12 5c-3-2-6-2-10-1v16c4-1 7-1 10 1 3-2 6-2 10-1V4c-4-1-7-1-10 1Zm0 0v16"/>',
    settings:'<path d="m9 3-1 3-3 1v3l-2 2 2 2v3l3 1 1 3h6l1-3 3-1v-3l2-2-2-2V7l-3-1-1-3Z"/><circle cx="12" cy="12" r="3"/>',
    shield:'<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z"/><path d="m9 12 2 2 4-4"/>',
    'check-circle':'<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    wallet:'<path d="M20 8V5a2 2 0 0 0-2-2H5a3 3 0 0 0 0 6h15v11H5a3 3 0 0 1-3-3V6M20 12h-5v5h5"/><path d="M16.5 14.5h.01"/>',
    plus:'<path d="M12 5v14M5 12h14"/>',
    'arrow-right':'<path d="M5 12h14m-6-6 6 6-6 6"/>',
    'arrow-down':'<path d="M12 5v14m6-6-6 6-6-6"/>',
    send:'<path d="m22 2-7 20-4-9-9-4 20-7ZM22 2 11 13"/>',
    'arrow-left':'<path d="M19 12H5m6 6-6-6 6-6"/>',
    'arrow-up':'<path d="M12 19V5m-6 6 6-6 6 6"/>',
    'chevron-right':'<path d="m9 5 7 7-7 7"/>',
    'chevron-left':'<path d="m15 5-7 7 7 7"/>',
    download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/>',
    refresh:'<path d="M20 7v5h-5M4 17v-5h5"/><path d="M6 6a8 8 0 0 1 13 2l1 4M4 12l1 4a8 8 0 0 0 13 2"/>',
    moon:'<path d="M21 13a9 9 0 0 1-10-10 9 9 0 1 0 10 10Z"/>',
    sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/>',
    menu:'<path d="M4 6h16M4 12h16M4 18h16"/>',close:'<path d="m6 6 12 12M18 6 6 18"/>',
    mic:'<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8"/>',
    'mic-off':'<path d="m2 2 20 20M9 9v3a3 3 0 0 0 5.12 2.12M9 5V4a3 3 0 0 1 6 0v5M5 10v2a7 7 0 0 0 12 4.9M19 10v2M12 19v3M8 22h8"/>',
    'phone-off':'<path d="M4 15a15 15 0 0 1 16 0l1 2-3 4-4-2v-3h-4v3l-4 2-3-4 1-2ZM3 3l18 18"/>',
    message:'<path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5Z"/>',
    chart:'<path d="M4 3v17h17M9 15V9M14 15V5M19 15v-4"/>',
    search:'<circle cx="10.5" cy="10.5" r="7.5"/><path d="m16 16 5 5"/>',
    info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7h.01"/>',
    upload:'<path d="M12 16V3m-5 5 5-5 5 5M4 16v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/>',
    file:'<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8l-6-6Zm0 0v6h6M8 13h8M8 17h6"/>',
    trash:'<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/>',
    play:'<path d="m7 3 14 9-14 9V3Z"/>',stop:'<rect x="5" y="5" width="14" height="14" rx="2"/>'
  };
  const icon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name] || icons.info}</svg>`;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fa = value => new Intl.NumberFormat('fa-IR').format(value || 0);
  const state = {ready:false,view:'overview',auth:null,settings:{},services:[],staff:[],appointments:[],overview:null,csrf:'',month:null};
  const labels = {scheduled:'در انتظار تأیید',confirmed:'تأییدشده',arrived:'مشتری رسیده',completed:'انجام‌شده',cancelled:'لغوشده',no_show:'عدم حضور'};
  let toastTimer, refreshTask, customerTimer, customerVersion=0, bookingBusy=false, slotVersion=0, bookingOpenVersion=0;
  const formatDate = value => new Intl.DateTimeFormat('fa-IR',{timeZone:'Asia/Tehran',weekday:'long',day:'numeric',month:'long',year:'numeric'}).format(new Date(value.length===10?value+'T12:00:00+03:30':value));
  const clock = value => new Intl.DateTimeFormat('fa-IR',{timeZone:'Asia/Tehran',hour:'2-digit',minute:'2-digit'}).format(new Date(value));
  const today = () => new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Tehran',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
  function notice(id, text=''){const element=$(id);element.textContent=text;element.hidden=!text;}
  function toast(message){clearTimeout(toastTimer);$('toast').textContent=message;$('toast').hidden=false;toastTimer=setTimeout(()=>$('toast').hidden=true,4500);}
  function paintIcons(scope=document){scope.querySelectorAll('[data-icon]').forEach(el=>el.innerHTML=icon(el.dataset.icon));}
  function setBusy(button,busy,label='در حال ذخیره…'){if(busy){button.dataset.label=button.textContent;button.textContent=label;button.disabled=true;}else{button.textContent=button.dataset.label||button.textContent;button.disabled=false;}}
  function authRedirect(){state.ready=false;location.replace('/signin?role=receptionist');}
  async function api(path,{method='GET',body,timeout=30000,...options}={}){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);
    try{
      const response=await fetch(path,{...options,method,headers:{'Content-Type':'application/json','X-CSRF-Token':state.csrf,...options.headers},body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal,cache:'no-store'});
      const data=await response.json().catch(()=>({}));
      if(!response.ok){const error=new Error(data.detail||'دریافت اطلاعات انجام نشد؛ دوباره تلاش کنید.');error.httpStatus=response.status;error.code=data.code;if(response.status===401&&!path.startsWith('/api/auth/'))authRedirect();throw error;}
      return data;
    }catch(error){if(error.name==='AbortError')throw new Error('پاسخ سرور دیر رسید. پیش از تکرار ثبت، فهرست را بررسی کنید.');throw error;}finally{clearTimeout(timer);}
  }
  window.Salon={state,api,icon,esc,fa,toast,refresh:()=>refresh()};
  function route(){const view=location.hash.slice(1)||'overview';state.view=['overview','calendar','customers','live-chats','desk','deposits','account'].includes(view)?view:'overview';document.querySelectorAll('main>.view').forEach(el=>el.hidden=el.id!=='view-'+state.view);document.querySelectorAll('.reception-nav a').forEach(el=>{if(el.hash==='#'+state.view)el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');});if(state.ready){if(state.view==='deposits')window.SalonDeposits?.refresh();if(state.view==='calendar')loadCalendar().catch(showError);if(state.view==='customers')loadCustomers().catch(showError);if(state.view==='overview')refresh().catch(showError);}}
  function showError(error){$('globalErrorText').textContent=error.message;$('globalError').hidden=false;}
  function option(value,label){return `<option value="${esc(value)}">${esc(label)}</option>`;}
  function formOptions(){
    $('bookingService').innerHTML=state.services.filter(s=>s.active).map(s=>option(s.id,s.name)).join('');
    $('bookingStaff').innerHTML=option('','بدون تخصیص همکار')+state.staff.filter(s=>s.active).map(s=>option(s.id,s.name)).join('');
  }
  function bookingStaffOptions(){
    const service=state.services.find(s=>String(s.id)===$('bookingService').value),allowed=service?.allowed_staff_ids||[],select=$('bookingStaff'),prior=select.value;
    const staff=state.staff.filter(s=>s.active&&(!allowed.length||allowed.includes(String(s.id))));
    select.innerHTML=option('',allowed.length?'انتخاب متخصص مجاز':'بدون تخصیص همکار')+staff.map(s=>option(s.id,s.name)).join('');
    select.required=!!allowed.length;if(staff.some(s=>String(s.id)===prior))select.value=prior;
    return !allowed.length||!!select.value;
  }
  async function refresh(){
    if(!state.ready)return;if(refreshTask)return refreshTask;
    const day=$('chosenDay').value;
    refreshTask=(async()=>{
      const [appointments,overview,waiting]=await Promise.all([api('/api/appointments?day='+encodeURIComponent(day)),api('/api/reception/overview'),api('/api/desk/waitlist?status=waiting')]);
      if(day===$('chosenDay').value){state.appointments=appointments;renderAppointments();}
      state.overview=overview;renderRail(overview,waiting);
      $('globalError').hidden=true;
    })().finally(()=>{refreshTask=null;if(day!==$('chosenDay').value)refresh().catch(showError);});return refreshTask;
  }
  function renderAppointments(){
    $('chosenDayLabel').textContent=formatDate($('chosenDay').value);
    const rows=state.appointments,active=rows.filter(a=>['scheduled','confirmed','arrived'].includes(a.status));
    $('dailyCounts').innerHTML=`<span><strong>${fa(rows.length)}</strong> نوبت ثبت‌شده</span><span><strong>${fa(active.length)}</strong> نوبت فعال</span><span><strong>${fa(rows.filter(a=>a.status==='completed').length)}</strong> انجام‌شده</span>`;
    $('appointmentList').innerHTML=rows.length?rows.map(a=>`<article class="reception-appointment"><time datetime="${esc(a.start_at)}">${clock(a.start_at)}</time><div><h3>${esc(a.customer_name)}</h3><p>${esc(a.service_name)}${a.staff_name?' · '+esc(a.staff_name):''}</p><p>شناسهٔ نوبت: <bdi>${esc(a.id)}</bdi>${a.customer_phone?' · <a href="tel:'+esc(a.customer_phone)+'"><bdi>'+esc(a.customer_phone)+'</bdi></a>':''}</p>${a.notes?'<small>'+esc(a.notes)+'</small>':''}</div><div class="reception-row-end"><span class="status-tag ${a.status==='cancelled'||a.status==='no_show'?'warning':a.status==='completed'?'success':'neutral'}">${labels[a.status]||esc(a.status)}</span><div class="reception-row-actions">${a.manager_only_edit?'<small>اصلاح این نوبت با مدیر سالن است.</small>':'<button class="button button-subtle" data-status="'+esc(a.id)+'">ثبت وضعیت</button>'}${!a.manager_only_edit&&['scheduled','confirmed'].includes(a.status)?'<button class="button button-subtle" data-reschedule="'+esc(a.id)+'">جابه‌جایی</button>':''}</div></div></article>`).join(''):'<div class="reception-empty"><h3>این روز نوبتی ندارد</h3><p>برای مشتری یک زمان آزاد انتخاب و نوبت ثبت کنید.</p><button class="button button-subtle" data-new-booking>ثبت اولین نوبت این روز</button></div>';
  }
  function renderRail(overview,waiting){
    const now=Date.now(),next=(overview.appointments||[]).find(a=>['scheduled','confirmed','arrived'].includes(a.status)&&Date.parse(a.end_at)>now);
    $('nextAppointment').innerHTML=next?`<time class="next-time">${clock(next.start_at)}</time><h3>${esc(next.customer_name)}</h3><p>${esc(next.service_name)}</p><p>${esc(next.staff_name||'همکار مشخص نشده')} · ${labels[next.status]}</p>`:'<p>نوبت فعال دیگری برای ادامهٔ امروز ثبت نشده است.</p>';
    $('attentionCount').textContent=fa(overview.live_chats?.needs_attention||0);
    $('waitingCount').textContent=fa(Array.isArray(waiting)?waiting.length:(waiting.entries||[]).length);
  }
  async function loadCalendar(year,month){
    const query=year?'?year='+year+'&month='+month:'';
    const data=await api('/api/calendar/month'+query);state.month={year:data.year,month:data.month};$('calendarMonthLabel').textContent=data.title;
    const weekdays=data.weekdays.map(d=>`<span class="weekday">${esc(d)}</span>`).join('');
    const empty=Array.from({length:data.days[0]?.weekday||0},()=>'<span aria-hidden="true"></span>').join('');
    $('calendarGrid').innerHTML=weekdays+empty+data.days.map(day=>`<button type="button" data-calendar-day="${day.date}" class="${day.is_today?'today ':''}${day.date===$('chosenDay').value?'selected':''}" aria-label="${esc(formatDate(day.date))}، ${fa(day.appointment_count)} نوبت"><span>${fa(day.jalali_day)}</span><small>${day.appointment_count?fa(day.appointment_count)+' نوبت':'—'}</small></button>`).join('');
  }
  async function loadCustomers(){const version=++customerVersion;const rows=await api('/api/customers?search='+encodeURIComponent($('customerSearch').value));if(version!==customerVersion)return;$('customerList').innerHTML=rows.length?rows.map(c=>`<article class="reception-customer"><div><h2>${esc(c.name)}</h2>${c.phone?'<a href="tel:'+esc(c.phone)+'"><bdi>'+esc(c.phone)+'</bdi></a>':'<p>شماره تماس ثبت نشده است.</p>'}${c.notes?'<p>'+esc(c.notes)+'</p>':''}<p>${fa(c.appointments_count??c.appointment_count??0)} نوبت ثبت‌شده</p></div><button class="button button-subtle" data-customer-book="${esc(c.id)}">ثبت نوبت برای مشتری</button></article>`).join(''):'<div class="reception-empty"><h3>مشتری‌ای پیدا نشد</h3><p>عبارت جستجو را تغییر دهید یا مشتری تازه‌ای اضافه کنید.</p></div>';state.customers=rows;}
  async function openBooking(appointment=null,customer=null){
    if(bookingBusy)return;const turn=++bookingOpenVersion;
    try{const [services,staff]=await Promise.all([api('/api/services'),api('/api/staff')]);if(turn!==bookingOpenVersion)return;state.services=services;state.staff=staff;}
    catch(error){showError(error);return;}
    $('bookingForm').reset();formOptions();$('bookingForm').dataset.idempotency=crypto.randomUUID();$('bookingForm').dataset.appointment=appointment?.id||'';$('bookingForm').dataset.customer=customer?.id||'';
    $('bookingName').value=appointment?.customer_name||customer?.name||'';$('bookingPhone').value=appointment?.customer_phone||customer?.phone||'';
    $('bookingDay').value=appointment?appointment.start_at.slice(0,10):$('chosenDay').value;
    $('bookingService').value=appointment?.service_id||state.services.find(s=>s.active)?.id||'';$('bookingStaff').value=appointment?.staff_id||'';$('bookingNotes').value=appointment?.notes||'';
    $('bookingName').disabled=!!appointment;$('bookingPhone').disabled=!!appointment;$('bookingService').disabled=!!appointment;
    $('bookingTitle').textContent=appointment?'جابه‌جایی نوبت':'ثبت نوبت';$('bookingSubmit').textContent=appointment?'ثبت زمان جدید':'ثبت نوبت';notice('bookingError');$('bookingDialog').showModal();loadSlots().catch(()=>{});
  }
  async function loadSlots(){
    const staffReady=bookingStaffOptions();
    const version=++slotVersion,service=state.services.find(s=>String(s.id)===$('bookingService').value),day=$('bookingDay').value;
    const existing=state.appointments.find(a=>String(a.id)===$('bookingForm').dataset.appointment),price=existing?existing.price_toman:service?.price_toman,duration=existing?(Date.parse(existing.end_at)-Date.parse(existing.start_at))/60000:service?.duration_minutes;
    $('bookingQuote').textContent=service?`${service.name} · ${fa(duration)} دقیقه · ${price==null?'قیمت نیازمند هماهنگی با سالن':fa(price)+' تومان'}${existing?' (مشخصات ثبت‌شدهٔ نوبت)':''}${(existing?.buffer_after_minutes??service?.buffer_after_minutes)?' · '+fa(existing?.buffer_after_minutes??service.buffer_after_minutes)+' دقیقه آماده‌سازی پس از خدمت':''}`:'';
    $('bookingDateHint').textContent=day?formatDate(day):'';$('bookingSlot').disabled=true;$('bookingSubmit').disabled=true;$('bookingSlot').innerHTML=option('','در حال دریافت زمان‌های آزاد…');$('bookingSlotHint').textContent='';
    if(!staffReady){$('bookingSlot').innerHTML=option('','ابتدا متخصص مجاز را انتخاب کنید');$('bookingSlotHint').textContent=$('bookingStaff').options.length>1?'انتخاب متخصص برای این خدمت الزامی است.':'متخصص مجاز فعالی وجود ندارد؛ از مدیر بخواهید تنظیمات خدمت را بررسی کند.';return;}
    if(!service||!day){$('bookingSlot').innerHTML=option('','خدمت و روز را انتخاب کنید');return;}
    const query=new URLSearchParams({day,service_id:service.id});if($('bookingStaff').value)query.set('staff_id',$('bookingStaff').value);if(existing)query.set('appointment_id',existing.id);
    try{const result=await api('/api/slots?'+query);if(version!==slotVersion)return;const slots=Array.isArray(result)?result:(result.slots||[]);$('bookingSlot').innerHTML=slots.length?option('','انتخاب ساعت')+slots.map(s=>option(typeof s==='string'?s:s.start_at,clock(typeof s==='string'?s:s.start_at))).join(''):option('','زمان آزاد پیدا نشد');$('bookingSlot').disabled=!slots.length;$('bookingSlotHint').textContent=slots.length?'زمان هنگام ثبت دوباره بررسی می‌شود.':'خدمت، همکار یا روز دیگری را انتخاب کنید؛ امکان ثبت در فهرست انتظار هم وجود دارد.';}catch(error){if(version!==slotVersion)return;if(version===slotVersion){$('bookingSlot').innerHTML=option('','دریافت زمان‌ها ناموفق بود');notice('bookingError',error.message);}throw error;}
  }
  async function saveBooking(event){event.preventDefault();if(bookingBusy||!$('bookingSlot').value)return;bookingBusy=true;setBusy($('bookingSubmit'),true);notice('bookingError');const id=$('bookingForm').dataset.appointment;
    const form=$('bookingForm'),controls=[...form.querySelectorAll('input,select,textarea')],disabled=controls.map(el=>el.disabled);controls.forEach(el=>el.disabled=true);
    try{const common={start_at:$('bookingSlot').value,staff_id:$('bookingStaff').value||null,notes:$('bookingNotes').value};const body=id?common:{...common,customer_name:$('bookingName').value,phone:$('bookingPhone').value,service_id:$('bookingService').value,idempotency_key:form.dataset.idempotency,expected_service:Object.fromEntries(['name','duration_minutes','price_toman','buffer_after_minutes','allowed_staff_ids'].map(key=>[key,state.services.find(s=>String(s.id)===$('bookingService').value)[key]])),...(form.dataset.customer?{customer_id:form.dataset.customer}:{})};const result=await api(id?'/api/appointments/'+encodeURIComponent(id):'/api/appointments',{method:id?'PATCH':'POST',body});$('chosenDay').value=$('bookingDay').value;$('bookingDialog').close();toast('نوبت '+fa(result.id)+' ذخیره شد.');location.hash='overview';await refresh().catch(error=>showError(new Error('نوبت ذخیره شد؛ تازه‌سازی فهرست انجام نشد. '+error.message)));}catch(error){notice('bookingError',error.message);}finally{bookingBusy=false;controls.forEach((el,i)=>el.disabled=disabled[i]);setBusy($('bookingSubmit'),false);$('bookingSubmit').disabled=!$('bookingSlot').value;}}
  function openStatus(id){const a=state.appointments.find(a=>String(a.id)===String(id));if(!a)return;$('statusForm').dataset.appointment=a.id;$('statusSummary').textContent=a.customer_name+' · '+a.service_name+' · '+clock(a.start_at);$('appointmentStatus').value=a.status;const future=Date.parse(a.start_at)>Date.now();[...$('appointmentStatus').options].forEach(o=>o.disabled=future&&['arrived','completed','no_show'].includes(o.value));$('appointmentNote').value=a.notes||'';notice('statusError');$('statusDialog').showModal();}
  async function saveStatus(event){event.preventDefault();const button=$('saveStatus');if(button.disabled)return;setBusy(button,true);$('statusDialog').dataset.busy='true';notice('statusError');try{await api('/api/appointments/'+encodeURIComponent($('statusForm').dataset.appointment),{method:'PATCH',body:{status:$('appointmentStatus').value,notes:$('appointmentNote').value}});$('statusDialog').close();toast('وضعیت نوبت ذخیره شد.');await refresh();}catch(error){notice('statusError',error.message);}finally{delete $('statusDialog').dataset.busy;setBusy(button,false);}}
  async function saveCustomer(event){event.preventDefault();const button=$('saveCustomer');if(button.disabled)return;setBusy(button,true);$('customerDialog').dataset.busy='true';notice('customerError');try{await api('/api/customers',{method:'POST',body:{name:$('customerName').value,phone:$('customerPhone').value,notes:$('customerNote').value}});$('customerDialog').close();toast('اطلاعات مشتری ذخیره شد.');await loadCustomers();}catch(error){notice('customerError',error.message);}finally{delete $('customerDialog').dataset.busy;setBusy(button,false);}}
  async function savePassword(event){event.preventDefault();notice('passwordError');if($('newPassword').value!==$('repeatPassword').value){notice('passwordError','تکرار رمز با رمز جدید یکسان نیست.');return;}const button=$('savePassword');if(button.disabled)return;setBusy(button,true);try{const result=await api('/api/auth/change-password',{method:'POST',body:{current_password:$('currentPassword').value,password:$('newPassword').value}});state.csrf=result.csrf_token;$('passwordForm').reset();toast('رمز تغییر کرد؛ نشست‌های قبلی حساب شما باطل شدند.');}catch(error){notice('passwordError',error.message);}finally{setBusy(button,false);}}
  function dayShift(delta){const chosen=new Date($('chosenDay').value+'T12:00:00Z');chosen.setUTCDate(chosen.getUTCDate()+delta);$('chosenDay').value=chosen.toISOString().slice(0,10);refresh().catch(showError);}
  function monthShift(delta){if(!state.month)return;let {year,month}=state.month;month+=delta;if(month<1){year--;month=12;}if(month>12){year++;month=1;}loadCalendar(year,month).catch(showError);}
  function theme(){let dark=document.documentElement.dataset.theme==='dark';$('themeButton').innerHTML=icon(dark?'sun':'moon');$('themeButton').setAttribute('aria-label',dark?'فعال کردن حالت روشن':'فعال کردن حالت تیره');}
  document.addEventListener('click',event=>{const open=event.target.closest('[data-new-booking]'),reschedule=event.target.closest('[data-reschedule]'),status=event.target.closest('[data-status]'),close=event.target.closest('[data-close-dialog]'),calendar=event.target.closest('[data-calendar-day]'),customer=event.target.closest('[data-customer-book]');if(open)openBooking();if(reschedule)openBooking(state.appointments.find(a=>String(a.id)===reschedule.dataset.reschedule));if(status)openStatus(status.dataset.status);if(close&&!bookingBusy&&!$(close.dataset.closeDialog).dataset.busy)$(close.dataset.closeDialog).close();if(calendar){$('chosenDay').value=calendar.dataset.calendarDay;location.hash='overview';}if(customer)openBooking(null,state.customers.find(c=>String(c.id)===customer.dataset.customerBook));});
  $('bookingForm').addEventListener('submit',saveBooking);$('statusForm').addEventListener('submit',saveStatus);$('customerForm').addEventListener('submit',saveCustomer);$('passwordForm').addEventListener('submit',savePassword);
  ['statusDialog','customerDialog'].forEach(id=>$(id).addEventListener('cancel',event=>{if($(id).dataset.busy)event.preventDefault();}));
  $('bookingDialog').addEventListener('close',()=>{slotVersion++;});
  $('bookingDialog').addEventListener('cancel',event=>{if(bookingBusy)event.preventDefault();});
  ['bookingService','bookingStaff','bookingDay'].forEach(id=>$(id).addEventListener('change',()=>{notice('bookingError');loadSlots().catch(()=>{});}));$('bookingSlot').addEventListener('change',()=>$('bookingSubmit').disabled=!$('bookingSlot').value);
  $('chosenDay').addEventListener('change',()=>{if($('chosenDay').value)refresh().catch(showError);});$('previousDay').onclick=()=>dayShift(-1);$('nextDay').onclick=()=>dayShift(1);$('todayButton').onclick=()=>{$('chosenDay').value=today();refresh().catch(showError);};$('refreshAppointments').onclick=()=>refresh().catch(showError);$('retryButton').onclick=()=>{if(state.ready){refresh().catch(showError);route();}else boot();};
  $('monthBefore').onclick=()=>monthShift(-1);$('monthAfter').onclick=()=>monthShift(1);$('currentMonth').onclick=()=>loadCalendar().catch(showError);
  $('newCustomer').onclick=()=>{$('customerForm').reset();notice('customerError');$('customerDialog').showModal();};$('customerSearch').addEventListener('input',()=>{clearTimeout(customerTimer);customerTimer=setTimeout(()=>loadCustomers().catch(showError),250);});
  $('receptionLogout').onclick=async()=>{try{await api('/api/auth/logout',{method:'POST',body:{}});sessionStorage.removeItem('salon-live-pending');location.replace('/signin?role=receptionist');}catch(error){showError(error);}};
  $('themeButton').onclick=()=>{document.documentElement.dataset.theme=document.documentElement.dataset.theme==='dark'?'light':'dark';try{localStorage.setItem('salon-theme',document.documentElement.dataset.theme);}catch{}theme();};
  window.addEventListener('hashchange',route);document.addEventListener('visibilitychange',()=>{if(!document.hidden&&state.ready&&state.view==='overview')refresh().catch(showError);});
  async function boot(){try{const data=await api('/api/bootstrap');state.csrf=data.csrf_token;if(!data.auth?.authenticated){authRedirect();return;}if(data.auth.role!=='receptionist'){location.replace('/');return;}Object.assign(state,{auth:data.auth,role:data.auth.role,settings:data.settings,services:data.services,staff:data.staff,ready:true});document.querySelectorAll('[data-salon-name]').forEach(el=>el.textContent=state.settings.salon_name);$('salonPhone').innerHTML=state.settings.phone?'<a href="tel:'+esc(state.settings.phone)+'"><bdi>'+esc(state.settings.phone)+'</bdi></a>':'شمارهٔ سالن ثبت نشده است.';$('salonAddress').textContent=state.settings.address||'آدرس سالن هنوز ثبت نشده است.';formOptions();window.dispatchEvent(new Event('salon-ready'));route();}catch(error){showError(error);}}
  try{document.documentElement.dataset.theme=localStorage.getItem('salon-theme')||'light';}catch{}paintIcons();theme();$('chosenDay').value=today();$('deskToday').textContent=formatDate(today());route();boot();
})();
