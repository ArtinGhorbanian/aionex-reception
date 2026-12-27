"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const salon = window.Salon;
  const {api, esc, toast, dateLabel} = salon;
  let busy = false;
  const section = document.createElement('section');
  section.id = 'browserChatSection';
  section.className = 'panel browser-demo-chat';
  section.setAttribute('aria-labelledby', 'browserChatTitle');
  section.innerHTML = `<div class="browser-chat-heading"><div><h2 id="browserChatTitle">گفت‌وگو با منشی، همین‌جا</h2><p>نقش مشتری را امتحان کنید: خدمات، قیمت‌ها و رزرو آزمایشی، بدون نیاز به تلگرام.</p></div><span class="status-tag neutral">حالت محلی دمو</span></div>
    <div id="browserChatMessages" class="browser-chat-messages" role="log" aria-live="polite" aria-label="پیام‌های شما و منشی"><p class="muted">برای شروع «خدمات» یا «رزرو» را بفرستید. رزرو فقط پس از تأیید نهایی ثبت می‌شود.</p></div>
    <div class="browser-chat-prompts"><button type="button" class="button button-small" data-browser-prompt="خدمات">دیدن خدمات</button><button type="button" class="button button-small" data-browser-prompt="رزرو">رزرو آزمایشی</button></div>
    <form id="browserChatForm"><label class="demo-consent"><input id="browserChatConsent" type="checkbox" required><span>فقط پیام آزمایشی می‌فرستم و با نگهداری آن تا ۲۴ ساعت در همین فضای خصوصی موافقم. این چت به سرویس هوش مصنوعی بیرونی ارسال نمی‌شود.</span></label><div class="chat-composer"><label class="sr-only" for="browserChatInput">پیام به منشی</label><textarea id="browserChatInput" rows="2" maxlength="2000" required placeholder="مثلاً: برای فردا نوبت کوتاهی می‌خواهم"></textarea><button type="submit" class="button button-primary" id="browserChatSend">ارسال</button></div><p id="browserChatError" class="form-error" role="alert" hidden></p><p id="browserChatStatus" class="field-hint" role="status"></p></form>`;
  document.querySelector('.demo-start').after(section);

  function openChat() {
    if (salon.state.view !== 'overview') location.hash = 'overview';
    requestAnimationFrame(() => {
      section.scrollIntoView({behavior: 'instant', block: 'start'});
      $('browserChatInput').focus({preventScroll: true});
    });
  }
  async function history() {
    const rows = await api('/api/conversations');
    if (!rows.some(row => row.id === 'customer:demo-customer')) return;
    const data = await api('/api/conversations/customer%3Ademo-customer');
    $('browserChatMessages').innerHTML = data.messages.filter(m => ['user', 'assistant'].includes(m.role)).map(m =>
      `<article class="demo-message ${m.role === 'user' ? 'user' : 'assistant'}"><strong>${m.role === 'user' ? 'شما' : 'منشی'}</strong><p dir="auto">${esc(m.content)}</p></article>`).join('');
    $('browserChatMessages').scrollTop = $('browserChatMessages').scrollHeight;
  }
  function controls() {
    if ($('demoSampleData').textContent === 'افزودن اطلاعات نمونه') $('demoSampleData').disabled = !salon.state.ready;
    $('browserChatSend').disabled = busy || !salon.state.ready || !navigator.onLine;
    $('browserChatSend').textContent = busy ? 'در حال پاسخ…' : 'ارسال';
    $('browserChatForm').setAttribute('aria-busy', String(busy));
    document.querySelectorAll('[data-browser-prompt]').forEach(b => b.disabled = busy || !salon.state.ready);
  }
  $('browserChatForm').addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !salon.state.ready || !event.currentTarget.reportValidity()) return;
    const message = $('browserChatInput').value.trim();
    if (!message) return;
    busy = true; controls(); $('browserChatError').hidden = true;
    $('browserChatStatus').textContent = 'در حال دریافت پاسخ منشی…';
    try {
      await api('/api/demo/web-chat', {method: 'POST', body: {message, consent: true}});
      $('browserChatInput').value = '';
      await history();
      await salon.loadView();
      $('browserChatStatus').textContent = 'پاسخ آماده است. نتیجهٔ رزرو و اطلاعات ثبت‌شده را در همین داشبورد می‌بینید.';
    } catch (error) {
      $('browserChatError').textContent = error.message;
      $('browserChatError').hidden = false;
      $('browserChatStatus').textContent = '';
    } finally {busy = false; controls();}
  });
  $('browserChatInput').addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {event.preventDefault(); $('browserChatForm').requestSubmit();}
  });
  document.addEventListener('click', event => {
    const target = event.target.closest('button');
    if (target?.hasAttribute('data-browser-chat')) openChat();
    if (target?.hasAttribute('data-browser-prompt')) {
      $('browserChatInput').value = target.dataset.browserPrompt;
      $('browserChatInput').focus();
    }
  });
  const sample = $('demoSampleData');
  sample.addEventListener('click', async () => {
    sample.disabled = true; sample.textContent = 'در حال افزودن نمونه…';
    try {
      const result = await api('/api/demo/sample-data', {method: 'POST', body: {accepted: true}});
      $('overviewDay').value = result.day; $('appointmentsDay').value = result.day;
      $('overviewDay').dispatchEvent(new Event('change', {bubbles: true}));
      await salon.loadView();
      sample.textContent = 'اطلاعات نمونه اضافه شد';
      $('demoSampleStatus').textContent = 'یک مشتری، نوبت، گفت‌وگو و فروش ساختگی اضافه شد. نوبت نمونه: ' + dateLabel(result.day);
      toast('اطلاعات نمونه فقط به فضای خصوصی شما اضافه شد. هیچ رزرو یا پرداخت واقعی انجام نشده است.');
      syncDates();
    } catch (error) {sample.disabled = false; sample.textContent = 'افزودن اطلاعات نمونه'; toast(error.message, 'error');}
  });

  // Visible dates use the Persian calendar; API/form values retain ISO dates.
  const formatter = new Intl.DateTimeFormat('en-US-u-ca-persian', {year:'numeric', month:'2-digit', day:'2-digit', timeZone:'UTC'});
  const parts = date => Object.fromEntries(formatter.formatToParts(date).map(p => [p.type,p.value]));
  const displayDate = iso => {const p = parts(new Date(iso + 'T12:00:00Z')); return `${p.year}/${p.month}/${p.day}`.replace(/\d/g, d => '۰۱۲۳۴۵۶۷۸۹'[d]);};
  const dateFields = new Map();
  function parseDate(value) {
    const normalized = value.trim().replace(/[۰-۹]/g,d=>'۰۱۲۳۴۵۶۷۸۹'.indexOf(d)).replace(/[٠-٩]/g,d=>'٠١٢٣٤٥٦٧٨٩'.indexOf(d));
    const match = /^(1[34]\d{2})[\/-](\d{1,2})[\/-](\d{1,2})$/.exec(normalized);
    if (!match) return null;
    const [year,month,day] = match.slice(1).map(Number);
    if (month < 1 || month > 12 || day < 1 || day > 31) return null;
    const candidate = new Date(Date.UTC(year + 621, 2, 15, 12));
    for (let i=0;i<375;i++) {
      const p=parts(candidate);
      if (+p.year===year && +p.month===month && +p.day===day) return candidate.toISOString().slice(0,10);
      candidate.setUTCDate(candidate.getUTCDate()+1);
    }
    return null;
  }
  function syncDates() {
    document.querySelectorAll('input[type="date"]').forEach(input => {
      const visible = document.createElement('input');
      visible.type='text'; visible.inputMode='numeric'; visible.className='persian-date-input';
      visible.placeholder='۱۴۰۵/۰۸/۲۴'; visible.autocomplete='off'; visible.maxLength=10;
      visible.setAttribute('aria-label', (input.getAttribute('aria-label') || 'تاریخ') + '، شمسی، سال/ماه/روز');
      visible.required=input.required; input.required=false; input.type='hidden';
      input.after(visible); dateFields.set(input,{visible,last:null});
      const validate=()=>{
        const iso=parseDate(visible.value);
        const invalid=!iso || (input.min && iso<input.min) || (input.max && iso>input.max);
        visible.setCustomValidity(invalid?'تاریخ شمسی معتبر وارد کنید؛ مانند ۱۴۰۵/۰۸/۲۴. تاریخ گذشته برای رزرو مجاز نیست.':'');
        return {iso,invalid};
      };
      visible.addEventListener('input',validate);
      visible.addEventListener('change',()=>{
        const {iso,invalid}=validate();
        if(invalid){visible.reportValidity();return;}
        input.value=iso; input.dispatchEvent(new Event('change',{bubbles:true})); syncDates();
      });
    });
    for(const [input,item] of dateFields) {
      if(!input.isConnected){dateFields.delete(input);continue;}
      if(input.value && item.last!==input.value){item.visible.value=displayDate(input.value);item.last=input.value;item.visible.setCustomValidity('');}
    }
  }
  const observer = new MutationObserver(syncDates);
  observer.observe($('dialogContent'), {childList:true,subtree:true});
  document.addEventListener('click',()=>requestAnimationFrame(syncDates));
  document.addEventListener('change',()=>requestAnimationFrame(syncDates));
  window.addEventListener('salon-ready',()=>{controls();syncDates();history().catch(()=>{});});
  window.addEventListener('salon-view',()=>requestAnimationFrame(syncDates));
  window.addEventListener('salon-session-expired',controls);
  window.addEventListener('salon-session-cleared',()=>{
    $('browserChatMessages').innerHTML='<p class="muted">دموی تازه آماده است. یک پیام آزمایشی بفرستید.</p>';
    $('browserChatConsent').checked=false; $('browserChatInput').value='';
    $('browserChatError').hidden=true; $('browserChatStatus').textContent='';
    sample.disabled=false; sample.textContent='افزودن اطلاعات نمونه'; $('demoSampleStatus').textContent='';
  });
  window.addEventListener('online',controls);window.addEventListener('offline',controls);
  controls();syncDates();if(salon.state.ready)history().catch(()=>{});
})();
