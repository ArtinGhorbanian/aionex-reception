"use strict";
/* Deposit operations extends the existing rose/plum appointment book.
   Claims, manager checks, and accounting disposition have distinct labels.
   A bounded queue leads to a protected detail dialog; no payment is executed.
   Existing tokens, Vazirmatn, 44px controls, semantic states and native focus
   behavior are reused on desktop and in the stacked mobile presentation. */
(() => {
  const $ = id => document.getElementById(id), host = $("view-deposits");
  if (!host) return;
  const api = (...args) => window.Salon.api(...args);
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const fa = n => new Intl.NumberFormat("fa-IR").format(n);
  const amount = n => fa(n) + " تومان";
  const stamp = s => new Intl.DateTimeFormat("fa-IR", {dateStyle:"medium",timeStyle:"short",timeZone:"Asia/Tehran"}).format(new Date(s));
  const today = () => new Intl.DateTimeFormat("en-CA", {timeZone:"Asia/Tehran",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
  const states = {awaiting_receipt:"منتظر اعلام واریز",partial:"بخشی تأیید شده",pending_review:"منتظر بررسی مدیر",verified:"بیعانه تأیید شده",reconciliation_needed:"نیازمند تعیین تکلیف",reconciled:"تعیین تکلیف ثبت شده"};
  const statuses = {scheduled:"ثبت اولیه",confirmed:"نوبت قطعی",arrived:"مراجعه کرده",completed:"انجام شده",cancelled:"لغوشده",no_show:"عدم حضور"};
  const receiptStates = {pending:"اعلام مشتری؛ بررسی نشده",confirmed:"تأیید دستی مدیر",rejected:"رد شده توسط مدیر"};
  const kinds = {applied_to_invoice:"اعمال در صورتحساب خارج از این دفتر",refund_reported:"اعلام بازپرداخت انجام‌شده",retained:"ثبت نگهداری با توافق/سیاست سالن"};
  let initialized = false, offset = 0, revision = 0, selected = null, opening = 0, busy = false, pickerVersion = 0;
  const isManager = () => window.Salon.state.auth?.role === "manager";
  const errorText = (target, error) => {target.textContent = error.message || String(error); target.hidden = false;};
  const number = (value, label) => {
    const normalized = String(value).replace(/[۰-۹٠-٩]/g, c => String("۰۱۲۳۴۵۶۷۸۹".includes(c) ? "۰۱۲۳۴۵۶۷۸۹".indexOf(c) : "٠١٢٣٤٥٦٧٨٩".indexOf(c))).replace(/[,٬\s]/g, "");
    if (!/^\d+$/.test(normalized) || !Number.isSafeInteger(Number(normalized)) || Number(normalized) < 1 || Number(normalized)>1e12) throw Error(label + " باید عدد صحیح مثبت باشد.");
    return Number(normalized);
  };
  const field = (label, name, extra="") => `<label class="field">${label}<input name="${name}" ${extra}></label>`;
  const noteField = (label="توضیح", required=false) => `<label class="field">${label}<textarea name="note" rows="2" maxlength="1000" ${required?"required":""}></textarea></label>`;
  const formError = '<p class="form-error" role="alert" hidden></p>';
  const badge = state => `<span class="deposit-status" data-state="${esc(state)}">${esc(states[state] || state)}</span>`;

  function init() {
    if (initialized) return;
    initialized = true;
    host.innerHTML = `<div class="page-heading"><div><h1>پیگیری بیعانه</h1><p>از اعلام واریز مشتری تا بررسی مدیر و تعیین تکلیف نهایی.</p></div><button id="depositsRefresh" class="button button-subtle">تازه‌سازی</button></div>
      <p class="deposit-context">ثبت رسید، تأیید بانک نیست. این دفتر، درآمد ثبت‌شدهٔ نوبت را تغییر نمی‌دهد.</p>
      <p id="depositsError" class="global-error" role="alert" hidden></p>
      ${isManager()?`<details class="panel deposit-create"><summary>تعیین بیعانه برای یک نوبت</summary><form id="depositCreate" class="deposit-form">
        <div class="deposit-pick"><label class="field">روز نوبت<input type="date" id="depositDay" value="${today()}" required></label><button type="button" id="depositLoadAppointments" class="button button-subtle">دریافت نوبت‌ها</button></div>
        <label class="field">نوبت مشتری<select name="appointment_id" id="depositAppointment" required><option value="">ابتدا نوبت‌های روز را دریافت کنید</option></select></label>
        ${field("بیعانهٔ مورد انتظار (تومان)","expected_amount_toman",'inputmode="numeric" required maxlength="20"')}${noteField("توضیح توافق با مشتری")}${formError}
        <p class="field-hint">این مبلغ خودکار از مشتری درخواست یا دریافت نمی‌شود. نوبت انتخابی را پیش از ثبت بررسی کنید.</p><button class="button button-primary">ثبت پروندهٔ بیعانه</button></form></details>`:""}
      <section class="panel deposit-ledger"><div class="deposit-toolbar"><label class="field">وضعیت پرونده<select id="depositFilter"><option value="">همهٔ پرونده‌ها</option>${Object.entries(states).map(([key,label])=>`<option value="${key}">${label}</option>`).join("")}</select></label><p id="depositPageLabel" aria-live="polite"></p></div>
      <div id="depositRows" aria-live="polite"></div><div class="deposit-pages"><button id="depositPrevious" class="button button-subtle">صفحهٔ قبل</button><button id="depositNext" class="button button-subtle">صفحهٔ بعد</button></div></section>
      <dialog id="depositDialog" aria-labelledby="depositDialogTitle"><div class="dialog-heading"><h2 id="depositDialogTitle">پروندهٔ بیعانه</h2><button type="button" id="depositClose" class="button button-subtle">بستن</button></div><div id="depositDetail"></div></dialog>`;
    const style = document.createElement("style");
    style.textContent = `#view-deposits .deposit-context{color:var(--muted);margin:-8px 0 24px;max-width:75ch;line-height:1.9}.deposit-create{padding:20px 24px;margin-bottom:24px}.deposit-create summary{cursor:pointer;min-height:44px;display:list-item;align-content:center;font-weight:600}.deposit-form{display:grid;gap:16px;max-width:650px;margin-top:20px}.deposit-form .field{margin-bottom:0}.deposit-form input,.deposit-form select,.deposit-form textarea{font-size:16px;width:100%}.deposit-form .button{justify-self:start;min-height:44px}.deposit-pick{display:flex;gap:16px;align-items:end}.deposit-pick .field{flex:1}.deposit-ledger{padding:24px}.deposit-toolbar{display:flex;justify-content:space-between;gap:20px;align-items:end;border-bottom:1px solid var(--border);padding-bottom:20px}.deposit-toolbar .field{max-width:330px;margin:0;flex:1}.deposit-toolbar p,.deposit-pages{color:var(--muted);font-size:14px}.deposit-row{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr) auto;gap:24px;align-items:center;padding:24px 0;border-bottom:1px solid var(--border)}.deposit-row>div{min-width:0}.deposit-row strong{font-size:16px}.deposit-row p{color:var(--muted);margin-top:5px;font-size:14px;overflow-wrap:anywhere}.deposit-row-actions{display:grid;justify-items:end;gap:12px}.deposit-status{display:inline-block;padding:4px 10px;border-radius:6px;font-size:13px;background:var(--inset);color:var(--text);line-height:1.8}.deposit-status[data-state=pending_review],.deposit-status[data-state=reconciliation_needed]{background:var(--warning-bg);color:var(--warning)}.deposit-status[data-state=verified],.deposit-status[data-state=reconciled]{background:var(--success-bg);color:var(--success)}.deposit-empty{padding:44px 16px;color:var(--muted);text-align:center}.deposit-pages{display:flex;justify-content:space-between;gap:16px;padding-top:20px}#depositDialog{width:min(730px,calc(100vw - 32px));max-height:calc(100dvh - 32px);overflow:auto;padding:28px;background:var(--surface);color:var(--text);border:1px solid var(--border);border-radius:var(--radius)}#depositDialog::backdrop{background:color-mix(in srgb,var(--text) 35%,transparent)}#depositDialog .dialog-heading{display:flex;justify-content:space-between;align-items:start;gap:16px;margin-bottom:20px}#depositDialog p,#depositDialog dd,#depositDialog strong{overflow-wrap:anywhere}#depositDialog .deposit-summary{display:grid;grid-template-columns:1fr 1fr;gap:16px 24px;padding:20px 0;margin:16px 0;border-block:1px solid var(--border)}#depositDialog dt{font-size:13px;color:var(--muted)}#depositDialog dd{margin:4px 0 0;font-size:16px}#depositDialog h3{font-size:17px;margin:24px 0 12px}#depositDialog .deposit-note{color:var(--muted);font-size:14px;line-height:1.9}#depositDialog details{border-top:1px solid var(--border);margin-top:24px;padding-top:16px}#depositDialog summary{cursor:pointer;min-height:44px;align-content:center}#depositDialog .deposit-receipt{padding:20px 0;border-bottom:1px solid var(--border)}#depositDialog .deposit-receipt p{margin:6px 0;font-size:14px}#depositDialog .deposit-warning{color:var(--warning)}#depositDialog .deposit-review{margin-top:16px;padding-top:16px;border-top:1px dashed var(--border)}#depositDialog .deposit-actions{display:flex;gap:12px;flex-wrap:wrap}#depositDialog .deposit-audit{margin:0;padding-inline-start:20px;color:var(--muted);font-size:14px}#depositDialog .deposit-audit li{padding:8px 0}#view-deposits button,#depositDialog button{min-height:44px}#view-deposits button:focus-visible,#depositDialog :focus-visible{outline:3px solid var(--focus,var(--primary));outline-offset:3px}@media(max-width:1000px){.deposit-row{grid-template-columns:minmax(0,1fr) auto}.deposit-row-values{grid-column:1}.deposit-row-actions{grid-column:2;grid-row:1/3}}@media(max-width:600px){.deposit-row{grid-template-columns:1fr;gap:12px}.deposit-row-actions{grid-column:auto;grid-row:auto;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap}.deposit-ledger,.deposit-create{padding:18px}.deposit-toolbar{align-items:start;flex-direction:column;gap:12px}.deposit-toolbar .field{max-width:none;width:100%}.deposit-pick{align-items:stretch;flex-direction:column}.deposit-pick .button{justify-self:stretch}#depositDialog{padding:20px}#depositDialog .deposit-summary{grid-template-columns:1fr}.deposit-pages .button{padding-inline:12px}}`;
    document.head.append(style);
    $("depositsRefresh").onclick = refresh;
    $("depositFilter").onchange = () => {offset=0; refresh();};
    $("depositPrevious").onclick = () => {offset=Math.max(0,offset-50); refresh();};
    $("depositNext").onclick = () => {offset+=50; refresh();};
    $("depositClose").onclick = () => {if(!busy)$("depositDialog").close();};
    $("depositDialog").addEventListener("cancel", event => {if(busy)event.preventDefault();});
    $("depositDialog").addEventListener("close", () => {opening++; selected=null;});
    $("depositRows").addEventListener("click", event => {const button=event.target.closest("[data-deposit]");if(button)open(button.dataset.deposit);});
    $("depositDetail").addEventListener("submit", submitDetail);
    $("depositDetail").addEventListener("input", event => {const form=event.target.closest("form");if(form&&!busy)form.dataset.key=crypto.randomUUID();});
    if($("depositCreate")) {
      $("depositLoadAppointments").onclick = loadAppointments;
      $("depositDay").onchange = () => {pickerVersion++;$("depositAppointment").innerHTML='<option value="">نوبت‌های روز انتخابی را دریافت کنید</option>';};
      bindCreate();
    }
  }

  async function loadAppointments() {
    const turn=++pickerVersion, button=$("depositLoadAppointments"), error=$("depositCreate").querySelector('[role="alert"]');
    error.hidden=true;button.disabled=true;button.textContent="در حال دریافت…";
    try {
      const day=$("depositDay").value;if(!day)throw Error("روز نوبت را انتخاب کنید.");
      const rows=await api('/api/appointments?'+new URLSearchParams({day}));if(turn!==pickerVersion)return;
      const available=rows.filter(x=>["scheduled","confirmed","arrived"].includes(x.status));
      $("depositAppointment").innerHTML='<option value="">'+(available.length?"انتخاب نوبت مشتری":"این روز نوبت فعالی ندارد")+'</option>'+available.map(x=>`<option value="${esc(x.id)}">${esc(x.customer_name)} · ${esc(x.service_name)} · ${esc(x.time)} · شناسه ${esc(fa(x.id))}</option>`).join("");
    } catch(errorValue) {if(turn===pickerVersion)errorText(error,errorValue);}
    finally {button.disabled=false;button.textContent="دریافت نوبت‌ها";}
  }

  function bindCreate() {
    const form=$("depositCreate");let key=crypto.randomUUID(),sending=false;
    form.addEventListener("input",()=>{if(!sending)key=crypto.randomUUID();});
    form.addEventListener("submit",async event=>{
      event.preventDefault();if(sending)return;const body=Object.fromEntries(new FormData(form)),error=form.querySelector('[role="alert"]');error.hidden=true;
      try {body.appointment_id=number(body.appointment_id,"شناسه نوبت");body.expected_amount_toman=number(body.expected_amount_toman,"بیعانه");} catch(e){errorText(error,e);return;}
      sending=true;const controls=Array.from(form.elements).map(c=>[c,c.disabled]);controls.forEach(([c])=>c.disabled=true);form.setAttribute("aria-busy","true");
      try {const result=await api('/api/deposits',{method:'POST',body:{...body,idempotency_key:key}});key=crypto.randomUUID();form.reset();$("depositAppointment").innerHTML='<option value="">نوبت‌های روز را دریافت کنید</option>';await refresh();await open(result.deposit.id);window.Salon.toast("پروندهٔ بیعانه ثبت شد.");}
      catch(e){errorText(error,e);}
      finally{sending=false;controls.forEach(([c,disabled])=>c.disabled=disabled);form.removeAttribute("aria-busy");}
    });
  }

  async function refresh() {
    if(!window.Salon?.state.ready)return;
    init();const turn=++revision;$("depositsError").hidden=true;$("depositsRefresh").disabled=true;host.setAttribute("aria-busy","true");
    $("depositPrevious").disabled=true;$("depositNext").disabled=true;
    if(!$("depositRows").children.length)$("depositRows").innerHTML='<p class="deposit-empty">در حال دریافت پرونده‌ها…</p>';
    try {
      const params=new URLSearchParams({limit:50,offset});if($("depositFilter").value)params.set('state',$("depositFilter").value);
      const result=await api('/api/deposits?'+params);if(turn!==revision)return;
      $("depositRows").innerHTML=result.deposits.length?result.deposits.map(item=>`<article class="deposit-row"><div><strong>${esc(item.customer_name)}</strong><p>${esc(item.service_name)} · نوبت ${esc(fa(item.appointment_id))}</p><p>${esc(stamp(item.appointment_start_at))}</p><p>${esc(statuses[item.appointment_status])}</p></div><div class="deposit-row-values"><p>مورد انتظار: <strong>${esc(amount(item.expected_amount_toman))}</strong></p><p>تأیید دستی: ${esc(amount(item.verified_amount_toman))}</p>${item.pending_count?`<p>${esc(fa(item.pending_count))} رسید در انتظار بررسی</p>`:""}</div><div class="deposit-row-actions">${badge(item.state)}<button class="button button-subtle" data-deposit="${esc(item.id)}" aria-label="${esc('باز کردن پروندهٔ بیعانه '+item.customer_name)}">باز کردن پرونده</button></div></article>`).join(""):'<p class="deposit-empty">در این وضعیت، پرونده‌ای ثبت نشده است. '+(isManager()?"برای نوبتی که با مشتری توافق شده، بیعانه تعیین کنید.":"مدیر مبلغ مورد انتظار را برای نوبت ثبت می‌کند؛ سپس می‌توانید اعلام واریز مشتری را وارد کنید.")+'</p>';
      $("depositPageLabel").textContent='صفحهٔ '+fa(offset/50+1)+' · '+fa(result.deposits.length)+' پرونده';
      $("depositPrevious").disabled=offset===0;$("depositNext").disabled=!result.has_more;
    }catch(error){if(turn===revision){errorText($("depositsError"),error);$("depositRows").innerHTML='<p class="deposit-empty">دریافت پرونده‌ها انجام نشد. دوباره تازه‌سازی کنید.</p>';}}
    finally{if(turn===revision){$("depositsRefresh").disabled=false;host.removeAttribute("aria-busy");}}
  }

  async function open(id) {
    if(busy)return;const turn=++opening;selected=null;$("depositDetail").innerHTML='<p class="deposit-empty">در حال باز کردن پرونده…</p>';
    if(!$("depositDialog").open)$("depositDialog").showModal();
    try{const result=await api('/api/deposits/'+encodeURIComponent(id));if(turn!==opening)return;selected=result.deposit;renderDetail();}
    catch(error){if(turn===opening)$("depositDetail").innerHTML=`<p role="alert" class="form-error">${esc(error.message)}</p><p class="deposit-note">پنجره را ببندید و دوباره پرونده را باز کنید.</p>`;}
  }

  function renderDetail() {
    const d=selected;if(!d)return;
    const terminal=["completed","cancelled","no_show"].includes(d.appointment_status);
    const correction=Boolean(d.reconciliation&&d.reconciliation.appointment_status!==d.appointment_status);
    $("depositDialogTitle").textContent='بیعانهٔ '+d.customer_name;
    $("depositDetail").innerHTML=`<p>${esc(d.service_name)} · نوبت ${esc(fa(d.appointment_id))} · ${esc(stamp(d.appointment_start_at))}</p><p class="deposit-note">وضعیت نوبت: ${esc(statuses[d.appointment_status])}</p><dl class="deposit-summary"><div><dt>مورد انتظار طبق توافق</dt><dd>${esc(amount(d.expected_amount_toman))}</dd></div><div><dt>تأیید دستی مدیر</dt><dd>${esc(amount(d.verified_amount_toman))}</dd></div><div><dt>هنوز تأیید نشده از مبلغ مورد انتظار</dt><dd>${esc(amount(d.verification_remaining_toman))}</dd></div><div><dt>وضعیت پرونده</dt><dd>${badge(d.state)}</dd></div></dl><p class="deposit-note">${esc(d.note)}</p>
      ${d.reconciliation_needed?`<p class="deposit-warning">${d.reconciliation_reason==='excess_verified'?`مبلغ تأییدشده ${esc(amount(d.excess_amount_toman))} بیشتر از توافق اولیه است. مدیر باید اضافه‌واریز را با مشتری و حسابداری بررسی کند؛ تعیین تکلیف نهایی پس از پایان یا لغو نوبت ثبت می‌شود.`:d.reconciliation_reason==='appointment_changed'?'وضعیت نوبت پس از تعیین تکلیف تغییر کرده است. مدیر باید اختلاف را با مشتری و حسابداری بررسی کند.':'نوبت پایان یافته است. مدیر باید تکلیف بیعانه را با مشتری و حسابداری مشخص کند.'}</p>`:""}
      <h3>رسیدهای اعلام‌شده</h3><p class="deposit-note">مدیر باید واریز را از روی حساب سالن بررسی کند. ثبت و تأیید اینجا، استعلام بانکی انجام نمی‌دهد.</p>
      ${d.receipts.length?d.receipts.map(r=>`<article class="deposit-receipt"><strong>${esc(amount(r.amount_toman))}</strong><p>${esc(receiptStates[r.status])}</p><p>مرجع: <bdi>${esc(r.reference)}</bdi></p><p class="deposit-note">ثبت ${esc(r.recorded_by==='manager'?'مدیر':'منشی')} · ${esc(stamp(r.created_at))}</p>${r.note?`<p>${esc(r.note)}</p>`:""}${r.review_note?`<p>توضیح بررسی: ${esc(r.review_note)}</p>`:""}${isManager()&&r.status==='pending'?`<form class="deposit-form deposit-review" data-action="review" data-receipt="${esc(r.id)}"><label class="field">نتیجهٔ بررسی<select name="decision"><option value="confirmed">واریز را بررسی و تأیید کردم</option><option value="rejected">رسید تأیید نمی‌شود</option></select></label>${noteField("دلیل و مرجع بررسی مدیر",true)}${formError}<button class="button button-primary">ثبت نتیجهٔ بررسی</button></form>`:""}</article>`).join(""):'<p class="deposit-empty">هنوز رسیدی اعلام نشده است.</p>'}
      ${!d.reconciliation?`<details><summary>ثبت اعلام واریز مشتری</summary><form class="deposit-form" data-action="receipts">${field("مبلغ اعلام‌شده (تومان)","amount_toman",'inputmode="numeric" required maxlength="20"')}${field("شناسهٔ پیگیری و نام بانک/مرجع","reference",'required minlength="4" maxlength="120"')}${noteField("توضیح مشتری")}${formError}<p class="field-hint">فقط اطلاعات اعلام‌شدهٔ مشتری را وارد کنید. مبلغ تا بررسی مدیر تأییدشده محسوب نمی‌شود.</p><button class="button button-primary">ثبت به‌عنوان بررسی‌نشده</button></form></details>`:""}
      ${isManager()&&!d.receipt_count?`<details><summary>اصلاح مبلغ مورد انتظار</summary><form class="deposit-form" data-action="update">${field("بیعانهٔ مورد انتظار (تومان)","expected_amount_toman",`inputmode="numeric" required maxlength="20" value="${d.expected_amount_toman}"`)}<label class="field">توضیح توافق<textarea name="note" rows="2" maxlength="1000">${esc(d.note)}</textarea></label>${formError}<button class="button button-subtle">ذخیرهٔ مبلغ</button></form></details>`:""}
      ${d.reconciliation?`<h3>تعیین تکلیف ثبت‌شده توسط مدیر</h3><p>${esc(kinds[d.reconciliation.kind])} · ${esc(amount(d.reconciliation.amount_toman))}</p><p class="deposit-note">برای وضعیت «${esc(statuses[d.reconciliation.appointment_status])}» · مرجع: ${esc(d.reconciliation.reference)} · ${esc(stamp(d.reconciliation.created_at))}</p><p>${esc(d.reconciliation.note)}</p><p class="deposit-note">این ثبت، تراکنش بانکی یا تغییر خودکار درآمد انجام نداده است.</p>${correction&&!terminal?'<p class="deposit-warning">نوبت دوباره فعال شده است. پس از انجام خدمت، لغو یا ثبت عدم حضور، مدیر می‌تواند گزارش تعیین تکلیف را با حفظ سابقه اصلاح کند.</p>':""}`:""}
      ${isManager()&&terminal&&d.verified_amount_toman>0&&(!d.reconciliation||correction)?`<details><summary>${correction?'اصلاح تعیین تکلیف پس از تغییر وضعیت':'ثبت تعیین تکلیف بیعانه'}</summary><p class="deposit-note">${correction?'وضعیت نوبت عوض شده است. نتیجهٔ فعلی را با مرجع و توضیح تازه ثبت کنید؛ گزارش پیشین در تاریخچه حفظ می‌شود.':'پس از انجام واقعی عملیات در بانک یا حسابداری، نتیجه را اینجا ثبت کنید. همهٔ رسیدها باید قبلاً بررسی شده باشند.'} این فرم وجهی انتقال نمی‌دهد و درآمد را تغییر نمی‌دهد.</p><form class="deposit-form" data-action="reconcile"><label class="field">نتیجهٔ انجام‌شده<select name="kind">${Object.entries(kinds).filter(([key])=>key!=='applied_to_invoice'||d.appointment_status==='completed').map(([key,label])=>`<option value="${key}">${label}</option>`).join("")}</select></label>${field(correction?'شماره سند یا مرجع تازهٔ اصلاح':'شماره سند یا مرجع عملیات',"reference",'required maxlength="120"')}${noteField(correction?'توضیح تازه دربارهٔ اصلاح و توافق با مشتری':'شرح تعیین تکلیف و توافق با مشتری',true)}${formError}<button class="button button-primary" ${d.pending_count?'disabled':""}>${correction?'ثبت اصلاح با حفظ سابقه':'ثبت گزارش تعیین تکلیف'}</button>${d.pending_count?'<p class="deposit-warning">ابتدا رسیدهای بررسی‌نشده را تعیین تکلیف کنید.</p>':""}</form></details>`:""}
      ${isManager()?`<details><summary>تاریخچهٔ این پرونده</summary><ol class="deposit-audit">${(d.audit||[]).slice(0,20).map(a=>`<li>${esc(({created:'تعیین مبلغ بیعانه',expected_updated:'اصلاح مبلغ مورد انتظار',receipt_recorded:'ثبت اعلام واریز',receipt_confirmed:'تأیید دستی رسید',receipt_rejected:'رد رسید',reconciled:'ثبت تعیین تکلیف',reconciliation_corrected:'اصلاح تعیین تکلیف پس از تغییر وضعیت'})[a.action]||a.action)} · ${esc(a.actor_role==='manager'?'مدیر':'منشی')} · ${esc(stamp(a.created_at))}${a.details?.previous?`<p>گزارش پیشین: ${esc(kinds[a.details.previous.kind])} · ${esc(amount(a.details.previous.amount_toman))} · وضعیت «${esc(statuses[a.details.previous.appointment_status])}»</p><p>مرجع پیشین: ${esc(a.details.previous.reference)} · ${esc(stamp(a.details.previous.created_at))}</p><p>توضیح پیشین: ${esc(a.details.previous.note)}</p><p>مرجع اصلاح: ${esc(a.details.reference)} · ${esc(a.details.note)}</p>`:""}</li>`).join("")}</ol></details>`:""}`;
  }

  async function submitDetail(event) {
    const form=event.target.closest('form[data-action]');if(!form)return;event.preventDefault();if(busy||!selected)return;
    const action=form.dataset.action, d=selected, body=Object.fromEntries(new FormData(form)), error=form.querySelector('[role="alert"]');error.hidden=true;
    try {if(action==='receipts')body.amount_toman=number(body.amount_toman,'مبلغ اعلام‌شده');if(action==='update')body.expected_amount_toman=number(body.expected_amount_toman,'بیعانه');}
    catch(e){errorText(error,e);return;}
    if(action==='review')body.receipt_id=form.dataset.receipt;
    if(action==='reconcile')body.appointment_status=d.appointment_status;
    form.dataset.key ||= crypto.randomUUID();body.idempotency_key=form.dataset.key;body.expected_version=d.version;
    busy=true;const controls=Array.from($("depositDialog").querySelectorAll('input,select,textarea,button')).map(c=>[c,c.disabled]);controls.forEach(([c])=>c.disabled=true);form.setAttribute('aria-busy','true');
    try {
      const result=await api('/api/deposits/'+encodeURIComponent(d.id)+(action==='update'?'':'/'+action),{method:action==='update'?'PATCH':'POST',body});
      selected=result.deposit;renderDetail();await refresh();window.Salon.toast('تغییرات پرونده ثبت شد.');
    } catch(e) {errorText(error,e);}
    finally {controls.forEach(([c,disabled])=>c.disabled=disabled);form.removeAttribute('aria-busy');busy=false;$("depositClose").disabled=false;}
  }
  window.SalonDeposits={refresh};
  // Both workspace routers refresh on navigation and bootstrap. Only catch
  // up if this deferred script arrived after the current view was selected.
  if (window.Salon?.state.ready && window.Salon.state.view === 'deposits') refresh();
})();
