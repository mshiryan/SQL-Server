/* ---------- safe DOM access ----------
 * A page served from an old cache (or an old templates/index.html next to a
 * newer app.js) is missing some controls.  Reading `.classList` of a missing
 * element used to break the whole screen, so every lookup falls back to a
 * no-op stub and the missing selectors are counted for the version banner.
 */
const missingElements = new Set();
const stubElement = () => {
  const stub = {
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    style: {}, dataset: {}, elements: {},
    setAttribute() {}, removeAttribute() {}, getAttribute: () => null,
    addEventListener() {}, removeEventListener() {}, focus() {}, click() {},
    append() {}, appendChild() {}, remove() {},
    closest: () => stubElement(),
    querySelector: () => stubElement(),
    querySelectorAll: () => [],
    textContent: '', innerHTML: '', value: '', checked: false, disabled: false,
  };
  return stub;
};

const $ = (selector) => {
  const element = document.querySelector(selector);
  if (element) return element;
  missingElements.add(selector);
  return stubElement();
};
const on = (selector, event, handler) => {
  const element = document.querySelector(selector);
  if (element) element.addEventListener(event, handler);
  else missingElements.add(selector);
  return element;
};

const state = {
  connected: false,
  databases: [],
  database: '',
  tables: [],
  schema: 'dbo',
  table: '',
  page: 1,
  pageSize: 50,
  total: 0,
  columns: [],
  primaryKey: [],
  rows: [],
  editing: null,
  changedOnly: true,
  changedColumns: [],
  changes: [],
  changesFilter: null,
  changesMode: 'latest',
  remember: true,
  watch: null,
  watchAuto: true,
  watchTimer: null,
  sideMode: 'changed',
  dbTimer: null,
  dbPollBusy: false,
  lastPollAt: '',
  trackTimer: null,
  trackBusy: false,
  trackState: null,
  liveTimer: null,
  lastTrackCheckAt: '',
  lastDetection: null,
  detectedCount: 0,
  scan: null,
  scanTimer: null,
};

const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[char]));
const valueHtml = (value) => value === null || value === undefined
  ? '<span class="null-value">NULL</span>'
  : esc(value);
const fa = (value) => Number(value || 0).toLocaleString('fa-IR');

const api = async (url, options = {}) => {
  const response = await fetch(url, {
    ...options,
    cache: 'no-store',
    headers: { 'Cache-Control': 'no-cache', ...(options.headers || {}) },
  });
  let data;
  try {
    data = await response.json();
  } catch {
    data = { error: 'پاسخ برنامه قابل‌خواندن نیست.' };
  }
  if (!response.ok) throw new Error(data.error || `خطای ${response.status}`);
  return data;
};

function msg(element, text, error = false) {
  element.textContent = text;
  element.classList.remove('hidden', 'error', 'success');
  element.classList.add(error ? 'error' : 'success');
}

let toastTimer;
function toast(text, error = false) {
  const element = $('#toast');
  element.textContent = text;
  element.className = `toast ${error ? 'toast-error' : ''}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => element.classList.add('hidden'), 3800);
}

/* ---------- page/version handshake ---------- */

const APP_VERSION = '4.6.0';

function showVersionBanner(pageVersion, serverVersion) {
  if (document.getElementById('versionWarning')) return;
  const banner = document.createElement('div');
  banner.id = 'versionWarning';
  banner.className = 'version-warning';
  const missing = [...missingElements].slice(0, 8).join(' · ');
  banner.innerHTML = `
    <div>
      <b>نسخهٔ صفحهٔ بازشده با برنامه هم‌خوان نیست.</b>
      <span>صفحه: <code>${esc(pageVersion || 'نامشخص')}</code> · برنامه: <code>${esc(serverVersion)}</code>${missingElements.size ? ` · ${fa(missingElements.size)} عنصر رابط در این صفحه پیدا نشد` : ''}</span>
      <div class="version-hint">
        فایل‌های پروژه روی این سیستم قدیمی‌تر از سرور است. اگر برنامه را از سورس اجرا می‌کنید، یک بار
        <code>git pull</code> بزنید و برنامه را دوباره اجرا کنید؛ اگر نسخهٔ نصبی/EXE استفاده می‌کنید،
        نسخهٔ جدید را نصب کنید. سپس <b>Ctrl+Shift+R</b> بزنید.
        ${missing ? `<div class="version-missing">${esc(missing)}</div>` : ''}
      </div>
    </div>
    <button type="button" class="btn subtle">بارگذاری دوباره</button>`;
  document.body.prepend(banner);
  const button = banner.querySelector('button');
  if (button) {
    button.onclick = () => {
      sessionStorage.removeItem('holooVersionReload');
      location.reload();
    };
  }
}

async function checkPageVersion() {
  let data;
  try {
    data = await api('/api/version');
  } catch {
    return; // older server without the endpoint
  }
  const pageVersion = document.body.dataset.appVersion || '';
  if (!data.version || pageVersion === data.version) {
    sessionStorage.removeItem('holooVersionReload');
    return;
  }
  // Try one automatic reload first (HTML may just be cached).  If the files on
  // disk are really older, explain what to do instead of failing silently.
  if (!sessionStorage.getItem('holooVersionReload')) {
    sessionStorage.setItem('holooVersionReload', '1');
    location.reload();
    return;
  }
  showVersionBanner(pageVersion, data.version);
}

/* ---------- connection ---------- */

const form = $('#connectForm');
const field = (name) => form?.elements?.[name] || $('[name="' + name + '"]');

function setConnectedBadge(connected, serverInfo = '') {
  const badge = $('#connectionBadge');
  if (badge) {
    badge.className = `pill ${connected ? 'on' : 'off'}`;
    badge.textContent = connected ? '● متصل' : '● قطع';
  }
  const info = $('#serverInfo');
  if (serverInfo) {
    info.textContent = serverInfo;
    info.classList.remove('hidden');
  }
  $('#disconnectBtn').classList.toggle('hidden', !connected);
  document.querySelectorAll('#connectForm input:not([type=checkbox]), #connectForm select')
    .forEach((input) => { input.disabled = false; });
}

on('#auth', 'change', () => {
  const windows = $('#auth').value === 'windows';
  document.querySelectorAll('.sql-only').forEach((element) => {
    element.classList.toggle('hidden', windows);
  });
});

on('#connectForm input[name=remember]', 'change', () => {
  state.remember = field('remember').checked;
  field('savePassword').disabled = !state.remember;
  field('savePassword').closest('.remember-line')?.classList.toggle('is-disabled', !state.remember);
});

form.onsubmit = async (event) => {
  event.preventDefault();
  const button = $('#connectBtn');
  button.disabled = true;
  button.textContent = 'در حال بررسی…';
  $('#connectMessage').classList.add('hidden');
  try {
    const body = Object.fromEntries(new FormData(form));
    body.remember = field('remember').checked;
    body.savePassword = field('savePassword').checked;
    body.legacy2008 = field('legacy2008').checked;
    if (body.instance && body.port) {
      throw new Error('پورت و Instance را هم‌زمان وارد نکنید؛ یکی را خالی بگذارید.');
    }
    const data = await api('/api/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    state.remember = body.remember;
    applyConnection(data.databases, data.serverName, data.version);
    msg($('#connectMessage'), body.remember
      ? `اتصال موفق بود؛ ${fa(data.databases.length)} دیتابیس در دسترس است. اطلاعات اتصال ذخیره شد.`
      : `اتصال موفق بود؛ ${fa(data.databases.length)} دیتابیس در دسترس است.`);
    toast('اتصال با موفقیت برقرار شد.');
    await afterConnect(data.remember ? (data.lastDatabase || '') : '');
  } catch (error) {
    state.connected = false;
    setConnectedBadge(false);
    msg($('#connectMessage'), error.message, true);
  } finally {
    button.disabled = false;
    button.innerHTML = 'تست اتصال <span>←</span>';
  }
};

function applyConnection(databases, serverName, version) {
  state.connected = true;
  state.databases = databases;
  setConnectedBadge(true, `${serverName}  ·  SQL Server ${version}`);
  renderDbs();
  startLiveTicker();
  renderLiveBar();
  setConnectPanelCollapsed(true);
  renderConnectionSummary();
}

async function afterConnect(preferredDatabase = '') {
  showChangesView();
  startDatabasePolling();
  await loadChanges();
  const target = state.databases.includes(preferredDatabase)
    ? preferredDatabase
    : state.databases[0];
  if (target) await loadTables(target);
  await pollDatabaseChanges(true);
}

on('#disconnectBtn', 'click', async () => {
  if (!window.confirm('اتصال قطع و اطلاعات ذخیره‌شدهٔ اتصال حذف شود؟ تاریخچهٔ تغییرات برنامه پاک نمی‌شود.')) return;
  try {
    await api('/api/disconnect', { method: 'POST', body: JSON.stringify({ forget: true }) });
  } catch (error) {
    toast(error.message, true);
  }
  state.connected = false;
  state.databases = [];
  state.tables = [];
  state.database = '';
  state.table = '';
  state.changes = [];
  state.watch = null;
  state.lastPollAt = '';
  stopWatchPolling();
  stopDatabasePolling();
  stopTableTracking();
  state.trackState = null;
  state.lastDetection = null;
  state.detectedCount = 0;
  state.lastTrackCheckAt = '';
  const counter = $('#liveCount');
  if (counter) counter.classList.add('hidden');
  renderTrackStatus();
  renderWatchStatus();
  renderLiveBar();
  setConnectedBadge(false);
  $('#dbList').innerHTML = '<div class="placeholder">برای شروع، ابتدا به سرور وصل شوید.</div>';
  $('#tablePane').classList.add('hidden');
  $('#serverInfo').classList.add('hidden');
  $('#changesGroups').innerHTML = '';
  $('#changesCount').textContent = '';
  showWelcome();
  setConnectPanelCollapsed(false);
  renderConnectionSummary();
  form.reset();
  field('legacy2008').checked = true;
  field('remember').checked = true;
  field('savePassword').checked = true;
  toast('اطلاعات اتصال ذخیره‌شده حذف شد.');
});

function fillForm(config, remembered, passwordSaved) {
  if (!config) return;
  field('server').value = config.server || 'localhost';
  field('instance').value = config.instance || '';
  field('port').value = config.port || '';
  field('auth').value = config.auth || 'sql';
  $('#auth').dispatchEvent(new Event('change'));
  field('driver').value = config.driver || 'ODBC Driver 17 for SQL Server';
  field('username').value = config.username || '';
  field('legacy2008').checked = Boolean(config.legacy2008);
  field('remember').checked = Boolean(remembered);
  field('savePassword').checked = Boolean(passwordSaved);
  field('password').placeholder = config.hasPassword
    ? 'رمز ذخیره شده است (برای تغییر، مقدار جدید بگذارید)'
    : 'رمز SQL Server';
}

function applySession(data) {
  applyConnection(data.databases, data.serverName, data.version);
  msg($('#connectMessage'), 'اتصال ذخیره‌شده به‌طور خودکار برقرار شد؛ نیازی به وارد کردن دوبارهٔ مشخصات نیست.');
  return afterConnect(data.lastDatabase);
}

async function restoreSession() {
  let data;
  try {
    data = await api('/api/session');
  } catch {
    return;
  }
  fillForm(data.config, data.remembered, data.passwordSaved);
  if (!data.config) return;

  if (data.connected && data.databases) {
    await applySession(data);
    return;
  }

  if (!data.remembered) {
    setConnectedBadge(false);
    return;
  }

  // The program may have restarted, so ask the backend to re-open the saved
  // connection on its own (the stored password never leaves the server).
  try {
    const again = await api('/api/session/reconnect', { method: 'POST' });
    await applySession(again);
  } catch (error) {
    setConnectedBadge(false);
    msg($('#connectMessage'),
      `${error.message} مشخصات از قبل پر شده است؛ رمز را بررسی و «تست اتصال» را بزنید.`,
      true);
  }
}

/* ---------- live status bar ----------
 * Answers one question at any moment: has the program noticed the change?
 */
const timeAgo = (iso) => {
  if (!iso) return '';
  const diff = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (diff < 2) return 'همین حالا';
  if (diff < 60) return `${fa(diff)} ثانیه پیش`;
  if (diff < 3600) return `${fa(Math.round(diff / 60))} دقیقه پیش`;
  return formatWhen(iso);
};

function setLiveBar(kind, title, detail, meta = '') {
  const bar = $('#liveBar');
  bar.className = `live-bar ${kind}`;
  $('#liveTitle').textContent = title;
  $('#liveDetail').textContent = detail || '';
  $('#liveMeta').textContent = meta;
}

function renderLiveBar() {
  if (!state.connected) {
    setLiveBar('off', 'پایش زنده غیرفعال است', 'برای شروع، به SQL Server وصل شوید.');
    return;
  }

  const track = state.trackState;
  const detection = state.lastDetection;
  const checkAge = track && track.ok ? timeAgo(state.lastTrackCheckAt || state.lastPollAt) : timeAgo(state.lastPollAt);
  const meta = checkAge ? `آخرین بررسی: ${checkAge}` : '';

  if (detection) {
    const values = detection.detail || `${detection.field}: ${detection.old ?? 'NULL'} → ${detection.new ?? 'NULL'}`;
    const parts = [
      `${detection.schema}.${detection.table}`,
      detection.keyDisplay, values, formatWhen(detection.at),
    ].filter(Boolean);
    setLiveBar('detected', '✔ تغییر شناسایی شد', parts.join(' · '), meta);
    return;
  }

  if (!track) {
    setLiveBar('wait', '✔ مطلع هستم — پایش دیتابیس روشن است',
      'برای دیدن ویرایش‌های داخل هلو، جدولی که تغییر می‌دهید را از فهرست سمت راست باز نگه دارید. هنوز تغییری شناسایی نشده است.',
      meta);
    return;
  }
  if (track.loading) {
    setLiveBar('wait', 'در حال آماده‌سازی پایش…', `${track.schema}.${track.table}`, meta);
    return;
  }
  if (!track.ok) {
    setLiveBar('error', '✖ پایش تغییر این جدول ممکن نیست',
      `${track.schema}.${track.table} — ${track.error || 'دلیل نامشخص'}`,
      meta);
    return;
  }
  setLiveBar('live', '✔ مطلع و آماده‌ام — منتظر تغییر در هلو…',
    `پایش زنده روی ${track.schema}.${track.table} (${fa(track.rowCount)} رکورد) · هر ۱۲ ثانیه`,
    meta);
}

function noteDetection(change) {
  state.lastDetection = {
    at: new Date().toISOString(),
    schema: change.schema, table: change.table,
    field: change.field, old: change.old, new: change.new,
    keyDisplay: change.keyDisplay, detail: change.detail || '',
  };
  state.detectedCount += 1;
  const counter = $('#liveCount');
  if (counter) {
    counter.textContent = `${fa(state.detectedCount)} تغییر از زمان اتصال`;
    counter.classList.remove('hidden');
  }
  renderLiveBar();
}

function startLiveTicker() {
  if (state.liveTimer) return;
  state.liveTimer = setInterval(() => {
    if (!state.connected) return;
    renderLiveBar();
  }, 1000);
}

/* ---------- row-level tracking of the open table ----------
 * Editing a record does not add a row, so the count watcher cannot see it.
 * For the table that is open we keep the SQL checksum of every row and read
 * only the rows whose checksum changed, reporting the changed fields with
 * their old and new value.
 */
function stopTableTracking() {
  if (state.trackTimer) {
    clearInterval(state.trackTimer);
    state.trackTimer = null;
  }
}

async function startTableTracking(schema, table) {
  stopTableTracking();
  state.trackState = { loading: true, schema, table };
  renderTrackStatus();
  try {
    const data = await api('/api/track', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ database: state.database, schema, table }),
    });
    state.trackState = { ...data, ok: true };
    state.lastDetection = null;
    state.lastTrackCheckAt = new Date().toISOString();
  } catch (error) {
    state.trackState = { ok: false, error: error.message, schema, table };
  }
  renderTrackStatus();
  renderLiveBar();
  if (state.trackState?.ok) {
    state.trackTimer = setInterval(() => checkTableTracking(true), 12000);
  }
}

async function checkTableTracking(silent = false) {
  const track = state.trackState;
  if (!track?.ok || state.trackBusy || !state.connected) return;
  state.trackBusy = true;
  try {
    const query = new URLSearchParams({
      database: state.database, schema: track.schema, table: track.table,
    });
    const data = await api(`/api/track/check?${query}`);
    state.lastTrackCheckAt = new Date().toISOString();
    if (data.tracking) renderLiveBar();
    if (!data.tracking) {
      await startTableTracking(track.schema, track.table);
      return;
    }
    const total = (data.added || 0) + (data.changed || 0) + (data.removed || 0);
    if (total > 0) {
      state.trackState = { ...track, lastChangeAt: new Date().toISOString(), lastChange: data };
      await loadChanges();
      const changes = data.changes || [];
      changes.forEach((change) => {
        noteDetection({ ...change, schema: track.schema, table: track.table });
      });
      const sample = changes.slice(0, 2)
        .map((change) => `${change.field}: ${change.old ?? 'NULL'} → ${change.new ?? 'NULL'}`)
        .join(' · ');
      toast(`✔ تغییر در ${track.schema}.${track.table} شناسایی شد${sample ? ` — ${sample}` : ''}`);
    } else if (!silent) {
      toast('هیچ تغییری در این جدول پیدا نشد.');
    }
    renderTrackStatus();
    renderLiveBar();
  } catch (error) {
    if (!silent) toast(error.message, true);
  } finally {
    state.trackBusy = false;
  }
}

function renderTrackStatus() {
  const host = $('#trackStatus');
  if (!host) return;
  const track = state.trackState;
  if (!track || !state.connected) {
    host.className = 'side-note off';
    host.textContent = 'پایش تغییر این جدول: غیرفعال';
    return;
  }
  if (track.loading) {
    host.className = 'side-note';
    host.textContent = 'پایش تغییر: در حال آماده‌سازی…';
    return;
  }
  if (!track.ok) {
    host.className = 'side-note error';
    host.textContent = `پایش ممکن نیست: ${track.error || ''}`;
    return;
  }
  host.className = 'side-note on';
  host.textContent = track.lastChangeAt
    ? `پایش تغییر ${track.schema}.${track.table} فعال · آخرین تغییر ${formatWhen(track.lastChangeAt)}`
    : `پایش تغییر ${track.schema}.${track.table} فعال (${fa(track.rowCount)} رکورد) · هر ۱۲ ثانیه بررسی می‌شود`;
}

/* ---------- automatic database monitoring ----------
 * Independent of the visible mode: every 15 s the backend compares the table
 * row counts and the primary-key high-water marks, so a record added in Holoo
 * or SSMS is noticed even when its table was never opened here.
 */
function stopDatabasePolling() {
  if (state.dbTimer) {
    clearInterval(state.dbTimer);
    state.dbTimer = null;
  }
}

function startDatabasePolling() {
  stopDatabasePolling();
  if (!state.connected) return;
  state.dbTimer = setInterval(() => pollDatabaseChanges(true), 15000);
}

async function pollDatabaseChanges(silent = false) {
  if (!state.connected || !state.database || state.dbPollBusy) return;
  state.dbPollBusy = true;
  try {
    const data = await api(`/api/changed-tables?database=${encodeURIComponent(state.database)}`);
    state.lastPollAt = new Date().toISOString();
    renderWatchStatus();
    renderLiveBar();
    if (data.baselineCreated) {
      if (!silent) toast('وضعیت پایهٔ دیتابیس ثبت شد؛ از این پس رکوردهای تازه خودکار شناسایی می‌شوند.');
      return;
    }
    if (data.newCount > 0) {
      (data.tables || []).forEach((table) => {
        (table.records || []).forEach((record) => noteDetection({
          schema: table.schema, table: table.table, field: '(رکورد جدید)',
          old: null, new: record.keyDisplay, keyDisplay: record.keyDisplay,
        }));
      });
      const names = (data.tables || []).filter((table) => table.detected > 0)
        .map((table) => `${table.schema}.${table.table}`);
      await loadChanges();
      toast(`${fa(data.newCount)} رکورد تازه شناسایی شد: ${names.join('، ')}`);
      if (state.changesMode === 'new' && state.table) checkWatch(true);
    }
  } catch {
    /* a dropped connection is reported by the other calls */
  } finally {
    state.dbPollBusy = false;
  }
}

function renderWatchStatus() {
  const host = $('#watchStatus');
  if (!host) return;
  if (!state.connected || !state.database) {
    host.className = 'side-note off';
    host.textContent = 'پایش خودکار: غیرفعال';
    return;
  }
  host.className = 'side-note on';
  host.textContent = state.lastPollAt
    ? `پایش خودکار فعال · آخرین بررسی ${formatWhen(state.lastPollAt)}`
    : 'پایش خودکار فعال · در حال بررسی…';
}

/* ---------- connection panel state ---------- */
function setConnectPanelCollapsed(collapsed) {
  const panel = $('#connectPanel');
  if (!panel) return;
  panel.classList.toggle('collapsed', collapsed);
  const button = $('#connectToggle');
  if (button) button.textContent = collapsed ? 'تغییر اتصال' : 'بستن';
}

function renderConnectionSummary() {
  const chip = $('#connectionSummary');
  if (!chip) return;
  if (!state.connected) {
    chip.classList.add('hidden');
    return;
  }
  chip.textContent = `متصل · ${state.database || 'بدون دیتابیس'}`;
  chip.classList.remove('hidden');
}

on('#connectToggle', 'click', () => {
  const panel = $('#connectPanel');
  setConnectPanelCollapsed(!panel.classList.contains('collapsed'));
});

/* ---------- databases & tables ---------- */

function renderDbs() {
  const host = $('#dbList');
  host.innerHTML = '';
  state.databases.forEach((name) => {
    const button = document.createElement('button');
    button.className = `db-item ${state.database === name ? 'active' : ''}`;
    button.innerHTML = `<span class="db-symbol">▣</span><span>${esc(name)}</span><span class="chevron">‹</span>`;
    button.onclick = () => loadTables(name);
    host.append(button);
  });
}

async function loadTables(database) {
  state.database = database;
  renderDbs();
  $('#tablePane').classList.remove('hidden');
  $('#tableList').innerHTML = '<div class="placeholder">در حال خواندن ساختار…</div>';
  try {
    const data = await api(`/api/tables?database=${encodeURIComponent(database)}`);
    state.tables = data.tables;
    renderTables();
    state.lastPollAt = '';
    renderConnectionSummary();
    startDatabasePolling();
    pollDatabaseChanges(true);
    restoreLastTable(database);
    api('/api/session/database', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ database }),
    }).catch(() => {});
  } catch (error) {
    $('#tableList').innerHTML = `<div class="error-text">${esc(error.message)}</div>`;
  }
}

function restoreLastTable(database) {
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem('holooLastTable') || 'null');
  } catch {
    saved = null;
  }
  if (!saved || saved.database !== database) return;
  const exists = state.tables.some((table) =>
    table.schema === saved.schema && table.name === saved.table);
  if (!exists || (state.table === saved.table && state.schema === saved.schema)) return;
  selectTable(saved.schema, saved.table);
}

function changeCountFor(schema, table) {
  const group = state.changes.find((item) =>
    item.database === state.database && item.schema === schema && item.table === table);
  return group ? group.fieldCount : 0;
}

const formatWhen = (iso) => {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso || '';
  const time = date.toLocaleTimeString('fa-IR', { hour: '2-digit', minute: '2-digit' });
  if (date.toDateString() === new Date().toDateString()) return time;
  return `${date.toLocaleDateString('fa-IR')} ${time}`;
};

function renderChangedTables(host, filter) {
  const changed = state.changes.filter((group) =>
    (!state.database || group.database === state.database)
    && `${group.schema}.${group.table}`.toLowerCase().includes(filter));

  if (!changed.length) {
    host.innerHTML = `<div class="placeholder">هیچ جدولی اخیراً تغییر نکرده است.<div class="placeholder-actions"><button type="button" class="btn subtle" id="sideShowAll">همهٔ جدول‌ها</button></div></div>`;
    const button = $('#sideShowAll');
    if (button) button.onclick = () => setSideMode('all');
    return;
  }

  changed.forEach((group) => {
    const button = document.createElement('button');
    button.className = `table-item ${state.table === group.table && state.schema === group.schema ? 'active' : ''}`;
    button.innerHTML = `<span class="changed-dot"></span><span class="table-name">${esc(group.table)}<small>${esc(group.schema)}</small></span><span class="change-badge" title="${fa(group.fieldCount)} فیلد تغییرکرده">${fa(group.fieldCount)} تغییر</span><span class="row-num">${esc(formatWhen(group.lastChange))}</span>`;
    button.onclick = () => selectTable(group.schema, group.table);
    host.append(button);
  });
}

function renderAllTables(host, filter) {
  state.tables
    .filter((table) => `${table.schema}.${table.name}`.toLowerCase().includes(filter))
    .forEach((table) => {
      const button = document.createElement('button');
      const changed = changeCountFor(table.schema, table.name);
      button.className = `table-item ${state.table === table.name && state.schema === table.schema ? 'active' : ''}`;
      button.innerHTML = `<span>▤</span><span class="table-name">${esc(table.name)}<small>${esc(table.schema)}</small></span>${changed ? `<span class="change-badge" title="${fa(changed)} فیلد تغییرکرده">${fa(changed)} تغییر</span>` : ''}<span class="row-num">${fa(table.rowCount)}</span>`;
      button.onclick = () => selectTable(table.schema, table.name);
      host.append(button);
    });
  if (!host.children.length) host.innerHTML = '<div class="placeholder">جدولی پیدا نشد.</div>';
}

function renderTables() {
  const filter = ($('#tableSearch').value || '').toLowerCase();
  const host = $('#tableList');
  host.innerHTML = '';
  $('#sideChangedBtn').classList.toggle('active', state.sideMode === 'changed');
  $('#sideAllBtn').classList.toggle('active', state.sideMode === 'all');
  $('#sideChangedBtn').setAttribute('aria-pressed', String(state.sideMode === 'changed'));
  $('#sideAllBtn').setAttribute('aria-pressed', String(state.sideMode === 'all'));

  if (state.sideMode === 'changed') {
    $('#tableCount').textContent = fa(state.changes.filter((group) =>
      !state.database || group.database === state.database).length);
    renderChangedTables(host, filter);
  } else {
    $('#tableCount').textContent = fa(state.tables.length);
    renderAllTables(host, filter);
  }
}

function setSideMode(mode) {
  state.sideMode = mode;
  renderTables();
}

on('#sideChangedBtn', 'click', () => setSideMode('changed'));
on('#sideAllBtn', 'click', () => setSideMode('all'));
on('#sideClearBtn', 'click', () => clearChangedList($('#sideClearBtn')));
on('#tableSearch', 'input', renderTables);
on('#refreshDbs', 'click', () => state.connected && api('/api/databases')
  .then((data) => {
    state.databases = data.databases;
    renderDbs();
  })
  .catch((error) => toast(error.message, true)));

/* ---------- views ---------- */

function showWelcome() {
  $('#welcome').classList.remove('hidden');
  $('#tableView').classList.add('hidden');
  $('#changesView').classList.add('hidden');
}

function showChangesView() {
  $('#welcome').classList.add('hidden');
  $('#tableView').classList.add('hidden');
  $('#changesView').classList.remove('hidden');
}

function showRecordsView() {
  stopWatchPolling();
  $('#welcome').classList.add('hidden');
  $('#changesView').classList.add('hidden');
  $('#tableView').classList.remove('hidden');
}

async function selectTable(schema, table) {
  state.schema = schema;
  state.table = table;
  state.changesFilter = { schema, table };
  state.page = 1;
  state.columns = [];
  state.rows = [];
  state.changedColumns = [];
  $('#selectedTable').textContent = `${schema}.${table}`;
  $('#crumb').textContent = state.database;
  $('#columnDrawer').classList.add('hidden');
  try {
    localStorage.setItem('holooLastTable', JSON.stringify({
      database: state.database, schema, table,
    }));
  } catch { /* private mode: nothing to remember */ }
  renderTables();
  showChangesView();
  if (state.changesMode === 'new') {
    await startWatch(schema, table);
  } else {
    renderChanges();
  }
  startTableTracking(schema, table);
}

async function openRecords(schema, table, changedOnly = true) {
  startTableTracking(schema, table);
  state.schema = schema;
  state.table = table;
  state.page = 1;
  state.changedOnly = changedOnly;
  $('#selectedTable').textContent = `${schema}.${table}`;
  $('#crumb').textContent = state.database;
  $('#columnDrawer').classList.add('hidden');
  renderTables();
  showRecordsView();
  await loadRows();
}

on('#backToChanges', 'click', () => {
  state.changesFilter = null;
  showChangesView();
  startWatchPolling();
  renderChanges();
});

on('#showAllChanges', 'click', () => {
  state.changesFilter = null;
  renderChanges();
});

on('#latestModeBtn', 'click', () => setChangesMode('latest'));
on('#allModeBtn', 'click', () => setChangesMode('all'));
on('#newRecordsModeBtn', 'click', () => setChangesMode('new'));

function setChangesMode(mode) {
  state.changesMode = mode;
  if (mode === 'new' && state.table) {
    state.watch ? checkWatch() : startWatch(state.schema, state.table);
  }
  startWatchPolling();
  renderChanges();
}

/* ---------- new records added by other programs ---------- */

function stopWatchPolling() {
  if (state.watchTimer) {
    clearInterval(state.watchTimer);
    state.watchTimer = null;
  }
}

function startWatchPolling() {
  stopWatchPolling();
  const polling = state.changesMode === 'new' && state.watchAuto && state.table && state.connected;
  if (!polling) return;
  state.watchTimer = setInterval(() => {
    if (state.changesMode === 'new' && state.table) checkWatch(true);
  }, 10000);
}

async function startWatch(schema, table) {
  stopWatchPolling();
  state.watch = { loading: true };
  renderChanges();
  try {
    const data = await api('/api/watch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ database: state.database, schema, table }),
    });
    state.watch = data;
  } catch (error) {
    state.watch = { error: error.message };
  }
  renderChanges();
  startWatchPolling();
}

async function checkWatch(silent = false) {
  if (!state.table) return;
  try {
    const query = new URLSearchParams({ database: state.database, schema: state.schema, table: state.table });
    const data = await api(`/api/watch/check?${query}`);
    const before = state.watch?.newCount || 0;
    state.watch = data;
    if (data.newCount > before) await loadChanges();
    renderChanges();
    if (data.newCount > before) {
      toast(`${fa(data.newCount)} رکورد تازه در ${state.schema}.${state.table} پیدا شد.`);
    } else if (!silent && data.baselineCreated) {
      toast('وضعیت پایه ثبت شد؛ از این پس رکوردهای تازه نمایش داده می‌شوند.');
    }
  } catch (error) {
    if (!silent) toast(error.message, true);
    state.watch = { ...(state.watch || {}), error: error.message };
    renderChanges();
  }
}

async function loadChanges() {
  try {
    const data = await api('/api/changes');
    state.changes = data.tables || [];
    renderChanges();
    renderTables();
  } catch (error) {
    state.changes = [];
    renderChanges(error.message);
  }
}

function newestChange() {
  if (!state.changes.length) return null;
  const group = state.changes[0];
  const change = group.changes[0];
  if (!change) return null;
  return { group, change };
}

function latestChangeCard({ group, change }, othersCount) {
  const fieldName = esc(change.field);
  const key = esc(change.keyDisplay || change.key);
  return `
    <section class="change-group latest-change">
      <div class="change-group-head">
        <div>
          <h3>${esc(group.schema)}.${esc(group.table)} <span class="db-tag">${esc(group.database)}</span></h3>
          <span class="change-group-meta">آخرین تغییر ثبت‌شده · ${esc(formatWhen(change.time))}</span>
        </div>
        <div class="head-actions">
          <button type="button" class="btn subtle" data-records-schema="${esc(group.schema)}" data-records-table="${esc(group.table)}">رکوردهای تغییرکرده</button>
          <button type="button" class="btn subtle" data-all-records-schema="${esc(group.schema)}" data-all-records-table="${esc(group.table)}">همهٔ رکوردها</button>
        </div>
      </div>
      <div class="latest-grid">
        <div class="latest-item"><span>کلید رکورد</span><b>${key}</b></div>
        <div class="latest-item"><span>فیلد تغییرکرده</span><b class="latest-field">${fieldName}</b></div>
        <div class="latest-item is-value"><span>مقدار ثبت‌شده</span><b>${valueHtml(change.new)}</b></div>
        <div class="latest-item"><span>مقدار قبلی</span><b>${valueHtml(change.old)}</b></div>
        <div class="latest-item wide"><span>شرح کار</span><b>${esc(change.description)}</b></div>
      </div>
      <div class="latest-foot">${othersCount > 0
        ? `فقط همین یک مورد نمایش داده می‌شود؛ ${fa(othersCount)} تغییر ثبت‌شدهٔ دیگر پنهان شده است.`
        : 'این تنها تغییر ثبت‌شده است.'}
        <button type="button" class="linkish" id="latestShowAll">نمایش همهٔ تغییرات ثبت‌شده</button>
      </div>
    </section>`;
}

function newRecordsPanel() {
  if (!state.table) {
    return `<div class="empty-row">یک جدول را از فهرست کنار صفحه انتخاب کنید تا رکوردهای تازهٔ همان جدول پایش شود.
      <div class="empty-actions">رکوردهایی که در نرم‌افزار هلو یا SSMS (خارج از این برنامه) اضافه می‌شوند، اینجا و فقط همین‌ها نمایش داده می‌شوند.</div></div>`;
  }
  const watch = state.watch;
  const head = (meta, actions = '') => `
    <div class="change-group-head">
      <div>
        <h3>${esc(state.schema)}.${esc(state.table)} <span class="db-tag">${esc(state.database)}</span></h3>
        <span class="change-group-meta">${meta}</span>
      </div>
      <div class="head-actions">${actions}</div>
    </div>`;

  if (!watch || watch.loading) {
    return `<section class="change-group">${head('در حال آماده‌سازی پایش…')}
      <div class="empty-row">لطفاً صبر کنید…</div></section>`;
  }
  if (watch.error) {
    return `<section class="change-group">${head('پایش رکوردهای تازه', '<button type="button" class="btn subtle" id="watchRetry">تلاش دوباره</button>')}
      <div class="error-text">${esc(watch.error)}</div></section>`;
  }

  const baseline = watch.baseline || {};
  const records = watch.records || [];
  const actions = `
    <button type="button" class="btn subtle" id="watchCheck">بررسی فوری</button>
    <button type="button" class="btn subtle" id="watchReset">به‌روزرسانی وضعیت پایه</button>`;
  const meta = `وضعیت پایه: ${fa(baseline.count)} رکورد · از ${esc(baseline.time || '')} · بررسی خودکار هر ۱۰ ثانیه`;

  const recordsHtml = records.length
    ? records.map((record) => `
      <div class="new-record">
        <div class="new-record-head">
          <b>${esc(record.keyDisplay)}</b>
          <span>${fa(record.fieldCount)} فیلد مقداردار از ${fa(record.columnCount)} ستون</span>
        </div>
        <div class="new-record-fields">
          ${record.fields.map((item) => `<div class="new-field"><span>${esc(item.name)}</span><b>${valueHtml(item.value)}</b></div>`).join('')}
        </div>
      </div>`).join('')
    : `<div class="empty-row">هنوز رکورد تازه‌ای بعد از وضعیت پایه اضافه نشده است. اگر همین حالا در هلو یا SSMS رکوردی اضافه کنید، تا ۱۰ ثانیه بعد اینجا و فقط همین‌ها نمایش داده می‌شود.</div>`;

  const summary = watch.newCount
    ? `<div class="watch-summary">${fa(watch.newCount)} رکورد تازه${watch.removedCount ? ` · ${fa(watch.removedCount)} رکورد حذف‌شده` : ''}${watch.newCount > records.length ? ` · ${fa(records.length)} مورد اول نمایش داده شده` : ''}</div>`
    : '';

  return `<section class="change-group watch-panel">${head(meta, actions)}
    ${summary}
    <div class="watch-body">${recordsHtml}</div>
    <div class="watch-foot">
      <label class="remember-line"><span><input type="checkbox" id="watchAuto" ${state.watchAuto ? 'checked' : ''}> بررسی خودکار</span></label>
      <span>هیچ داده‌ای در دیتابیس تغییر نمی‌کند؛ فقط کلیدهای جدول خوانده و مقایسه می‌شوند.</span>
    </div>
    ${watch.message ? `<div class="watch-note">${esc(watch.message)}</div>` : ''}
  </section>`;
}

function bindNewRecordsActions() {
  const retry = $('#watchRetry');
  if (retry) retry.onclick = () => startWatch(state.schema, state.table);
  const check = $('#watchCheck');
  if (check) check.onclick = () => checkWatch();
  const reset = $('#watchReset');
  if (reset) reset.onclick = () => startWatch(state.schema, state.table);
  const auto = $('#watchAuto');
  if (auto) {
    auto.onchange = () => {
      state.watchAuto = auto.checked;
      startWatchPolling();
    };
  }
}

function renderChanges(error = '') {
  const host = $('#changesGroups');
  const countLabel = $('#changesCount');
  ['latest', 'new', 'all'].forEach((mode) => {
    const button = $(`#${mode === 'new' ? 'newRecordsModeBtn' : mode === 'all' ? 'allModeBtn' : 'latestModeBtn'}`);
    button.classList.toggle('active', state.changesMode === mode);
    button.setAttribute('aria-pressed', String(state.changesMode === mode));
  });
  $('#showAllChanges').classList.toggle('hidden', !state.changesFilter);

  if (state.changesMode === 'new') {
    countLabel.textContent = '';
    host.innerHTML = newRecordsPanel();
    bindNewRecordsActions();
    return;
  }

  if (error) {
    countLabel.textContent = '';
    host.innerHTML = `<div class="error-text">${esc(error)}</div>`;
    return;
  }

  const totalFields = state.changes.reduce((sum, group) => sum + group.fieldCount, 0);
  countLabel.textContent = state.changes.length
    ? `${fa(state.changes.length)} جدول تغییرکرده · ${fa(totalFields)} فیلد`
    : '';

  const emptyHtml = state.changesFilter
    ? `<div class="empty-row">برای ${esc(state.changesFilter.schema)}.${esc(state.changesFilter.table)} هنوز تغییری از طریق برنامه ثبت نشده است؛ همهٔ رکوردهای جدول نمایش داده نمی‌شوند.
         <div class="empty-actions"><button type="button" class="btn subtle" id="emptyOpenChanged">رکوردهای تغییرکرده</button><button type="button" class="btn subtle" id="emptyOpenRows">همهٔ رکوردها برای ویرایش</button></div></div>`
    : '<div class="empty-row">هنوز تغییری از طریق این برنامه ثبت نشده است. پس از اولین ویرایش، فقط همان یک مورد با فیلد و مقدار ثبت‌شده در اینجا نمایش داده می‌شود.</div>';

  if (!state.changes.length) {
    host.innerHTML = emptyHtml;
    bindEmptyActions();
    return;
  }

  if (state.changesMode === 'latest') {
    const newest = newestChange();
    const latestGroup = newest.group;
    const visibleGroup = state.changesFilter
      ? state.changes.find((group) => group.schema === state.changesFilter.schema && group.table === state.changesFilter.table)
      : null;
    if (state.changesFilter && !visibleGroup) {
      host.innerHTML = emptyHtml;
      bindEmptyActions();
      return;
    }
    const card = state.changesFilter
      ? { group: visibleGroup, change: visibleGroup.changes[0] }
      : newest;
    const others = state.changesFilter
      ? visibleGroup.fieldCount - 1
      : totalFields - 1;
    host.innerHTML = latestChangeCard(card, others);
    $('#latestShowAll').onclick = () => {
      state.changesMode = 'all';
      renderChanges();
    };
    bindGroupActions();
    return;
  }

  const filtered = state.changesFilter
    ? state.changes.filter((group) =>
      group.schema === state.changesFilter.schema && group.table === state.changesFilter.table)
    : state.changes;

  if (!filtered.length) {
    host.innerHTML = emptyHtml;
    bindEmptyActions();
    return;
  }

  host.innerHTML = filtered.map((group) => `
    <section class="change-group">
      <div class="change-group-head">
        <div>
          <h3>${esc(group.schema)}.${esc(group.table)} <span class="db-tag">${esc(group.database)}</span></h3>
          <span class="change-group-meta">${fa(group.fieldCount)} فیلد تغییرکرده · ${fa(group.recordCount)} رکورد · آخرین تغییر: ${esc(group.lastChange)}</span>
        </div>
        <div class="head-actions">
          <button type="button" class="btn subtle" data-records-schema="${esc(group.schema)}" data-records-table="${esc(group.table)}">رکوردهای تغییرکرده</button>
          <button type="button" class="btn subtle" data-all-records-schema="${esc(group.schema)}" data-all-records-table="${esc(group.table)}">همهٔ رکوردها</button>
        </div>
      </div>
      <div class="change-fields-wrap"><table class="change-fields-table">
        <thead><tr><th>فیلد تغییرکرده</th><th>کلید رکورد</th><th>مقدار ثبت‌شده</th><th>مقدار قبلی</th><th>زمان</th><th>شرح کار</th></tr></thead>
        <tbody>${group.changes.map((item) => `<tr><td class="changed-field"><b>${esc(item.field)}</b></td><td>${esc(item.keyDisplay || item.key)}</td><td class="registered-value">${valueHtml(item.new)}</td><td>${valueHtml(item.old)}</td><td>${esc(formatWhen(item.time))}</td><td>${esc(item.description)}</td></tr>`).join('')}</tbody>
      </table></div>
    </section>`).join('');
  bindGroupActions();
}

function bindGroupActions() {
  document.querySelectorAll('[data-records-schema]').forEach((button) => {
    button.onclick = () => openRecords(button.dataset.recordsSchema, button.dataset.recordsTable, true);
  });
  document.querySelectorAll('[data-all-records-schema]').forEach((button) => {
    button.onclick = () => openRecords(button.dataset.allRecordsSchema, button.dataset.allRecordsTable, false);
  });
}

function bindEmptyActions() {
  const schema = state.changesFilter?.schema;
  const table = state.changesFilter?.table;
  if (!schema) return;
  $('#emptyOpenChanged').onclick = () => openRecords(schema, table, true);
  $('#emptyOpenRows').onclick = () => openRecords(schema, table, false);
}

async function clearChangedList(button) {
  if (!window.confirm('فهرست جدول‌های تغییرکرده و تاریخچهٔ نمایش پاک شود؟ هیچ داده‌ای از SQL Server حذف نمی‌شود و از این پس فقط تغییرات تازه نمایش داده می‌شوند.')) return;
  if (button) button.disabled = true;
  try {
    await api('/api/activity/clear', { method: 'POST' });
    state.changes = [];
    renderTables();
    if (state.changesMode === 'new' && state.table) {
      await startWatch(state.schema, state.table);
    } else {
      state.watch = null;
      renderChanges();
    }
    if (!$('#tableView').classList.contains('hidden') && state.changedOnly) await loadRows();
    toast('فهرست پاک شد؛ از این پس فقط تغییرات تازه نمایش داده می‌شود.');
  } catch (error) {
    toast(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

on('#clearActivity', 'click', () => clearChangedList($('#clearActivity')));

/* ---------- record grid ---------- */

async function loadRows() {
  const query = new URLSearchParams({
    database: state.database,
    schema: state.schema,
    table: state.table,
    page: state.page,
    pageSize: state.pageSize,
  });
  if (state.changedOnly) query.set('changedOnly', 'true');
  $('#dataTable tbody').innerHTML = '<tr><td colspan="20" class="placeholder">در حال دریافت داده‌ها…</td></tr>';
  try {
    const data = await api(`/api/rows?${query}`);
    state.rows = data.rows;
    state.columns = data.columns;
    state.primaryKey = data.primaryKey;
    state.total = data.total;
    state.changedColumns = data.changedColumns || [];
    renderRows();
  } catch (error) {
    state.rows = [];
    state.columns = [];
    state.total = 0;
    $('#dataTable tbody').innerHTML = `<tr><td class="error-text">${esc(error.message)}</td></tr>`;
  }
}

function updateViewButtons() {
  $('#showAllBtn').classList.toggle('active', !state.changedOnly);
  $('#showChangesBtn').classList.toggle('active', state.changedOnly);
  $('#showAllBtn').setAttribute('aria-pressed', String(!state.changedOnly));
  $('#showChangesBtn').setAttribute('aria-pressed', String(state.changedOnly));
}

function renderRows() {
  const table = $('#dataTable');
  const head = table.querySelector('thead');
  const body = table.querySelector('tbody');
  head.innerHTML = `<tr><th class="row-index">#</th>${state.columns.map((column) => `<th>${esc(column.name)}${column.primaryKey ? ' <i class="key-mark" title="کلید اصلی">◆</i>' : ''}<small>${esc(column.type)}</small></th>`).join('')}</tr>`;

  if (!state.rows.length) {
    const emptyText = state.changedOnly
      ? 'هیچ رکورد تغییرکرده‌ای برای این جدول ثبت نشده است. برای دیدن یا ویرایش سایر رکوردها، «همه ستون‌ها» را انتخاب کنید.'
      : 'این جدول رکوردی ندارد.';
    body.innerHTML = `<tr><td class="empty-row" colspan="${Math.max(1, state.columns.length + 1)}">${emptyText}</td></tr>`;
  } else {
    body.innerHTML = state.rows.map((row, index) => `<tr><td class="row-index">${fa((state.page - 1) * state.pageSize + index + 1)}</td>${state.columns.map((column) => {
      const value = row[column.name];
      const type = String(column.type || '').toLowerCase();
      const editable = state.primaryKey.length && !column.primaryKey && !column.identity
        && !column.computed && !['timestamp', 'rowversion', 'image', 'binary', 'varbinary'].includes(type)
        && !(typeof value === 'string' && value.startsWith('<binary:'));
      return `<td class="${column.primaryKey ? 'pk-cell' : ''}">${editable ? `<button class="cell-value" data-row="${index}" data-field="${esc(column.name)}" title="برای ویرایش کلیک کنید">${valueHtml(value)}</button>` : valueHtml(value)}</td>`;
    }).join('')}</tr>`).join('');
    body.querySelectorAll('.cell-value').forEach((button) => {
      button.onclick = () => openEdit(Number(button.dataset.row), button.dataset.field);
    });
  }

  $('#rowCount').textContent = state.changedOnly
    ? `${fa(state.total)} رکورد تغییرکرده · ${fa(state.changedColumns.length)} ستون تغییرکرده`
    : `${fa(state.total)} رکورد · ${fa(state.columns.length)} فیلد`;
  $('#pageLabel').textContent = `صفحه ${fa(state.page)} از ${fa(Math.max(1, Math.ceil(state.total / state.pageSize)))}`;
  $('#prevPage').disabled = state.page <= 1;
  $('#nextPage').disabled = state.page * state.pageSize >= state.total;
  $('#tableNotice').textContent = state.changedOnly
    ? 'حالت «فقط تغییرکرده‌ها»: فقط رکوردهایی که از طریق برنامه تغییر کرده‌اند، همراه کلید اصلی و ستون‌های تغییرکرده نمایش داده می‌شوند.'
    : state.primaryKey.length
      ? 'برای ویرایش، روی مقدار خانه کلیک کنید. هر تغییر مستقیماً در SQL Server ذخیره می‌شود.'
      : 'این جدول کلید اصلی ندارد؛ برای جلوگیری از ویرایش اشتباه، ویرایش غیرفعال است.';
  $('#tableMeta').textContent = state.changedOnly
    ? `نمایش فقط آخرین تغییر هر فیلد · ${state.primaryKey.length ? 'کلید اصلی: ' + state.primaryKey.join(', ') : 'بدون کلید اصلی'}`
    : `${state.primaryKey.length ? 'کلید اصلی: ' + state.primaryKey.join(', ') : 'بدون کلید اصلی'} · ترتیب بر اساس کلید اصلی`;
  updateViewButtons();
}

function setChangedOnly(value) {
  if (state.changedOnly === value) return;
  state.changedOnly = value;
  state.page = 1;
  loadRows();
}

on('#showAllBtn', 'click', () => setChangedOnly(false));
on('#showChangesBtn', 'click', () => setChangedOnly(true));
on('#prevPage', 'click', () => {
  if (state.page > 1) {
    state.page -= 1;
    loadRows();
  }
});
on('#nextPage', 'click', () => {
  if (state.page * state.pageSize < state.total) {
    state.page += 1;
    loadRows();
  }
});
on('#pageSize', 'change', () => {
  state.pageSize = Number($('#pageSize').value);
  state.page = 1;
  loadRows();
});

on('#schemaBtn', 'click', async () => {
  const drawer = $('#columnDrawer');
  if (!drawer.classList.contains('hidden')) {
    drawer.classList.add('hidden');
    return;
  }
  try {
    const data = await api(`/api/columns?database=${encodeURIComponent(state.database)}&schema=${encodeURIComponent(state.schema)}&table=${encodeURIComponent(state.table)}`);
    drawer.innerHTML = `<div class="schema-head"><b>ساختار ${esc(state.schema)}.${esc(state.table)}</b><span>${fa(data.columns.length)} ستون</span></div><div class="schema-grid">${data.columns.map((column) => `<div class="schema-col"><b>${esc(column.name)}</b><span>${esc(column.type)}${column.maxLength > 0 && column.maxLength < 8000 ? `(${column.maxLength})` : ''}</span><small>${column.primaryKey ? 'کلید اصلی · ' : ''}${column.nullable ? 'NULL مجاز' : 'اجباری'}${column.identity ? ' · Identity' : ''}${column.computed ? ' · محاسباتی' : ''}</small></div>`).join('')}</div>`;
    drawer.classList.remove('hidden');
  } catch (error) {
    toast(error.message, true);
  }
});

/* ---------- edit modal ---------- */

function openEdit(index, fieldName) {
  const row = state.rows[index];
  state.editing = { row, field: fieldName };
  $('#editTitle').textContent = fieldName;
  $('#editContext').textContent = `${state.database} · ${state.schema}.${state.table} · ${state.primaryKey.map((key) => `${key} = ${row.__key[key]}`).join(' / ')}`;
  $('#newValue').value = row[fieldName] === null ? '' : row[fieldName];
  $('#newValue').dataset.wasNull = row[fieldName] === null ? '1' : '0';
  $('#editDescription').value = '';
  $('#editError').classList.add('hidden');
  $('#editModal').classList.remove('hidden');
  $('#newValue').focus();
}

function closeModal() {
  $('#editModal').classList.add('hidden');
  state.editing = null;
}
on('#modalClose', 'click', closeModal);
on('#cancelEdit', 'click', closeModal);
on('#editModal', 'click', (event) => {
  if (event.target.id === 'editModal') closeModal();
});

on('#saveEdit', 'click', async () => {
  if (!state.editing) return;
  const description = $('#editDescription').value.trim();
  if (!description) {
    msg($('#editError'), 'شرح تغییر را وارد کنید.', true);
    return;
  }
  const { row, field: fieldName } = state.editing;
  const wasNull = $('#newValue').dataset.wasNull === '1';
  const raw = $('#newValue').value;
  let value = wasNull && raw === '' ? null : raw;
  const column = state.columns.find((item) => item.name === fieldName);
  const type = String(column.type || '').toLowerCase();
  if (value !== null && ['tinyint', 'smallint', 'int', 'bigint', 'decimal', 'numeric', 'float', 'real', 'money', 'smallmoney'].includes(type)) {
    if (!value.trim() || Number.isNaN(Number(value))) {
      msg($('#editError'), 'برای این فیلد باید مقدار عددی معتبر وارد کنید.', true);
      return;
    }
  } else if (value !== null && type === 'bit') {
    if (!['0', '1', 'true', 'false'].includes(value.toLowerCase())) {
      msg($('#editError'), 'مقدار bit باید 0 یا 1 باشد.', true);
      return;
    }
    value = ['1', 'true'].includes(value.toLowerCase());
  }

  const button = $('#saveEdit');
  button.disabled = true;
  button.textContent = 'در حال ذخیره…';
  try {
    await api('/api/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        database: state.database,
        schema: state.schema,
        table: state.table,
        field: fieldName,
        key: row.__key,
        value,
        description,
      }),
    });
    closeModal();
    state.changesMode = 'latest';
    await loadChanges();
    await loadRows();
    toast('تغییر ذخیره شد؛ فقط همین مورد به‌عنوان آخرین تغییر نمایش داده می‌شود.');
  } catch (error) {
    msg($('#editError'), error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = 'ذخیره در دیتابیس';
  }
});

/* ---------------------------------------------------------------
   Full database scan
   One button reads every table's fingerprint (COUNT + checksums) and
   reports any table that changed since the previous scan.
   --------------------------------------------------------------- */
function renderScanHint() {
  const hint = $('#scanHint');
  if (!hint) return;
  let scanned = false;
  try { scanned = localStorage.getItem('holooScanBaseline') === '1'; } catch { /* private mode */ }
  hint.classList.toggle('hidden', scanned || Boolean(state.scan));
}

function markScanBaseline() {
  try { localStorage.setItem('holooScanBaseline', '1'); } catch { /* private mode */ }
  renderScanHint();
}

function renderScanPanel() {
  const panel = $('#scanPanel');
  if (!panel) return;
  const scan = state.scan;
  if (!scan) {
    panel.classList.add('hidden');
    panel.innerHTML = '';
    return;
  }
  panel.classList.remove('hidden');

  if (scan.status === 'running') {
    const percent = Math.max(0, Math.min(100, Number(scan.progress) || 0));
    panel.className = 'scan-panel running';
    panel.innerHTML = `
      <div class="scan-head">
        <div class="scan-title"><span class="scan-spinner"></span>
          <div><b>در حال پویش همهٔ جدول‌ها…</b>
          <span>${esc(scan.current || 'در حال خواندن فهرست جدول‌ها')}</span></div>
        </div>
        <div class="scan-count">${fa(scan.done)} از ${fa(scan.total)} جدول</div>
      </div>
      <div class="scan-progress"><span style="width:${percent}%"></span></div>
      <div class="scan-foot">هر جدول فقط یک بار خوانده می‌شود؛ هیچ داده‌ای تغییر نمی‌کند.</div>`;
    return;
  }

  if (scan.status === 'error') {
    panel.className = 'scan-panel error';
    panel.innerHTML = `
      <div class="scan-head"><div class="scan-title"><b>پویش انجام نشد</b>
        <span>${esc(scan.message || 'خطای نامشخص')}</span></div>
        <button type="button" class="btn ghost" id="scanRetry">تلاش دوباره</button></div>`;
    on('#scanRetry', 'click', startScan);
    return;
  }

  const tables = scan.changedTables || [];
  panel.className = 'scan-panel done';
  const rows = tables.length
    ? tables.slice(0, 30).map((item) => {
      const badges = [
        item.newRecords ? `<span class="scan-badge new">${fa(item.newRecords)} رکورد تازه</span>` : '',
        item.changedColumns && item.changedColumns.length
          ? `<span class="scan-badge">${fa(item.changedColumns.length)} ستون تغییرکرده</span>` : '',
        item.delta ? `<span class="scan-badge">${item.delta > 0 ? '+' : ''}${fa(item.delta)} رکورد</span>` : '',
        item.precise ? '<span class="scan-badge ok">جزئیات دقیق</span>' : '',
      ].filter(Boolean).join('');
      return `<button type="button" class="scan-item" data-scan-schema="${esc(item.schema)}" data-scan-table="${esc(item.table)}">
          <span class="scan-item-name">${esc(item.schema)}.${esc(item.table)}</span>
          <span class="scan-item-meta">${badges || 'تغییر کرده'}</span>
        </button>`;
    }).join('')
    : `<div class="scan-empty">هیچ جدولی نسبت به پویش قبلی تغییر نکرده است.</div>`;

  const subtitle = tables.length
    ? `${fa(scan.done)} جدول بررسی شد · ${fa(scan.newRecords || 0)} رکورد تازه`
      + (scan.fieldChanges ? ` · ${fa(scan.fieldChanges)} تغییر فیلد` : '')
      + (scan.finishedAt ? ` · ${esc(formatWhen(scan.finishedAt))}` : '')
    : esc(scan.message || 'تغییری نسبت به پویش قبلی پیدا نشد.');

  panel.innerHTML = `
    <div class="scan-head">
      <div class="scan-title"><b>${tables.length ? `✔ ${fa(tables.length)} جدول تغییر کرده` : '✔ پویش کامل شد'}</b>
        <span>${subtitle}</span></div>
      <div class="head-actions">
        <button type="button" class="btn ghost" id="scanAgain">پویش دوباره</button>
        <button type="button" class="icon-btn" id="scanClose" title="بستن">×</button>
      </div>
    </div>
    <div class="scan-list">${rows}</div>
    ${(scan.errors && scan.errors.length)
      ? `<div class="scan-foot">${fa(scan.errors.length)} جدول خوانده نشد: ${esc(scan.errors[0])}</div>` : ''}`;

  if (scan.errors && scan.errors.length === 0 && !scan.changedTables.length) markScanBaseline();
  on('#scanAgain', 'click', startScan);
  on('#scanClose', 'click', () => { state.scan = null; renderScanPanel(); });
  panel.querySelectorAll('.scan-item').forEach((button) => {
    button.onclick = () => selectTable(button.dataset.scanSchema, button.dataset.scanTable);
  });
}

function stopScanPolling() {
  if (state.scanTimer) {
    clearInterval(state.scanTimer);
    state.scanTimer = null;
  }
}

function watchScan() {
  stopScanPolling();
  state.scanTimer = setInterval(async () => {
    try {
      const data = await api('/api/scan/status');
      state.scan = data;
      renderScanPanel();
      if (data.status !== 'running') {
        stopScanPolling();
        const button = $('#scanBtn');
        if (button) {
          button.disabled = false;
          button.textContent = '🔍 پویش کامل جدول‌ها';
        }
        if (data.status === 'done') {
          markScanBaseline();
          await loadChanges();
          const count = (data.changedTables || []).length;
          if (count) {
            const first = data.changedTables[0];
            noteDetection({
              schema: first.schema, table: first.table, field: 'پویش کامل جدول‌ها',
              keyDisplay: '',
              detail: `${fa(count)} جدول تغییر کرده`
                + (data.newRecords ? ` · ${fa(data.newRecords)} رکورد تازه` : ''),
            });
            toast(`پویش کامل: ${fa(count)} جدول تغییر کرده${data.newRecords ? ` · ${fa(data.newRecords)} رکورد تازه` : ''}`);
          } else {
            toast('پویش کامل تمام شد؛ تغییری نسبت به قبل پیدا نشد.');
          }
        }
      }
    } catch (error) {
      stopScanPolling();
      const button = $('#scanBtn');
      if (button) {
        button.disabled = false;
        button.textContent = '🔍 پویش کامل جدول‌ها';
      }
      toast(error.message, true);
    }
  }, 1200);
}

async function startScan() {
  if (!state.connected || !state.database) {
    toast('برای پویش، اول وصل شوید و یک دیتابیس انتخاب کنید.', true);
    return;
  }
  const button = $('#scanBtn');
  if (button) {
    button.disabled = true;
    button.textContent = 'در حال پویش…';
  }
  state.scan = { status: 'running', done: 0, total: 0, current: '', progress: 0, changedTables: [] };
  renderScanPanel();
  try {
    const data = await api('/api/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ database: state.database }),
    });
    state.scan = data;
    renderScanPanel();
    watchScan();
  } catch (error) {
    if (button) {
      button.disabled = false;
      button.textContent = '🔍 پویش کامل جدول‌ها';
    }
    state.scan = { status: 'error', message: error.message, changedTables: [] };
    renderScanPanel();
    toast(error.message, true);
  }
}

on('#scanBtn', 'click', startScan);
on('#clearActivity', 'click', () => {
  state.scan = null;
  renderScanPanel();
  renderScanHint();
});

checkPageVersion();
renderScanHint();
renderLiveBar();
startLiveTicker();
restoreSession();
