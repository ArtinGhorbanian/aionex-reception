"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const salon = window.Salon;
  const {api, esc, fa, icon, toast, openDialog, submitForm} = salon;
  const demo = {status:null, conversations:[], selected:null, leads:[], sales:[], leadPage:1, salePage:1, failures:0, timer:null, controller:null, busy:false, expired:false, signatures:{}};
  const privacy = 'فقط اطلاعات آزمایشی وارد کنید. پیام‌ها و فایل‌های این دمو تا ۲۴ ساعت در سرور نگهداری می‌شوند. برای پاسخ هوشمند، پیام و بخش‌های مرتبط منابع ممکن است به OpenAI ارسال شود. پیام تلگرام توسط تلگرام نیز پردازش می‌شود.';
  const list = (data,key) => Array.isArray(data) ? data : data?.[key] || data?.items || [];
  const normalize = text => String(text ?? '').replace(/[يى]/g,'ی').replace(/ك/g,'ک').replace(/[۰-۹]/g,d=>'۰۱۲۳۴۵۶۷۸۹'.indexOf(d)).replace(/[٠-٩]/g,d=>'٠١٢٣٤٥٦٧٨٩'.indexOf(d)).toLowerCase();
  const stamp = value => { if(!value) return 'زمان ثبت نشده'; const date=new Date(typeof value==='number'?value*1000:value); return Number.isNaN(+date)?'زمان ثبت نشده':new Intl.DateTimeFormat('fa-IR',{timeZone:'Asia/Tehran',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}).format(date); };
  const channelName = channel => /telegram/i.test(channel || '') ? 'تلگرام' : channel === 'web' ? 'چت داخل سایت' : channel === 'sample' ? 'نمونهٔ ساختگی' : /voice/i.test(channel || '') ? 'صوتی' : 'دستیار مدیر';
  const empty = (title,description,action='') => `<div class="empty-state"><span class="empty-icon">${icon('message')}</span><h3>${esc(title)}</h3><p>${esc(description)}</p>${action}</div>`;
  const consent = () => `<label class="demo-consent"><input type="checkbox" required><span>با پردازش دادهٔ آزمایشی طبق توضیح بالا موافقم؛ اطلاعات شخصی یا محرمانه وارد نمی‌کنم.</span></label>`;

  function connection(text,failed=false) {
    $('demoLiveStatus').textContent=text;
    $('demoLiveStatus').dataset.state=failed?'error':'ready';
    $('demoRetry').hidden=!failed;
  }

  function renderStable(id,html,key=id) {
    if(demo.signatures[key]===html) return;
    const target=$(id), focus=target.contains(document.activeElement)?document.activeElement?.dataset?.conversation:null;
    target.innerHTML=html; demo.signatures[key]=html;
    if(focus) Array.from(target.querySelectorAll('[data-conversation]')).find(el=>el.dataset.conversation===focus)?.focus({preventScroll:true});
  }

  function pagination(kind,page,count) {
    const pages=Math.max(1,Math.ceil(count/25));
    return pages>1?`<div class="list-footer"><span>صفحهٔ ${fa(page)} از ${fa(pages)}</span><div class="page-count"><button class="button button-small" data-demo-page="${kind}" data-page="${page-1}" ${page<=1?'disabled':''}>قبلی</button><button class="button button-small" data-demo-page="${kind}" data-page="${page+1}" ${page>=pages?'disabled':''}>بعدی</button></div></div>`:'';
  }

  function displayStatus(data) {
    demo.status=data;
    demo.lastStatus=Date.now();
    const expires=new Date(data.expires_at);
    demo.expired=Number.isFinite(+expires)&&expires.getTime()<=Date.now();
    $('demoExpiry').textContent=demo.expired?'اعتبار این دمو تمام شده؛ برای ادامه «شروع دوباره» را انتخاب کنید.':Number.isFinite(+expires)?'اعتبار تا '+stamp(data.expires_at)+' به وقت تهران':'اعتبار دمو: ۲۴ ساعت از شروع';
    const telegram=data.telegram||{},telegramReady=telegram.configured&&telegram.running&&telegram.verified;
    document.querySelectorAll('[data-telegram-link]').forEach(button=>button.disabled=demo.expired||!telegramReady);
    $('demoTelegramStatus').textContent=!telegramReady?'تلگرام فعلاً غیرفعال است. چت داخل سایت کار می‌کند.':telegram.linked?'تلگرام شما به همین دمو متصل است.':'چت داخل سایت آماده است؛ اتصال تلگرام اختیاری است.';
    $('demoSeedNotice').textContent=data.seed_notice || 'فقط خدمات، همکار و ساعت کاری اولیه نمونه و قابل ویرایش‌اند؛ مشتری، گفت‌وگو، نوبت و فروش ساختگی ثبت نشده است.';
    const fileLabel=$('knowledgeFile').closest('label').querySelector('span:not([data-icon])');
    if(fileLabel) fileLabel.textContent='متن، Markdown، PDF، CSV یا JSON · تا '+fa((data.limits?.upload_bytes || 2*1024*1024)/1024/1024)+' مگابایت · حداکثر '+fa(data.limits?.documents || 10)+' منبع';
    if(demo.expired) connection('اعتبار دمو به پایان رسید. شروع دوباره، یک فضای خالی می‌سازد.',true);
  }

  async function loadStatus(options={}) { const result=await api('/api/demo/status',options); displayStatus(result); return result; }

  let consentRequest=null;
  salon.ensureDemoConsent=async()=>{
    if(demo.status?.consent) return;
    if(!consentRequest) consentRequest=api('/api/demo/consent',{method:'POST',body:{accepted:true}}).then(()=>{if(demo.status)demo.status.consent=true;}).finally(()=>{consentRequest=null;});
    await consentRequest;
  };

  async function loadStaff() {
    const result=await api('/api/staff');salon.state.staff=list(result,'staff');
    $('demoStaffList').innerHTML=salon.state.staff.length?salon.state.staff.map(person=>`<div class="demo-staff-row"><div><strong>${esc(person.name)}</strong><p class="muted">${person.active===false||person.active===0?'غیرفعال': 'فعال'}${person.role?' · '+esc(person.role):''}</p></div><button type="button" class="button button-small" data-edit-staff="${esc(person.id)}">ویرایش</button></div>`).join(''):empty('همکاری ثبت نشده است.','یک همکار آزمایشی برای خدمات سالن اضافه کنید.');
  }

  function staffForm(id) {
    const person=salon.state.staff.find(item=>String(item.id)===String(id));
    openDialog(person?'ویرایش همکار':'افزودن همکار آزمایشی',`<form id="demoStaffForm" class="dialog-form"><label class="field">نام آزمایشی همکار<input name="name" required maxlength="100" autocomplete="off"></label><label class="field">نقش <span class="optional">اختیاری</span><input name="role" maxlength="100" placeholder="مثلاً متخصص مو"></label><label class="demo-consent"><input name="active" type="checkbox" ${person?.active===false||person?.active===0?'':'checked'}><span>این همکار فعال و قابل انتخاب برای نوبت است.</span></label><p class="field-hint">غیرفعال کردن همکار، سابقهٔ نوبت‌های ثبت‌شده را حذف نمی‌کند.</p>${actions('ذخیرهٔ همکار')}</form>`);
    const form=$('demoStaffForm');if(person){form.elements.name.value=person.name;form.elements.role.value=person.role||'';}
    form.onsubmit=async event=>{event.preventDefault();const body={name:form.elements.name.value,role:form.elements.role.value,active:form.elements.active.checked};if(person)body.id=person.id;try{await submitForm(form,'/api/staff',body,'POST','اطلاعات همکار ذخیره شد.');$('actionDialog').close();await loadStaff();}catch{}};
  }

  async function loadConversations(options={}) {
    const result=await api('/api/conversations',options);
    if(options.signal?.aborted) return;
    demo.conversations=list(result,'conversations');
    const idOf=item=>String(item.id ?? item.session_id);
    if(demo.selected&&!demo.conversations.some(item=>idOf(item)===demo.selected)) demo.selected=null;
    if(!demo.selected&&demo.conversations.length) demo.selected=idOf(demo.conversations[0]);
    const html=demo.conversations.length?demo.conversations.slice(0,200).map((item,index)=>{
      const id=idOf(item), selected=id===demo.selected;
      return `<button type="button" class="conversation-item${selected?' selected':''}" data-conversation="${esc(id)}" aria-pressed="${selected}"><span class="conversation-item-title">${esc(item.customer_name || item.name || channelName(item.channel)+' · گفت‌وگو '+fa(index+1))}</span><span class="conversation-preview">${esc(item.last_message || 'پیامی ثبت نشده')}</span><span class="conversation-meta">${esc(channelName(item.channel))} · ${fa(item.message_count ?? 0)} پیام · ${esc(stamp(item.updated_at || item.created_at))}</span></button>`;
    }).join(''):empty('هنوز گفت‌وگویی ندارید.','در تلگرام Start را بزنید و دربارهٔ یک خدمت نمونه بپرسید.');
    renderStable('conversationList',html);
    if(demo.selected) await loadConversation(demo.selected,options);
    else {
      $('conversationDetailTitle').textContent='متن گفت‌وگو';
      $('conversationChannel').textContent='پیام‌ها فقط برای همین دمو نمایش داده می‌شوند.';
      renderStable('conversationMessages',empty('منتظر اولین پیام شما هستیم.','گفت‌وگو و پاسخ منشی پس از ثبت، اینجا نمایش داده می‌شوند.'));
    }
  }

  async function loadConversation(id,options={}) {
    const data=await api('/api/conversations/'+encodeURIComponent(id),options);
    if(demo.selected!==id||options.signal?.aborted) return;
    const messages=list(data,'messages').filter(item=>['user','assistant','manager','bot'].includes(item.role));
    const selected=demo.conversations.find(item=>String(item.id ?? item.session_id)===id);
    $('conversationDetailTitle').textContent=selected?.customer_name || selected?.name || 'متن گفت‌وگو';
    $('conversationChannel').textContent=channelName(selected?.channel)+' · '+fa(messages.length)+' پیام ثبت‌شده';
    const container=$('conversationMessages');
    const atBottom=container.scrollHeight-container.scrollTop-container.clientHeight<80;
    const html=messages.length?messages.map(message=>`<article class="demo-message ${message.role==='assistant'||message.role==='bot'?'assistant':'user'}"><div class="demo-message-heading"><strong>${message.role==='assistant'||message.role==='bot'?'منشی':'شما'}</strong><time>${esc(stamp(message.created_at))}</time></div><p dir="auto">${esc(message.content || message.text || '')}</p></article>`).join(''):empty('پیامی برای نمایش وجود ندارد.','پس از ارسال پیام در سایت یا تلگرام، این بخش تازه می‌شود.');
    const changed=demo.signatures.conversationMessages!==html;
    renderStable('conversationMessages',html);
    if(changed&&atBottom) container.scrollTop=container.scrollHeight;
    if(changed) $('demoMessageAnnouncement').textContent=fa(messages.length)+' پیام در گفت‌وگوی انتخاب‌شده.';
  }

  async function loadLeads(options={}) {
    const data=await api('/api/leads',options);
    if(options.signal?.aborted) return;
    demo.leads=list(data,'leads'); renderLeads();
  }

  function renderLeads() {
    const q=normalize($('leadSearch').value);
    const found=demo.leads.filter(item=>normalize([item.name,item.phone,item.interested_service].join(' ')).includes(q));
    $('leadCount').textContent=fa(found.length)+' سرنخ ثبت‌شده';
    demo.leadPage=Math.max(1,Math.min(demo.leadPage,Math.ceil(found.length/25)||1));
    const rows=found.slice((demo.leadPage-1)*25,demo.leadPage*25);
    renderStable('leadList',!rows.length?empty(q?'نتیجه‌ای پیدا نشد.':'هنوز سرنخی ثبت نشده است.',q?'عبارت دیگری جست‌وجو کنید.':'در گفت‌وگو، نام و شمارهٔ آزمایشی بدهید تا اطلاعات ثبت‌شده در این بخش دیده شوند.'):`<div class="table-wrap"><table class="data-table mobile-cards"><thead><tr><th scope="col">نام ثبت‌شده</th><th scope="col">شمارهٔ آزمایشی</th><th scope="col">خدمت موردعلاقه</th><th scope="col">منبع</th><th scope="col">زمان ثبت</th></tr></thead><tbody>${rows.map(item=>`<tr><td data-label="نام ثبت‌شده"><span class="cell-primary">${esc(item.name || 'ثبت نشده')}</span></td><td data-label="شمارهٔ آزمایشی"><bdi>${esc(item.phone || 'ثبت نشده')}</bdi></td><td data-label="خدمت موردعلاقه">${esc(item.interested_service || item.service_name || 'ثبت نشده')}</td><td data-label="منبع">${esc(/telegram/i.test(item.source || '')?'تلگرام':item.source==='manual'||item.source==='dashboard'?'ثبت دستی':'اطلاعات این دمو')}</td><td data-label="زمان ثبت">${esc(stamp(item.created_at))}</td></tr>`).join('')}</tbody></table></div>${pagination('leads',demo.leadPage,found.length)}`);
  }

  async function loadSales(options={}) {
    const data=await api('/api/sales',options);
    if(options.signal?.aborted) return;
    demo.sales=list(data,'sales'); renderSales();
  }

  function renderSales() {
    const sum=demo.sales.reduce((total,item)=>total+(Number(item.amount_toman)||0),0);
    $('salesTotal').textContent=fa(demo.sales.length)+' فروش آزمایشی ثبت‌شده · مجموع '+fa(sum)+' تومان · بدون پرداخت واقعی';
    demo.salePage=Math.max(1,Math.min(demo.salePage,Math.ceil(demo.sales.length/25)||1));
    const rows=demo.sales.slice((demo.salePage-1)*25,demo.salePage*25);
    renderStable('saleList',!rows.length?empty('هیچ فروشی از قبل ثبت نشده است.','با «ثبت فروش آزمایشی» یک رکورد بسازید، ویرایش کنید یا آن را حذف کنید.'):`<div class="table-wrap"><table class="data-table mobile-cards"><thead><tr><th scope="col">عنوان</th><th scope="col">مشتری</th><th scope="col">مبلغ آزمایشی، تومان</th><th scope="col">زمان ثبت</th><th scope="col">مدیریت</th></tr></thead><tbody>${rows.map(item=>`<tr><td data-label="عنوان"><span class="cell-primary">${esc(item.title)}</span><span class="cell-secondary">رکورد دمو؛ پرداخت نیست</span></td><td data-label="مشتری">${esc(item.customer_name || 'ثبت نشده')}</td><td data-label="مبلغ آزمایشی، تومان">${fa(item.amount_toman)}</td><td data-label="زمان ثبت">${esc(stamp(item.created_at))}</td><td data-label="مدیریت"><div class="demo-row-actions"><button class="button button-small" data-edit-sale="${esc(item.id)}" aria-label="ویرایش ${esc(item.title)}">ویرایش</button><button class="button button-small" data-delete-sale="${esc(item.id)}" aria-label="حذف ${esc(item.title)}">حذف</button></div></td></tr>`).join('')}</tbody></table></div>${pagination('sales',demo.salePage,demo.sales.length)}`);
  }

  function actions(label) {return `<p class="form-error" role="alert" hidden></p><div class="dialog-actions"><button class="button button-primary" type="submit">${label}</button><button class="button button-subtle" type="button" data-close-dialog>انصراف</button></div>`;}

  function saleForm(id) {
    if(!salon.state.ready||demo.expired) {toast('ابتدا اتصال یا اعتبار دمو را بررسی کنید.','error');return;}
    const existing=demo.sales.find(item=>String(item.id)===String(id));
    openDialog(existing?'ویرایش فروش آزمایشی':'ثبت فروش آزمایشی',`<p class="dialog-description">این فقط یک رکورد برای آزمایش است؛ هیچ پولی دریافت یا جابه‌جا نمی‌شود.</p><form id="demoSaleForm" class="dialog-form"><label class="field">عنوان خدمت یا فروش<input name="title" required maxlength="160" placeholder="مثلاً خدمت آزمایشی"></label><label class="field">نام آزمایشی مشتری <span class="optional">اختیاری</span><input name="customer_name" maxlength="100" autocomplete="off" placeholder="اطلاعات واقعی وارد نکنید"></label><label class="field">مبلغ آزمایشی، به تومان<input name="amount_toman" type="number" min="0" max="1000000000" step="1" inputmode="numeric" required></label>${actions(existing?'ذخیرهٔ تغییرات':'ثبت رکورد آزمایشی')}</form>`);
    const form=$('demoSaleForm'), key=crypto.randomUUID();
    if(existing) ['title','customer_name','amount_toman'].forEach(field=>form.elements[field].value=existing[field] ?? '');
    form.onsubmit=async event=>{
      event.preventDefault();
      const body=Object.fromEntries(new FormData(form));body.amount_toman=Number(body.amount_toman);
      if(!existing) body.idempotency_key=key;
      try {await submitForm(form,existing?'/api/sales/'+encodeURIComponent(existing.id):'/api/sales',body,existing?'PATCH':'POST','فروش آزمایشی ذخیره شد؛ پرداختی انجام نشد.');$('actionDialog').close();await loadSales();} catch { /* submitForm keeps the fields and inline error. */ }
    };
  }

  function deleteSale(id) {
    const sale=demo.sales.find(item=>String(item.id)===String(id));if(!sale)return;
    openDialog('حذف فروش آزمایشی',`<p class="dialog-description">رکورد «${esc(sale.title)}» با مبلغ ${fa(sale.amount_toman)} تومان از همین دمو حذف می‌شود. این کار قابل بازگشت نیست.</p><form id="demoDeleteSale">${actions('حذف رکورد')}</form>`);
    const form=$('demoDeleteSale');form.querySelector('[type=submit]').className='button button-danger';
    form.onsubmit=async event=>{event.preventDefault();try{await submitForm(form,'/api/sales/'+encodeURIComponent(id),undefined,'DELETE','رکورد آزمایشی حذف شد.');$('actionDialog').close();await loadSales();}catch{}};
  }

  function telegramLink() {
    if(!salon.state.ready||demo.expired) {toast('اتصال یا اعتبار دمو را بررسی کنید.','error');return;}
    openDialog('شروع چت در تلگرام',`<p class="dialog-description">یک لینک یک‌بارمصرف، تلگرام شما را به همین فضای خصوصی متصل می‌کند. لینک را برای دیگران نفرستید.</p><p class="demo-privacy">${privacy}</p><form id="demoTelegramForm">${consent()}${actions('ساخت لینک خصوصی')}</form><div id="demoTelegramReady" hidden></div>`);
    const form=$('demoTelegramForm');
    form.onsubmit=async event=>{
      event.preventDefault();
      try {
        const result=await submitForm(form,'/api/demo/telegram-link',{},'POST','لینک خصوصی آماده است. در تلگرام Start را انتخاب کنید.');
        const url=new URL(result.url);
        const bot=demo.status?.telegram;
        if(!bot?.verified||!bot.running||!/^[a-z][a-z0-9_]{1,28}bot$/i.test(bot.username)
           ||url.origin!=='https://t.me'||url.username||url.password||url.hash
           ||url.pathname.toLowerCase()!=='/'+bot.username.toLowerCase()||!/^\?start=[A-Za-z0-9_-]{43}$/.test(url.search))
          throw new Error('نشانی تلگرام معتبر نیست. دوباره تلاش کنید.');
        form.hidden=true;
        $('demoTelegramReady').hidden=false;
        $('demoTelegramReady').innerHTML=`<p>تلگرام را باز کنید و <bdi>Start</bdi> را بزنید. سپس به این صفحه برگردید.</p><a class="button button-primary full-width" id="demoOpenTelegram" href="${esc(url.href)}" target="_blank" rel="noopener noreferrer">باز کردن تلگرام و شروع چت</a><button class="button button-subtle full-width" id="demoSeeConversation" type="button">دیدن گفت‌وگو در داشبورد</button><p class="field-hint">${result.expires_at?'اعتبار لینک تا '+esc(stamp(result.expires_at)):'لینک یک‌بارمصرف است؛ اگر منقضی شد یک لینک تازه بسازید.'}</p>`;
        $('demoOpenTelegram').addEventListener('click',event=>{if(result.expires_at&&Date.parse(result.expires_at)<=Date.now()){event.preventDefault();toast('لینک منقضی شده است؛ پنجره را ببندید و لینک تازه بسازید.','error');}});
        $('demoSeeConversation').onclick=()=>{$('actionDialog').close();location.hash='conversations';};
        $('demoOpenTelegram').focus();
      } catch(error) {const errorBox=form.querySelector('.form-error');errorBox.textContent=error.message;errorBox.hidden=false;}
    };
  }

  function resetDemo() {
    const expired=demo.expired||salon.state.sessionExpired;
    openDialog('شروع دوباره با دموی خالی',`<p class="dialog-description">${expired?'نشست قبلی در دسترس نیست. یک فضای آزمایشی تازه ساخته می‌شود؛ اطلاعات نشست قبلی به این فضا منتقل نمی‌شود.':'همهٔ گفت‌وگوها، مشتری‌ها، نوبت‌ها، فروش‌ها و فایل‌های همین دمو حذف می‌شوند و اتصال تلگرام آن قطع می‌شود. این کار قابل بازگشت نیست. اطلاعات دموی دیگران تغییر نمی‌کند.'}</p><form id="demoResetForm">${actions(expired?'ساخت دموی تازه':'حذف اطلاعات و شروع دوباره')}</form>`);
    const form=$('demoResetForm');form.querySelector('[type=submit]').className='button button-danger';
    form.onsubmit=async event=>{
      event.preventDefault();
      try {
        stopPolling();
        if(!salon.state.sessionExpired){try{await submitForm(form,'/api/demo/reset',{},'POST','دموی تازه آماده شد.');}catch(error){if(error.status!==401)throw error;}}
        salon.clearSession();clearDemoState();
        try{sessionStorage.setItem('aionex-demo-manager-session',salon.state.session);}catch{}
        $('actionDialog').close();location.hash='overview';await salon.bootstrap();if(salon.state.ready){await loadStatus();schedulePoll();}
      } catch {schedulePoll();}
    };
  }

  function clearDemoState(){demo.selected=null;demo.conversations=[];demo.leads=[];demo.sales=[];demo.signatures={};demo.expired=false;demo.status=null;demo.lastStatus=0;demo.leadPage=1;demo.salePage=1;demo.failures=0;consentRequest=null;$('demoChatConsent').checked=false;for(const id of ['conversationList','conversationMessages','leadList','saleList','customerList','allAppointments','knowledgeList','serviceList','demoStaffList'])$(id)?.replaceChildren();try{sessionStorage.setItem('aionex-demo-manager-session',salon.state.session);}catch{}}

  function lockOperatorControls() {
    for(const id of ['telegramStart','telegramStop','telegramSource','voiceStart','voiceMute','voiceEnd']) $(id).disabled=true;
    $('telegramUnifiedField').hidden=true;$('telegramSourceField').hidden=true;
    $('telegramSourceHint').textContent='توکن بات، کلید OpenAI، مدل و روشن/خاموش کردن سرویس فقط در اختیار اپراتور سرور است؛ بازدیدکنندگان به آن‌ها دسترسی ندارند.';
    $('trainingStatus').textContent='آموزش مدل و تماس صوتی پرهزینه در دموی عمومی فعال نیست. می‌توانید دانش متنی و PDF را برای پاسخ‌گویی همین دمو تغییر دهید.';
    $('trainingBadge').textContent='خارج از دموی عمومی';$('trainingBadge').className='status-tag neutral';
    $('integrationHint').textContent='تنظیمات سالن و منابعی که تغییر می‌دهید فقط برای همین فضای آزمایشی اعمال می‌شوند.';
    document.querySelectorAll('#integrationList .integration-row').forEach(row=>{if(row.querySelector('strong')?.textContent==='دستیار صوتی'){row.querySelector('p').textContent='برای کنترل هزینه، تماس صوتی در دموی عمومی فعال نیست.';row.querySelector('.status-tag').textContent='غیرفعال در دمو';}});
  }

  function stopPolling() {clearTimeout(demo.timer);demo.timer=null;demo.controller?.abort();demo.controller=null;}
  function schedulePoll(delay=5000) {clearTimeout(demo.timer);if(!document.hidden&&!demo.expired) demo.timer=setTimeout(poll,delay);}
  async function poll() {
    if(document.hidden||!navigator.onLine||demo.expired)return;
    if(demo.busy||!salon.state.ready||$('actionDialog').open||$('browserChatForm')?.getAttribute('aria-busy')==='true'){schedulePoll();return;}
    const active=salon.state.view;
    if(!['overview','appointments','conversations','leads','sales'].includes(active)){schedulePoll();return;}
    demo.busy=true;const controller=new AbortController();demo.controller=controller;
    let timedOut=false;
    const timeout=setTimeout(()=>{timedOut=true;controller.abort();},15000);
    try {
      await salon.loadView({signal:controller.signal});
      if(controller.signal.aborted||active!==salon.state.view)return;
      if(!demo.lastStatus||Date.now()-demo.lastStatus>15000) await loadStatus({signal:controller.signal});
      if(demo.expired)return;
      demo.failures=0;connection('متصل · آخرین بررسی '+stamp(new Date().toISOString()));
    } catch(error) {
      if(!demo.expired&&(error.name!=='AbortError'||timedOut)) {demo.failures++;connection('تازه‌سازی انجام نشد. اطلاعات قبلی حفظ شده؛ تلاش دوباره به‌صورت خودکار انجام می‌شود.',true);}
    } finally {
      clearTimeout(timeout);if(demo.controller===controller)demo.controller=null;demo.busy=false;
      schedulePoll(Math.min(60000,5000*2**demo.failures));
    }
  }

  function initializePublicUI() {
    const status=document.createElement('p');status.id='demoTelegramStatus';status.className='demo-telegram-status';$('demoStartTitle').parentNode.append(status);
    const seed=document.createElement('p');seed.id='demoSeedNotice';seed.className='demo-seed-notice';$('view-services').insertBefore(seed,$('view-services').querySelector('.panel'));
    $('view-settings').querySelector('.settings-layout').insertAdjacentHTML('afterend','<section class="panel demo-staff-panel" aria-labelledby="demoStaffTitle"><div class="page-heading"><div><h2 id="demoStaffTitle">همکاران سالن آزمایشی</h2><p>نام، نقش و وضعیت همکار را فقط در همین دمو تغییر دهید.</p></div><button class="button button-subtle" type="button" id="demoAddStaff">افزودن همکار</button></div><div id="demoStaffList"><p class="demo-loading">برای دریافت همکاران، این بخش را باز کنید.</p></div></section>');
    $('demoAddStaff').addEventListener('click',()=>staffForm());
    $('view-knowledge').querySelector('.training-note p').textContent='برای جایگزینی فایل، ابتدا نسخهٔ تازه را بارگذاری کنید و پس از موفقیت، منبع قبلی را حذف کنید. اگر سقف تعداد منابع پر است، نسخهٔ قبلی را نگه دارید و فقط پس از اطمینان از فایل جدید حذف کنید. این کار آموزش وزن‌های مدل نیست.';
    const announced=document.createElement('div');announced.id='demoMessageAnnouncement';announced.className='sr-only';announced.setAttribute('role','status');announced.setAttribute('aria-live','polite');$('view-conversations').append(announced);
    for(const id of ['knowledgeForm','uploadForm']) {
      const form=$(id), note=document.createElement('div');note.className='demo-form-privacy';note.innerHTML=`<p class="demo-privacy">${privacy}</p>${consent()}`;form.insertBefore(note,form.querySelector('.form-error'));
    }
    const chatConsent=document.createElement('div');chatConsent.className='demo-chat-consent';chatConsent.innerHTML=`<p class="demo-privacy">متن آزمایشی شما برای پاسخ‌گویی به سرور و OpenAI ارسال می‌شود. اطلاعات شخصی یا محرمانه وارد نکنید.</p><label class="demo-consent"><input type="checkbox" id="demoChatConsent"><span>با پردازش پیام آزمایشی موافقم.</span></label>`;$('chatForm').before(chatConsent);
    // Capture before the incumbent submit/click handlers to require consent before any AI call.
    $('chatForm').addEventListener('submit',event=>{if(!$('demoChatConsent').checked){event.preventDefault();event.stopImmediatePropagation();toast('ابتدا موافقت با پردازش پیام آزمایشی را انتخاب کنید.','error');$('demoChatConsent').focus();}},true);
    $('suggestedQuestions').addEventListener('click',event=>{if(event.target.closest('[data-question]')&&!$('demoChatConsent').checked){event.preventDefault();event.stopPropagation();toast('ابتدا موافقت با پردازش پیام آزمایشی را انتخاب کنید.','error');$('demoChatConsent').focus();}},true);
    $('chatInput').placeholder='پرسش آزمایشی از دستیار مدیر…';
    document.querySelector('.chat-heading h3').textContent='دستیار متنی مدیر';
    document.querySelector('.assistant-column').insertAdjacentHTML('afterbegin','<section class="demo-assistant-note"><h2>دو نقش، یک دفتر</h2><p>چت داخل سایت و تلگرام نقش مشتری را دارند. این دستیار متنی برای پرسش مدیر از اطلاعات همین دمو است.</p><p>گفت‌وگوی صوتی در دموی عمومی غیرفعال است.</p></section>');
    document.querySelector('.brand small').textContent='دموی خصوصی AIONEX';
    document.querySelector('.manager-profile small').textContent='فضای آزمایشی ۲۴ ساعته';
    $('knowledgeFile').addEventListener('change',()=>{const file=$('knowledgeFile').files[0],limit=demo.status?.limits?.upload_bytes || 2*1024*1024;if(file&&file.size>limit){$('knowledgeFile').setCustomValidity('فایل باید حداکثر '+fa(limit/1024/1024)+' مگابایت باشد.');$('uploadButton').disabled=true;$('knowledgeFile').reportValidity();}else $('knowledgeFile').setCustomValidity('');});
    try{salon.state.session=sessionStorage.getItem('aionex-demo-manager-session')||salon.state.session;sessionStorage.setItem('aionex-demo-manager-session',salon.state.session);}catch{}
    lockOperatorControls();salon.paintIcons();
  }

  salon.demoLoaders={conversations:loadConversations,leads:loadLeads,sales:loadSales};
  initializePublicUI();
  $('newSale').addEventListener('click',()=>saleForm());
  $('demoReset').addEventListener('click',resetDemo);
  $('demoRetry').addEventListener('click',async()=>{try{if(!salon.state.ready)await salon.bootstrap();if(!salon.state.ready)return;await loadStatus();await salon.loadView();demo.failures=0;connection('اطلاعات دمو تازه شد.');schedulePoll();}catch(error){if(error.name!=='AbortError')connection(error.message,true);}});
  $('leadSearch').addEventListener('input',()=>{demo.leadPage=1;renderLeads();});
  document.addEventListener('click',event=>{
    const button=event.target.closest('button');if(!button)return;
    if(button.hasAttribute('data-telegram-link')) telegramLink();
    if(button.hasAttribute('data-edit-sale')) saleForm(button.dataset.editSale);
    if(button.hasAttribute('data-delete-sale')) deleteSale(button.dataset.deleteSale);
    if(button.hasAttribute('data-edit-staff')) staffForm(button.dataset.editStaff);
    if(button.hasAttribute('data-conversation')){demo.selected=button.dataset.conversation;loadConversations().catch(error=>connection(error.message,true));}
    if(button.dataset.demoPage==='leads'){demo.leadPage=Number(button.dataset.page);renderLeads();}
    if(button.dataset.demoPage==='sales'){demo.salePage=Number(button.dataset.page);renderSales();}
  });
  window.addEventListener('salon-ready',()=>{loadStatus().then(()=>{if(!demo.expired)connection('دموی شما آماده است.');}).catch(error=>connection(error.message,true));if(salon.state.view==='settings')loadStaff().catch(error=>{$('demoStaffList').textContent=error.message;});lockOperatorControls();schedulePoll();});
  window.addEventListener('salon-integrations',lockOperatorControls);
  window.addEventListener('salon-view',()=>{stopPolling();schedulePoll();if(salon.state.view==='settings'){loadStaff().catch(error=>{$('demoStaffList').textContent=error.message;});setTimeout(lockOperatorControls,0);}});
  window.addEventListener('salon-settings',lockOperatorControls);
  window.addEventListener('salon-session-expired',()=>{stopPolling();demo.expired=true;$('demoExpiry').textContent='اعتبار نشست تمام شده است. با شروع دوباره، یک فضای خالی بسازید.';document.querySelectorAll('[data-telegram-link]').forEach(button=>button.disabled=true);connection('نشست آزمایش پایان یافته است. «شروع دوباره» یا «تلاش دوباره» یک دموی تازه می‌سازد.',true);});
  window.addEventListener('salon-session-cleared',clearDemoState);
  document.addEventListener('visibilitychange',()=>{stopPolling();if(!document.hidden){connection('در حال تازه‌سازی اطلاعات…');schedulePoll(100);}});
  window.addEventListener('offline',()=>{stopPolling();connection('اینترنت قطع است. اطلاعات قبلی حفظ شده؛ پس از اتصال دوباره تازه می‌شود.',true);});
  window.addEventListener('online',()=>schedulePoll(100));
  window.addEventListener('pagehide',stopPolling);
  if(salon.state.ready){loadStatus().catch(error=>connection(error.message,true));if(salon.state.view==='settings')loadStaff().catch(error=>{$('demoStaffList').textContent=error.message;});schedulePoll();}
})();
