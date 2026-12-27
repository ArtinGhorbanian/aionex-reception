"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fa = value => new Intl.NumberFormat('fa-IR').format(value);
  const faText = value => String(value).replace(/[0-9]/g, digit => '۰۱۲۳۴۵۶۷۸۹'[digit]);
  let loading = null, latest = null;
  function error(message) { $('systemError').textContent = message; $('systemError').hidden = false; }
  function render(data) {
    $('systemSummary').textContent = data.attention_count ? `${fa(data.attention_count)} مورد برای بررسی دارید.` : 'تنظیمات بررسی‌شده کامل‌اند.';
    $('systemChecks').innerHTML = data.checks.map(item => `<li><div><strong>${esc(item.title)}</strong><p>${esc(faText(item.detail))}</p></div><span class="status-tag ${item.status === 'ok' ? 'success' : 'warning'}">${item.status === 'ok' ? 'آماده' : 'نیاز به بررسی'}</span>${item.status !== 'ok' ? `<a class="text-link" href="${esc(item.target)}" aria-label="بررسی ${esc(item.title)}">بررسی</a>` : ''}</li>`).join('');
    latest = data.latest_backup;
    $('backupDownload').hidden = !latest;
    $('backupStatus').textContent = latest ? 'آخرین نسخه: ' + new Intl.DateTimeFormat('fa-IR', {dateStyle:'medium',timeStyle:'short',timeZone:'Asia/Tehran'}).format(new Date(latest.created_at)) + ' · ' + fa(Math.max(1, Math.ceil(latest.size_bytes / 1024))) + ' کیلوبایت' : 'هنوز نسخه‌ای از این بخش ذخیره نشده است.';
  }
  async function refresh() {
    if (loading) return loading;
    $('systemRefresh').disabled = true;
    $('systemChecks').setAttribute('aria-busy','true');
    $('systemError').hidden = true;
    loading = (async () => {
      try { render(await window.Salon.api('/api/system/health')); }
      catch (issue) { error(issue.message); $('systemSummary').textContent = 'وضعیت دریافت نشد؛ دوباره بررسی کنید.'; }
      finally { loading = null; $('systemRefresh').disabled = false; $('systemChecks').setAttribute('aria-busy','false'); }
    })();
    return loading;
  }
  $('systemRefresh').addEventListener('click', refresh);
  $('backupCreate').addEventListener('click', async () => {
    const button = $('backupCreate');
    if (button.disabled) return;
    button.disabled = true; button.textContent = 'در حال ساخت و بررسی نسخه…'; $('systemError').hidden = true;
    try {
      latest = await window.Salon.api('/api/system/backups', {method:'POST', body:{}, timeout:120000});
      window.Salon.toast('نسخهٔ پشتیبان بررسی و در پوشهٔ داده‌های برنامه ذخیره شد.');
      if (loading) await loading;
      await refresh();
    } catch (issue) { error(issue.message + ' قبل از تلاش مجدد، «بررسی دوباره» را بزنید تا وضعیت آخرین نسخه مشخص شود.'); }
    finally { button.disabled = false; button.textContent = 'ساخت نسخهٔ پشتیبان'; }
  });
  $('backupDownload').addEventListener('click', async () => {
    if (!latest) return;
    const button = $('backupDownload'), selected = latest;
    button.disabled = true; $('systemError').hidden = true;
    try {
      const response = await window.Salon.api(selected.download_url, {rawResponse:true,timeout:120000});
      const blob = await response.blob(), url = URL.createObjectURL(blob), link = document.createElement('a');
      link.href = url; link.download = selected.filename; document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (issue) { error(issue.message); }
    finally { button.disabled = false; }
  });
  $('systemChecks').addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!link) return;
    if (link.hash === '#systemBackup') { event.preventDefault(); $('systemBackup').scrollIntoView({block:'center'}); $('backupCreate').focus(); }
    if (link.hash === '#settings') { event.preventDefault(); $('settingsTitle').scrollIntoView({block:'start'}); $('settingsForm').elements.salon_name.focus(); }
  });
  const onView = () => { if (window.Salon?.state.ready && location.hash === '#settings') refresh(); };
  window.addEventListener('hashchange', onView);
  window.addEventListener('salon-ready', onView);
  window.addEventListener('salon-integrations', onView);
  onView();
})();
