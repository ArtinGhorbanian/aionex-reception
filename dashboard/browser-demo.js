"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const salon = window.Salon;
  const {api, esc, toast, dateLabel} = salon;
  let busy = false, turn = 0;
  const section = document.createElement('section');
  section.id = 'browserChatSection';
  section.className = 'panel browser-demo-chat';
  section.setAttribute('aria-labelledby', 'browserChatTitle');
  section.innerHTML = `<div class="browser-chat-heading"><span class="reception-avatar" data-icon="flower" aria-hidden="true"></span>
    <div><h2 id="browserChatTitle">گفت‌وگو با منشی</h2><p>مثل یک مشتری پیام بدهید. اینجا همهٔ نوبت‌ها آزمایشی‌اند.</p></div></div>
    <div id="browserChatMessages" class="browser-chat-messages" role="log" tabindex="0" aria-label="پیام‌های شما و منشی" aria-live="polite"></div>
    <div class="browser-chat-prompts" id="suggestions" role="group" aria-label="پیشنهاد برای پیام بعدی"></div>
    <div id="watchStatus" class="browser-chat-prompts" role="group" aria-label="مدیریت اعلان‌های انتظار" hidden><button type="button" class="button button-small" data-browser-prompt="اعلان‌های من">اعلان‌های فعال</button><button type="button" class="button button-small" data-browser-prompt="لغو اعلان">لغو همهٔ اعلان‌ها</button></div>
    <form id="browserChatForm"><div class="chat-composer"><label class="sr-only" for="browserChatInput">پیام به منشی</label><textarea id="browserChatInput" rows="1" maxlength="2000" required placeholder="پیام خود را بنویسید…" dir="auto"></textarea><button type="submit" class="button button-primary" id="browserChatSend">ارسال</button></div>
    <label class="demo-consent"><input id="browserChatConsent" type="checkbox" required><span>با ذخیرهٔ پیام‌های آزمایشی تا ۲۴ ساعت موافقم. پیام این چت به مدل بیرونی ارسال نمی‌شود.</span></label>
    <p id="browserChatError" class="form-error" role="alert" hidden></p><p id="browserChatStatus" class="field-hint" role="status"></p></form>`;
  $('receptionDesk').prepend(section);
  salon.paintIcons(section);
  const input = $('browserChatInput'), log = $('browserChatMessages');
  const starters = [['قیمت و زمان کوتاهی','کوتاهی مو چقدر درمیاد و چقدر طول می‌کشه؟'],
                    ['رزرو برای فردا','رزرو کوتاهی برای فردا'],['خدمات سالن','خدمات']];
  function suggestions(options) {
    $('suggestions').replaceChildren(...options.map(([label,value]) => {
      const b = document.createElement('button');
      b.type='button'; b.className='button button-small'; b.textContent=label;
      b.dataset.browserPrompt=value; b.disabled=busy||!salon.state.ready;
      return b;
    }));
  }
  function welcome(){
    log.innerHTML='<article class="demo-message assistant"><strong>منشی</strong><p>سلام! برای چه خدمتی وقت می‌خواهید؟ اگر هنوز تصمیم نگرفتید، می‌توانم قیمت و مدت خدمات را هم بگویم.</p></article>';
    suggestions(starters);
  }
  welcome();
  function openChat() {
    if (salon.state.view !== 'overview') location.hash = 'overview';
    requestAnimationFrame(() => {section.scrollIntoView({block:'start'});input.focus({preventScroll:true});});
  }
  function nextSteps(answer, availableTimes){
    if(/^(اعلان فعال است|اعلان‌های فعال شما)/.test(answer))return [['نوبت‌های من','نوبت‌های من']];
    const code=answer.match(/«تایید اعلان [۰-۹0-9]{5}»/u);
    if(code)return [['تأیید اعلان',code[0].slice(1,-1)],['انصراف','انصراف']];
    const wait=answer.includes('«خبرم کن»');
    if(wait && !availableTimes?.length)return [['خبرم کن','خبرم کن'],['انصراف','انصراف']];
    if(availableTimes?.length){
      const picks=availableTimes.slice(0,6).map(t=>[t.replace(/\d/g,n=>'۰۱۲۳۴۵۶۷۸۹'[n]),t]);
      return [...(wait?[['خبرم کن','خبرم کن']]:[]),...picks,['انصراف','انصراف']];
    }
    const confirm=answer.match(/«(تایید (?:نهایی|لغو)(?: [۰-۹0-9]+)?)»/u);
    if(confirm) return [[confirm[1],confirm[1]],['انصراف','انصراف']];
    if(/نام و نام خانوادگی|نام و نام‌خانوادگی/.test(answer))return [['نام ساختگی','مشتری آزمایشی'],['انصراف','انصراف']];
    if(/شماره (?:موبایل|تلفن).*بفرستید|شماره موبایل معتبر/.test(answer))return [['شمارهٔ آزمایشی','۰۹۰۰۰۰۰۰۰۰۲'],['انصراف','انصراف']];
    if(/زمان‌های آزاد|زمان‌های خالی|ساعت‌های آزاد|نزدیک‌ترین|ساعت‌های پیشنهادی|زمان‌های پیشنهادی/.test(answer)){
      const times=[...new Set((answer.split('زمان‌های آزاد برای').at(-1).split('\n')[1]||'').match(/[۰-۹0-9]{1,2}:[۰-۹0-9]{2}/g)||[])];
      if(times.length)return [...times.slice(0,4).map(t=>[t,t]),['انصراف','انصراف']];
    }
    const id=answer.match(/با کد ([۰-۹0-9]+) ثبت/);
    if(id)return [['نوبت‌های من','نوبت‌های من'],['درخواست لغو','لغو نوبت کد '+id[1]]];
    if(/مثلاً «فردا عصر»/.test(answer))return [['فردا عصر چی؟','فردا عصر چی؟'],starters[1],starters[2]];
    return starters;
  }
  function render(rows,availableTimes){
    const messages = rows.filter(m=>m.role==='user'||m.role==='assistant');
    if(!messages.length)return welcome();
    log.innerHTML=messages.map(m=>`<article class="demo-message ${m.role}"><strong>${m.role==='user'?'شما':'منشی'}</strong><p dir="auto">${esc(m.content)}</p></article>`).join('');
    const last=messages.at(-1);
    suggestions(last.role==='assistant'?nextSteps(last.content,availableTimes):starters);
    log.scrollTop=log.scrollHeight;
  }
  async function history() {
    const saved=turn;
    const rows = await api('/api/conversations');
    if(saved!==turn || busy || !rows.some(row => row.id === 'customer:demo-customer')) return;
    const data = await api('/api/conversations/customer%3Ademo-customer');
    if(saved===turn&&!busy)render(data.messages);
  }
  function controls() {
    if ($('demoSampleData').textContent === 'افزودن اطلاعات نمونه') $('demoSampleData').disabled = !salon.state.ready;
    $('browserChatSend').disabled = busy || !salon.state.ready || !navigator.onLine;
    $('browserChatSend').textContent = busy ? 'صبر کنید' : 'ارسال';
    $('browserChatForm').setAttribute('aria-busy', String(busy));
    document.querySelectorAll('[data-browser-prompt]').forEach(b => b.disabled = busy || !salon.state.ready);
  }
  input.addEventListener('input',controls);
  $('browserChatForm').addEventListener('submit',async event=>{
    event.preventDefault();
    if(busy||!salon.state.ready||!event.currentTarget.reportValidity())return;
    const message=input.value.trim();
    if(!message)return;
    const current=++turn;
    const snapshot=input.value;
    busy=true;controls();$('browserChatError').hidden=true;
    $('browserChatStatus').textContent='در حال دریافت پاسخ منشی…';
    try{
      const data=await api('/api/demo/web-chat',{method:'POST',body:{message,consent:true}});
      if(turn!==current)return;
      if(input.value===snapshot)input.value='';
      const old=Array.from(log.querySelectorAll('article')).map(a=>({role:a.classList.contains('user')?'user':'assistant',content:a.querySelector('p').textContent}));
      if(typeof data.watch_active==='boolean'){
        watchGeneration++;
        showWatch(data.watch_active);
      }
      render([...old.slice(-48),{role:'user',content:message},{role:'assistant',content:data.answer}],data.available_times);
      $('browserChatStatus').textContent='پاسخ آماده است.';
      if(data.actions?.length)salon.loadView().catch(()=>{
        if(current===turn)$('browserChatStatus').textContent='پیام ثبت شد. برای دیدن آخرین گزارش، صفحه را تازه کنید.';
      });
    }catch(error){
      if(current===turn){
        $('browserChatError').textContent=error.message;
        $('browserChatError').hidden=false;
        $('browserChatStatus').textContent='';
      }
    }finally{if(current===turn){busy=false;controls();}}
  });
  input.addEventListener('keydown', event => {
    if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){event.preventDefault();$('browserChatForm').requestSubmit();}
  });
  document.addEventListener('click',event=>{
    const target=event.target.closest('button');
    if(target?.hasAttribute('data-browser-chat'))openChat();
    if(target?.hasAttribute('data-browser-prompt')){
      input.value=target.dataset.browserPrompt;controls();
      if(!$('browserChatConsent').checked)$('browserChatConsent').focus();
      else input.focus();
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
  let watchTimer, watchGeneration=0, watching=false, lastAlert=0;
  function showWatch(enabled){
    watching=enabled;
    $('watchStatus').hidden=!enabled;
    clearTimeout(watchTimer);
    if(watching && !document.hidden) watchTimer=setTimeout(checkWatch,7000);
  }
  async function checkWatch(){
    if(!watching || document.hidden)return;
    const generation=watchGeneration;
    try{
      if(!busy && navigator.onLine && salon.state.ready){
        const info=await api('/api/demo/alerts');
        if(generation!==watchGeneration || busy)return;
        if(info.last_alert>lastAlert){
          const saved=turn;
          const data=await api('/api/conversations/customer%3Ademo-customer');
          if(generation!==watchGeneration||busy||saved!==turn)return;
          render(data.messages);
          lastAlert=info.last_alert;
          $('browserChatStatus').textContent='پیام تازه دربارهٔ وقت آزاد را ببینید.';
          if(salon.state.view!=='overview')toast('وقت آزاد پیدا شد. پیام منشی را در نمای کلی ببینید.');
        }
        showWatch(info.watch_active);
      }
    }catch{
      if(generation===watchGeneration&&!busy)$('browserChatStatus').textContent='بررسی اعلان‌ها دوباره انجام می‌شود.';
    }finally{
      if(generation===watchGeneration)showWatch(watching);
    }
  }
  function bootChat(){
    watchGeneration++;
    lastAlert=salon.state.demo?.last_alert || 0;
    showWatch(Boolean(salon.state.demo?.watch_active));
    controls();syncDates();history().catch(()=>{});
  }
  document.addEventListener('visibilitychange',()=>{
    clearTimeout(watchTimer);
    if(!document.hidden && watching)checkWatch();
  });
  window.addEventListener('salon-ready',bootChat);
  window.addEventListener('salon-view',()=>requestAnimationFrame(syncDates));
  window.addEventListener('salon-session-expired',()=>{turn++;watchGeneration++;showWatch(false);busy=false;welcome();controls();});
  window.addEventListener('salon-session-cleared',()=>{
    turn++;watchGeneration++;showWatch(false);busy=false;welcome();controls();
    $('browserChatConsent').checked=false; $('browserChatInput').value='';
    $('browserChatError').hidden=true; $('browserChatStatus').textContent='';
    sample.disabled=false; sample.textContent='افزودن اطلاعات نمونه'; $('demoSampleStatus').textContent='';
  });
  window.addEventListener('online',controls);window.addEventListener('offline',controls);
  controls();syncDates();if(salon.state.ready)bootChat();
})();
