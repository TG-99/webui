const VALID_TABS = new Set(['home', 'offers', 'insight', 'manage']);

function resolveInitialTab() {
  const hashTab = window.location.hash.replace('#', '').trim();
  if (VALID_TABS.has(hashTab)) return hashTab;
  const saved = localStorage.getItem('ryze_active_tab');
  if (VALID_TABS.has(saved)) return saved;
  return 'home';
}

const state = {
  csrf: document.querySelector('meta[name="csrf-token"]')?.content || '',
  selectedMsisdn: localStorage.getItem('ryze_selected_msisdn') || '',
  activeTab: resolveInitialTab(),
  sims: [],
  fleet: {},
  summary: null,
  products: null,
  productsPromise: null,
  activeStoreCategory: 'all',
  activeValidity: 'all',
  activeRing: 'internet',
  historyKind: 'internet',
  balanceHidden: false,
  modalConfirmCb: null,
  theme: localStorage.getItem('ryze_theme') || (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'),
};

function esc(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function fmtNum(n, dec = 0) {
  const num = Number(n || 0);
  return num.toLocaleString('en-US', {
    minimumFractionDigits: dec,
    maximumFractionDigits: dec,
  });
}

function getBstParts(date = new Date()) {
  const parts = {};
  new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Dhaka',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  })
    .formatToParts(date)
    .forEach((p) => {
      if (p.type !== 'literal') parts[p.type] = p.value;
    });
  return parts;
}

function formatBstClock(date = new Date()) {
  return new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Dhaka',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  }).format(date);
}

function formatBstDateTime(raw) {
  if (!raw) return '';
  const s = String(raw).trim();
  if (!s) return '';
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
    const dt = new Date(`${s}T00:00:00+06:00`);
    if (!Number.isNaN(dt.getTime())) {
      return new Intl.DateTimeFormat('en-GB', {
        timeZone: 'Asia/Dhaka',
        day: '2-digit',
        month: 'short',
        year: 'numeric',
      }).format(dt);
    }
  }
  const hasTime = /\d{1,2}:\d{2}/.test(s);
  const normalized = /^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}/.test(s) ? `${s.replace(' ', 'T')}+06:00` : s;
  const dt = new Date(normalized);
  if (!Number.isNaN(dt.getTime()) && hasTime) {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Asia/Dhaka',
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: true,
    }).format(dt);
  }
  return s;
}

function toast(msg, type = 'info') {
  const wrap = document.getElementById('toast-container');
  const el = document.createElement('div');
  el.className = `toast ${type === 'err' ? 'err' : ''}`;
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

async function apiFetch(url, opts = {}) {
  const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
  if (opts.method && opts.method !== 'GET') {
    headers['X-CSRF-Token'] = state.csrf;
  }
  const res = await fetch(url, { ...opts, headers });
  if (res.status === 401 && !url.includes('/api/sim/dashboard')) {
    window.location.href = '/login';
    throw new Error('Unauthorized');
  }
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, status: res.status, data };
}

// ================= THEME =================

const SUN_ICON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>';
const MOON_ICON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>';

function applyTheme(theme) {
  state.theme = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', state.theme);
  localStorage.setItem('ryze_theme', state.theme);
  const label = state.theme === 'dark' ? 'Light Mode' : 'Dark Mode';
  const dBtn = document.getElementById('btn-theme-desktop');
  const mBtn = document.getElementById('btn-theme-mobile');
  const hBtn = document.getElementById('btn-theme-header');
  if (dBtn) dBtn.textContent = label;
  if (mBtn) mBtn.textContent = label;
  if (hBtn) hBtn.innerHTML = state.theme === 'dark' ? SUN_ICON : MOON_ICON;
}

applyTheme(state.theme);
document.getElementById('btn-theme-header')?.addEventListener('click', () => {
  applyTheme(state.theme === 'light' ? 'dark' : 'light');
});
document.getElementById('btn-theme-desktop')?.addEventListener('click', () => {
  applyTheme(state.theme === 'light' ? 'dark' : 'light');
});
document.getElementById('btn-theme-mobile')?.addEventListener('click', () => {
  applyTheme(state.theme === 'light' ? 'dark' : 'light');
});

// ================= MODALS =================

function openConfirm(title, body, onConfirm) {
  document.getElementById('modal-title').textContent = title;
  document.getElementById('modal-body').textContent = body;
  state.modalConfirmCb = onConfirm;
  document.getElementById('confirm-modal').classList.remove('hidden');
}

function closeConfirm() {
  document.getElementById('confirm-modal').classList.add('hidden');
  state.modalConfirmCb = null;
}

document.getElementById('modal-cancel').addEventListener('click', closeConfirm);
document.getElementById('modal-ok').addEventListener('click', async () => {
  const cb = state.modalConfirmCb;
  closeConfirm();
  if (cb) await cb();
});

// ================= NAVIGATION =================

function setSelectedSim(msisdn) {
  state.selectedMsisdn = msisdn || '';
  if (state.selectedMsisdn) {
    localStorage.setItem('ryze_selected_msisdn', state.selectedMsisdn);
  } else {
    localStorage.removeItem('ryze_selected_msisdn');
  }
}

function switchTab(tabName, triggerLoad = true) {
  if (!VALID_TABS.has(tabName)) tabName = 'home';
  state.activeTab = tabName;
  localStorage.setItem('ryze_active_tab', tabName);
  if (window.location.hash !== `#${tabName}`) {
    history.replaceState(null, '', `#${tabName}`);
  }

  document.querySelectorAll('.rail-item, .bnav-item').forEach((b) => {
    b.classList.toggle('active', b.dataset.tab === tabName);
  });
  document.querySelectorAll('.tab-panel').forEach((p) => {
    p.classList.toggle('active', p.id === `tab-${tabName}`);
  });

  if (!triggerLoad) return;
  if (tabName === 'offers') loadProducts(false);
  if (tabName === 'insight') loadHistory();
  if (tabName === 'manage') {
    renderManageDonut();
    loadAdminData();
  }
}

window.switchTab = switchTab;

document.querySelectorAll('.rail-item, .bnav-item').forEach((btn) => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

async function doSignOut() {
  await apiFetch('/api/auth/logout', { method: 'POST', body: '{}' });
  window.location.href = '/login';
}
document.getElementById('btn-logout')?.addEventListener('click', doSignOut);
document.getElementById('btn-logout-mobile')?.addEventListener('click', doSignOut);

// ================= SIM PICKER =================

function openSimPicker() {
  const list = document.getElementById('sim-picker-list');
  if (!state.sims.length) {
    list.innerHTML = '<div class="muted small">No SIMs connected yet. Add one in Manage.</div>';
  } else {
    list.innerHTML = state.sims
      .map((s) => {
        const badge = s.connected ? (s.is_active ? 'Active' : 'Connected') : s.session_status;
        const border = s.msisdn === state.selectedMsisdn ? 'style="border-color:var(--blue)"' : '';
        return `
          <div class="pack-row-item" ${border}>
            <div class="pack-item-top">
              <span>${esc(s.local_msisdn)}</span>
              <span class="soft-pill">${esc(badge)}</span>
            </div>
            <div class="action-row" style="justify-content:space-between;">
              <span class="muted small">${fmtNum(s.current_coins)} coins · ${s.streak_days || 0}d streak</span>
              ${s.connected ? `<button class="btn btn-primary btn-sm" onclick="selectSimFromModal('${esc(s.msisdn)}')">Select</button>` : ''}
            </div>
          </div>`;
      })
      .join('');
  }
  document.getElementById('sim-picker-modal').classList.remove('hidden');
}

async function onSelectedSimChanged(msisdn) {
  setSelectedSim(msisdn);
  state.products = null;
  await loadSimDashboard(false);
  if (state.activeTab === 'offers') loadProducts(false);
  if (state.activeTab === 'insight') loadHistory();
}

window.selectSimFromModal = async (msisdn) => {
  document.getElementById('sim-picker-modal').classList.add('hidden');
  await onSelectedSimChanged(msisdn);
};

document.getElementById('btn-open-sim-picker').addEventListener('click', openSimPicker);
document.getElementById('btn-manage-sim-pick').addEventListener('click', openSimPicker);
document.getElementById('sim-picker-close').addEventListener('click', () => {
  document.getElementById('sim-picker-modal').classList.add('hidden');
});

// ================= OVERVIEW & HOME =================

async function loadOverview(forceSync = false) {
  const q = state.selectedMsisdn ? `?msisdn=${encodeURIComponent(state.selectedMsisdn)}` : '';
  const { ok, data } = await apiFetch(`/api/overview${q}`);
  if (!ok || !data.ok) return;

  state.fleet = data.fleet;
  state.sims = data.sims || [];

  document.getElementById('mini-active-sims').textContent = `${data.fleet.active_sims} / ${data.fleet.total_sims}`;
  document.getElementById('mini-fleet-coins').textContent = fmtNum(data.fleet.fleet_coins);
  document.getElementById('mini-autoclaim').textContent = (data.fleet.auto_claim_enabled === '1') ? data.fleet.auto_claim_time : 'Disabled';
  document.getElementById('rail-sub').textContent = `${data.fleet.active_sims} Active SIMs`;

  if (state.sims.length) {
    const existingSelected = state.sims.find((s) => s.msisdn === state.selectedMsisdn);
    const hasConnected = state.sims.some((s) => s.connected);
    if (existingSelected && (existingSelected.connected || !hasConnected)) {
      setSelectedSim(existingSelected.msisdn);
    } else if (data.selected_sim && state.sims.some((s) => s.msisdn === data.selected_sim.msisdn)) {
      setSelectedSim(data.selected_sim.msisdn);
    } else if (state.sims[0]) {
      setSelectedSim(state.sims[0].msisdn);
    }
  }

  renderSimsTable();
  await loadSimDashboard(forceSync);
}

function renderBalanceText() {
  const el = document.getElementById('kpi-balance');
  if (!state.summary) return;
  const amt = state.summary.balance.amount || 0;
  el.textContent = state.balanceHidden ? '৳ •••••' : `৳ ${fmtNum(amt, 2)}`;
}

document.getElementById('btn-toggle-balance').addEventListener('click', () => {
  state.balanceHidden = !state.balanceHidden;
  renderBalanceText();
});

async function loadSimDashboard(forceSync = false) {
  const noBanner = document.getElementById('no-sim-banner');
  const body = document.getElementById('home-dashboard-body');
  const selected = state.sims.find((s) => s.msisdn === state.selectedMsisdn);

  if (!selected || !selected.connected) {
    noBanner.classList.remove('hidden');
    body.classList.add('hidden');
    document.getElementById('hdr-name').textContent = 'there';
    document.getElementById('hdr-msisdn').textContent = 'No active SIM';
    return;
  }

  noBanner.classList.add('hidden');
  body.classList.remove('hidden');

  const { ok, data } = await apiFetch(
    `/api/sim/dashboard?msisdn=${encodeURIComponent(state.selectedMsisdn)}&force_sync=${forceSync ? '1' : '0'}`
  );
  if (!ok || !data.ok) {
    toast(data.error || 'Failed to load SIM balance', 'err');
    if (data.auth_expired) await loadOverview(false);
    return;
  }

  const { summary, sim, roaming_status } = data;
  state.summary = summary;
  const b = summary.balance;
  const p = summary.profile;
  const l = summary.loyalty;

  const displayName = p.name || sim.owner_name || 'Ryze User';
  const initials = displayName
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join('') || 'RZ';

  document.getElementById('hdr-avatar').textContent = initials;
  document.getElementById('hdr-name').textContent = displayName.split(' ')[0];
  document.getElementById('hdr-msisdn').textContent = sim.local_msisdn;
  document.getElementById('hdr-sim-badge').textContent = sim.is_active ? 'Active SIM' : 'Linked SIM';

  const rawPkg = String(p.package_name || '').trim();
  const pkgName = rawPkg && !/^\d+$/.test(rawPkg) ? rawPkg : 'Ryze Prepaid';

  renderBalanceText();
  document.getElementById('kpi-coins').textContent = `${fmtNum(l.available_point, 0)} Coins`;
  document.getElementById('kpi-balance-sub').textContent = b.expiry
    ? `Valid till ${formatBstDateTime(b.expiry)}${b.loan_amount > 0 ? ` · Loan ৳${fmtNum(b.loan_amount, 2)}` : ''}`
    : pkgName;

  const remMb = Number(b.remaining_internet || 0);
  const totMb = Number(b.total_internet || 0);
  const fmtInt = (val) => (val >= 1024 ? `${fmtNum(val / 1024, 1)} GB` : `${fmtNum(val, 0)} MB`);
  document.getElementById('kpi-internet').textContent = `${fmtInt(remMb)} Available`;
  document.getElementById('kpi-internet-sub').textContent = totMb > 0 ? `/ ${fmtInt(totMb)}` : 'Remaining';
  const intPct = totMb > 0 ? Math.min(100, Math.round((remMb / totMb) * 100)) : (remMb > 0 ? 100 : 0);
  document.getElementById('prog-internet').style.width = `${intPct}%`;
  document.getElementById('kpi-tier-line').textContent = `${l.slab || 'Silver'} Tier · ${sim.streak_days || 0}d streak`;

  document.getElementById('kpi-internet-exp').textContent = _packExpiryLabel(summary.active_packs?.internet, b.expiry);

  const remMin = Number(b.remaining_minute || 0);
  const totMin = Number(b.total_minute || 0);
  document.getElementById('kpi-minutes').textContent = fmtNum(remMin, 0);
  document.getElementById('kpi-minutes-sub').textContent = totMin > 0 ? `/ ${fmtNum(totMin, 0)} Mins` : 'Minutes';
  document.getElementById('prog-minutes').style.width = `${totMin > 0 ? Math.min(100, Math.round((remMin / totMin) * 100)) : (remMin > 0 ? 100 : 0)}%`;
  document.getElementById('kpi-minutes-exp').textContent = _packExpiryLabel(summary.active_packs?.minute, b.expiry);

  const remSms = Number(b.remaining_sms || 0);
  const totSms = Number(b.total_sms || 0);
  document.getElementById('kpi-sms').textContent = fmtNum(remSms, 0);
  document.getElementById('kpi-sms-sub').textContent = totSms > 0 ? `/ ${fmtNum(totSms, 0)} SMS` : 'Messages';
  document.getElementById('prog-sms').style.width = `${totSms > 0 ? Math.min(100, Math.round((remSms / totSms) * 100)) : (remSms > 0 ? 100 : 0)}%`;
  document.getElementById('kpi-sms-exp').textContent = _packExpiryLabel(summary.active_packs?.sms, b.expiry);

  document.getElementById('store-coin-pill').textContent = `${fmtNum(l.available_point, 0)} Coins`;
  document.getElementById('store-bal-pill').textContent = `৳ ${fmtNum(b.amount, 2)}`;

  document.getElementById('manage-plan-name').textContent = sim.local_msisdn ? `${pkgName} · ${sim.local_msisdn}` : pkgName;
  document.getElementById('manage-plan-exp').textContent = `Active until: ${b.expiry ? formatBstDateTime(b.expiry) : 'N/A'}`;
  document.getElementById('manage-roaming-txt').textContent = `Roaming: ${roaming_status}`;

  renderManageDonut();
  renderManageActivePacks();
  renderHomeActivePacks();
}

function _packExpiryLabel(packList, fallbackExpiry) {
  const firstExp = (packList || []).map((pk) => pk?.expiry).find(Boolean);
  const exp = firstExp || fallbackExpiry;
  return exp ? `Valid till ${formatBstDateTime(exp)}` : 'No active validity';
}

function renderHomeActivePacks() {
  const el = document.getElementById('home-active-packs');
  if (!el) return;
  const packs = state.summary?.active_packs;
  if (!packs) {
    el.innerHTML = '';
    return;
  }
  const all = [
    ...(packs.internet || []).map((x) => ({ ...x, _cat: 'Internet', _u: x.unit || 'MB' })),
    ...(packs.minute || []).map((x) => ({ ...x, _cat: 'Voice', _u: x.unit || 'Mins' })),
    ...(packs.sms || []).map((x) => ({ ...x, _cat: 'SMS', _u: x.unit || 'SMS' })),
  ];
  if (!all.length) {
    el.innerHTML = '<div class="clean-card muted small">No active packages currently running.</div>';
    return;
  }
  el.innerHTML = all
    .map((pk) => {
      const rem = Number(pk.remaining ?? 0);
      const tot = Number(pk.total ?? 0);
      const pct = tot > 0 ? Math.min(100, Math.round((rem / tot) * 100)) : 100;
      const expText = pk.expiry ? formatBstDateTime(pk.expiry) : 'N/A';
      return `
        <div class="clean-card">
          <div class="pack-item-top">
            <span>${esc(pk.product_name || pk.product_code || pk._cat + ' Pack')}</span>
            <span class="soft-pill">${esc(pk._cat)}</span>
          </div>
          <div class="usage-metric-line compact" style="margin-bottom:6px;">
            <strong>${fmtNum(rem, rem % 1 ? 1 : 0)} ${esc(pk._u)}</strong>
            ${tot > 0 ? `<span class="muted small">/ ${fmtNum(tot, tot % 1 ? 1 : 0)} ${esc(pk._u)}</span>` : ''}
          </div>
          <div class="thin-progress"><div class="thin-progress-fill" style="width:${pct}%"></div></div>
          <div class="muted small" style="margin-top:8px;">Valid till ${esc(expText)}</div>
        </div>`;
    })
    .join('');
}

document.getElementById('btn-force-sync').addEventListener('click', async () => {
  toast('Syncing live balance...');
  await loadOverview(true);
});

document.getElementById('btn-quick-claim-pill').addEventListener('click', async () => {
  if (!state.selectedMsisdn) return toast('Select an active SIM first', 'err');
  const btn = document.getElementById('btn-quick-claim-pill');
  btn.disabled = true;
  btn.textContent = 'Claiming...';
  try {
    const { ok, data } = await apiFetch('/api/claim/daily', {
      method: 'POST',
      body: JSON.stringify({ msisdn: state.selectedMsisdn }),
    });
    const box = document.getElementById('claim-result-box');
    box.classList.remove('hidden');
    if (ok && data.ok) {
      if (data.already_claimed) {
        box.innerHTML = `<strong>Already Claimed Today:</strong> ${esc(data.message)}`;
      } else {
        const logsHtml = (data.logs || []).map((l) => `<li>${esc(l)}</li>`).join('');
        box.innerHTML = `<strong>Claimed +${fmtNum(data.gained)} Coins!</strong> (Balance: ${fmtNum(data.current_coins)} · Streak: ${data.streak_days}d)<ul>${logsHtml}</ul>`;
        toast(`Claimed +${fmtNum(data.gained)} coins!`);
      }
      await loadOverview(false);
    } else {
      box.innerHTML = `<div class="alert alert-error">${esc(data.error || 'Claim failed')}</div>`;
      toast(data.error || 'Claim failed', 'err');
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '+ Claim Daily';
  }
});

document.getElementById('qs-free-data').addEventListener('click', async () => {
  if (!state.selectedMsisdn) return toast('Select an active SIM first', 'err');
  const { ok, data } = await apiFetch('/api/claim/free-data', {
    method: 'POST',
    body: JSON.stringify({ msisdn: state.selectedMsisdn }),
  });
  toast(data.message || (ok ? 'Free data requested!' : 'Not eligible'), ok ? 'info' : 'err');
  if (ok) await loadSimDashboard(true);
});

// ================= MANAGE: SVG DONUT GAUGE & ACTIVE PACKS =================

document.querySelectorAll('#manage-ring-tabs .seg-tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#manage-ring-tabs .seg-tab').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    state.activeRing = btn.dataset.ring;
    renderManageDonut();
  });
});

function renderManageDonut() {
  const wrap = document.getElementById('manage-donut-wrap');
  const b = state.summary?.balance;
  if (!b) {
    wrap.innerHTML = '<div class="muted small">Select an active SIM to view quota ring.</div>';
    return;
  }

  let rem = 0;
  let tot = 0;
  let unit = 'MB';
  if (state.activeRing === 'internet') {
    rem = Number(b.remaining_internet || 0);
    tot = Number(b.total_internet || 0);
    if (rem >= 1024 || tot >= 1024) {
      rem = Number((rem / 1024).toFixed(1));
      tot = Number((tot / 1024).toFixed(1));
      unit = 'GB';
    }
  } else if (state.activeRing === 'minute') {
    rem = Number(b.remaining_minute || 0);
    tot = Number(b.total_minute || 0);
    unit = 'Mins';
  } else {
    rem = Number(b.remaining_sms || 0);
    tot = Number(b.total_sms || 0);
    unit = 'SMS';
  }

  const ratio = tot > 0 ? Math.min(1, Math.max(0, rem / tot)) : (rem > 0 ? 1 : 0);
  const r = 74;
  const c = 2 * Math.PI * r;
  const dash = (ratio * c).toFixed(1);

  // Inner tick dots like the screenshot
  const dots = Array.from({ length: 18 }, (_, i) => {
    const angle = (i / 18) * Math.PI * 2;
    const dx = 100 + Math.cos(angle) * 53;
    const dy = 100 + Math.sin(angle) * 53;
    return `<circle cx="${dx.toFixed(1)}" cy="${dy.toFixed(1)}" r="1.5" fill="var(--blue)" opacity="0.45"/>`;
  }).join('');

  wrap.innerHTML = `
    <svg width="210" height="210" viewBox="0 0 200 200">
      <circle cx="100" cy="100" r="${r}" fill="none" stroke="var(--surface-3)" stroke-width="18"/>
      <circle cx="100" cy="100" r="${r}" fill="none" stroke="var(--blue)" stroke-width="18"
        stroke-dasharray="${dash} ${c.toFixed(1)}" stroke-linecap="round"
        transform="rotate(-90 100 100)"/>
      <circle cx="100" cy="100" r="59" fill="var(--surface)" stroke="var(--border)" stroke-width="1"/>
      ${dots}
      <text x="100" y="98" text-anchor="middle" fill="var(--text)" font-size="24" font-weight="800">${fmtNum(rem, rem % 1 ? 1 : 0)} <tspan font-size="12" font-weight="600">${esc(unit)}</tspan></text>
      <text x="100" y="118" text-anchor="middle" fill="var(--muted)" font-size="12" font-weight="600">${tot > 0 ? `/ ${fmtNum(tot, tot % 1 ? 1 : 0)} ${esc(unit)}` : 'Remaining'}</text>
    </svg>`;
}

function renderManageActivePacks() {
  const el = document.getElementById('manage-active-packs');
  const packs = state.summary?.active_packs;
  if (!packs) {
    el.innerHTML = '<div class="muted small">No active packs loaded.</div>';
    return;
  }
  const all = [
    ...(packs.internet || []).map((x) => ({ ...x, _u: x.unit || 'MB' })),
    ...(packs.minute || []).map((x) => ({ ...x, _u: x.unit || 'Mins' })),
    ...(packs.sms || []).map((x) => ({ ...x, _u: x.unit || 'SMS' })),
  ];
  if (!all.length) {
    el.innerHTML = '<div class="muted small">No active packs currently running.</div>';
    return;
  }
  el.innerHTML = all
    .map((pk) => {
      const rem = Number(pk.remaining ?? 0);
      const tot = Number(pk.total ?? 0);
      const pct = tot > 0 ? Math.min(100, Math.round((rem / tot) * 100)) : 100;
      return `
        <div class="pack-row-item">
          <div class="pack-item-top">
            <span>${esc(pk.product_name || pk.product_code || 'Active Pack')}</span>
            <span class="muted small">${fmtNum(rem, rem % 1 ? 1 : 0)}${tot > 0 ? ` / ${fmtNum(tot, tot % 1 ? 1 : 0)}` : ''} ${esc(pk._u)}</span>
          </div>
          <div class="thin-progress"><div class="thin-progress-fill" style="width:${pct}%"></div></div>
          <div class="muted small" style="margin-top:6px;">Valid till ${esc(pk.expiry ? formatBstDateTime(pk.expiry) : 'N/A')}</div>
        </div>`;
    })
    .join('');
}

// ================= OFFERS & STORE =================

async function loadProducts(forceSync = false) {
  if (!forceSync && state.products) {
    renderStoreCategories();
    renderOffersGrid();
    return;
  }
  if (!forceSync && state.productsPromise) {
    await state.productsPromise;
    renderStoreCategories();
    renderOffersGrid();
    return;
  }

  const grid = document.getElementById('offers-list-grid');
  if (grid && !state.products) {
    grid.innerHTML = '<div class="clean-card muted small">Loading offers...</div>';
  }

  const q = new URLSearchParams();
  if (state.selectedMsisdn) q.set('msisdn', state.selectedMsisdn);
  if (forceSync) q.set('force_sync', '1');

  state.productsPromise = (async () => {
    try {
      const { ok, data } = await apiFetch(`/api/products?${q.toString()}`);
      if (ok && data.ok) {
        state.products = data;
      }
    } finally {
      state.productsPromise = null;
    }
  })();

  await state.productsPromise;
  if (state.products) {
    renderStoreCategories();
    renderOffersGrid();
  } else if (grid) {
    grid.innerHTML = '<div class="clean-card muted small">Could not load offers. Tap Refresh to retry.</div>';
  }
}

function renderStoreCategories() {
  const cats = Object.keys(state.products?.categories || {}).filter((c) => c !== 'loyalty');
  const all = ['all', 'loyalty', ...cats];
  const labels = {
    all: 'All',
    loyalty: 'Coin Store',
    internet: 'Internet',
    bundle: 'Bundles',
    add_ons: 'Add-Ons',
    entertainment: 'Entertainment',
    sms: 'SMS',
    roaming: 'Roaming',
    others: 'Others',
  };
  document.getElementById('store-cat-pills').innerHTML = all
    .map(
      (c) =>
        `<button class="cat-pill ${state.activeStoreCategory === c ? 'active' : ''}" onclick="setStoreCategory('${esc(c)}')">${esc(labels[c] || c)}</button>`
    )
    .join('');
}

window.setStoreCategory = (cat) => {
  state.activeStoreCategory = cat;
  renderStoreCategories();
  renderOffersGrid();
};

document.querySelectorAll('#store-validity-pills .sub-pill').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#store-validity-pills .sub-pill').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    state.activeValidity = btn.dataset.val;
    renderOffersGrid();
  });
});

function getMergedCoinPacks() {
  const packs = (state.products?.quick_coin_packs || []).map((p) => ({
    ...p,
    _isCoin: true,
    _tag: 'Coin Exchange',
  }));
  const seen = new Set(packs.map((p) => p.product_code));
  (state.products?.categories?.loyalty || []).forEach((p) => {
    if (!seen.has(p.product_code)) {
      packs.push({ ...p, price: p.points || p.price || 0, _isCoin: true, _tag: 'Coin Offer' });
    }
  });
  return packs;
}

function renderOffersGrid() {
  const grid = document.getElementById('offers-list-grid');
  const cats = state.products?.categories || {};
  const search = document.getElementById('store-search').value.trim().toLowerCase();

  let list = [];
  if (state.activeStoreCategory === 'loyalty' || state.activeValidity === 'coins') {
    list = getMergedCoinPacks();
  } else if (state.activeStoreCategory === 'all') {
    list = [...getMergedCoinPacks()];
    Object.entries(cats).forEach(([k, arr]) => {
      if (k !== 'loyalty' && Array.isArray(arr)) {
        arr.forEach((item) => list.push({ ...item, _cat: k, _isCoin: false, _tag: item.tag || k.replace('_', ' ') }));
      }
    });
  } else {
    list = (cats[state.activeStoreCategory] || []).map((item) => ({
      ...item,
      _cat: state.activeStoreCategory,
      _isCoin: false,
      _tag: item.tag || state.activeStoreCategory,
    }));
  }

  if (state.activeValidity !== 'all' && state.activeValidity !== 'coins') {
    list = list.filter((p) => String(p.validity || p.validity_days || '').includes(state.activeValidity));
  }
  if (search) {
    list = list.filter((p) => `${p.name || ''} ${p.product_code || ''} ${p.description || ''}`.toLowerCase().includes(search));
  }
  if (!list.length) {
    grid.innerHTML = '<div class="clean-card muted small">No matching offers found.</div>';
    return;
  }

  grid.innerHTML = list
    .slice(0, 80)
    .map((pk) => {
      const specs = [];
      if (pk.internet) specs.push(pk.internet >= 1024 ? `${(pk.internet / 1024).toFixed(1)} GB` : `${pk.internet} MB`);
      if (pk.minutes) specs.push(`${pk.minutes} Min`);
      if (pk.sms) specs.push(`${pk.sms} SMS`);
      const valText = pk.validity
        ? (String(pk.validity).toLowerCase().includes('day') ? pk.validity : `${pk.validity} ${pk.validity_unit || 'Days'}`)
        : (pk.description || 'Instant activation');

      if (pk._isCoin) {
        const coinLabel = pk.price >= 1000 ? `${fmtNum(pk.price / 1000, 0)}K` : fmtNum(pk.price);
        return `
          <div class="offer-item-card">
            <div>
              <span class="offer-tag-chip">${esc(pk._tag)}</span>
              <h4 class="offer-title">${esc(pk.name || pk.size)}</h4>
              <div class="muted small">${esc(valText)} · ${esc(pk.product_code)}</div>
            </div>
            <button class="offer-price-btn coin" onclick='buyWithCoin(${JSON.stringify({
              id: pk.id,
              product_code: pk.product_code,
              price: pk.price,
              name: pk.name || pk.size || pk.product_code,
            })})'>${esc(coinLabel)} Coins</button>
          </div>`;
      }

      return `
        <div class="offer-item-card">
          <div>
            <span class="offer-tag-chip">${esc(pk._tag)}</span>
            <h4 class="offer-title">${esc(pk.name || pk.product_code)}</h4>
            <div class="muted small">${esc(specs.join(' · ') || valText)} · ${esc(valText)}</div>
          </div>
          <button class="offer-price-btn" onclick='buyWithBalance(${JSON.stringify({
            id: pk.id,
            product_code: pk.product_code,
            price: pk.price,
            product_owner: pk.product_owner || 'CORE',
            recharge_product_code: pk.recharge_product_code || null,
            payment_product_code: pk.payment_product_code || null,
            name: pk.name || pk.product_code,
          })})'>৳${fmtNum(pk.price || 0, 0)}</button>
        </div>`;
    })
    .join('');
}

document.getElementById('store-search').addEventListener('input', renderOffersGrid);
document.getElementById('btn-offers-refresh').addEventListener('click', () => loadProducts(true));

window.buyWithCoin = (pk) => {
  if (!state.selectedMsisdn) return toast('Select an active SIM first', 'err');
  openConfirm('Redeem with Coins', `Activate "${pk.name}" on ${state.selectedMsisdn} for ${fmtNum(pk.price)} Ryze Coins?`, async () => {
    const { ok, data } = await apiFetch('/api/purchase/coin', {
      method: 'POST',
      body: JSON.stringify({ msisdn: state.selectedMsisdn, id: pk.id, product_code: pk.product_code, price: pk.price }),
    });
    toast(data.message || data.error || 'Done', ok ? 'info' : 'err');
    if (ok) await loadOverview(true);
  });
};

window.buyWithBalance = (pk) => {
  if (!state.selectedMsisdn) return toast('Select an active SIM first', 'err');
  openConfirm('Purchase Pack', `Buy "${pk.name}" on ${state.selectedMsisdn} for ৳${fmtNum(pk.price, 2)}?`, async () => {
    const { ok, data } = await apiFetch('/api/purchase/balance', {
      method: 'POST',
      body: JSON.stringify({ msisdn: state.selectedMsisdn, ...pk }),
    });
    toast(data.message || data.error || 'Done', ok ? 'info' : 'err');
    if (ok) await loadOverview(true);
  });
};

// ================= INSIGHT ACTIVITY & HISTORY =================

function initHistoryDates() {
  const now = new Date();
  const weekAgo = new Date(now.getTime() - 7 * 86400 * 1000);
  const pNow = getBstParts(now);
  const pAgo = getBstParts(weekAgo);
  document.getElementById('hist-to').value = `${pNow.year}-${pNow.month}-${pNow.day}`;
  document.getElementById('hist-from').value = `${pAgo.year}-${pAgo.month}-${pAgo.day}`;
  document.getElementById('hist-month').value = Number(pNow.month);
  document.getElementById('hist-year').value = Number(pNow.year);
}
initHistoryDates();

document.querySelectorAll('#hist-kind-pills .cat-pill').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('#hist-kind-pills .cat-pill').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    state.historyKind = btn.dataset.kind;
    const isCoin = state.historyKind === 'loyalty-points';
    document.getElementById('hist-date-controls').classList.toggle('hidden', isCoin);
    document.getElementById('hist-month-controls').classList.toggle('hidden', !isCoin);
    loadHistory();
  });
});

document.getElementById('btn-load-history').addEventListener('click', loadHistory);
document.getElementById('btn-apply-history')?.addEventListener('click', loadHistory);

function _durationToSeconds(val, unit) {
  const num = Number(val || 0);
  if (Number.isNaN(num) || num < 0) return 0;
  const u = String(unit || '').trim().toLowerCase();
  if (u.startsWith('min')) return Math.round(num * 60);
  if (u.startsWith('hr') || u.startsWith('hour')) return Math.round(num * 3600);
  return Math.round(num);
}

function formatDurationMMSS(val, unit) {
  const totalSec = _durationToSeconds(val, unit);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

function renderDirectionIcon(isOutgoing, small = false) {
  const sizeCls = small ? ' sm' : '';
  const icoSize = small ? 13 : 15;
  if (isOutgoing === true) {
    return `<span class="dir-badge out${sizeCls}" title="Outgoing" aria-label="Outgoing"><svg width="${icoSize}" height="${icoSize}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 2 22 2 22 8"/><line x1="22" y1="2" x2="14" y2="10"/><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.127.96.361 1.903.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.907.339 1.85.573 2.81.7A2 2 0 0 1 22 16.92z"/></svg></span>`;
  }
  if (isOutgoing === false) {
    return `<span class="dir-badge in${sizeCls}" title="Incoming" aria-label="Incoming"><svg width="${icoSize}" height="${icoSize}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 2 16 8 22 8"/><line x1="22" y1="2" x2="16" y2="8"/><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.127.96.361 1.903.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.907.339 1.85.573 2.81.7A2 2 0 0 1 22 16.92z"/></svg></span>`;
  }
  return `<span class="soft-icon-box sm"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg></span>`;
}

function renderInsightSummary(items, kind) {
  const titles = {
    internet: 'Internet Sessions',
    calls: 'Call Logs',
    sms: 'SMS Logs',
    recharges: 'Recharge History',
    'loyalty-points': 'Coin Transactions',
  };
  document.getElementById('insight-list-title').textContent = titles[kind] || 'Activity';
  document.getElementById('insight-count-pill').textContent = `${items.length} items`;

  let m1Label = 'Total Usage';
  let m1Val = '0';
  let m1Sub = 'Selected period';
  let m2Label = 'Total Cost';
  let m2Val = '৳ 0.00';
  let m2Sub = 'Charged';

  if (kind === 'internet') {
    const totalMb = items.reduce((s, r) => s + Number(r.usage || 0), 0);
    const totalCost = items.reduce((s, r) => s + Number(r.cost || 0), 0);
    m1Label = 'Data Used';
    m1Val = totalMb >= 1024 ? `${fmtNum(totalMb / 1024, 2)} GB` : `${fmtNum(totalMb, 1)} MB`;
    m2Val = `৳ ${fmtNum(totalCost, 2)}`;
  } else if (kind === 'calls') {
    const totalSec = items.reduce((s, r) => s + _durationToSeconds(r.duration, r.duration_unit), 0);
    const totalCost = items.reduce((s, r) => s + Number(r.cost || 0), 0);
    m1Label = 'Call Duration';
    m1Val = formatDurationMMSS(totalSec, 'sec');
    m1Sub = 'mm:ss total';
    m2Val = `৳ ${fmtNum(totalCost, 2)}`;
  } else if (kind === 'sms') {
    const totalSms = items.reduce((s, r) => s + Number(r.usage ?? 1), 0);
    const totalCost = items.reduce((s, r) => s + Number(r.cost || 0), 0);
    m1Label = 'SMS Sent';
    m1Val = `${fmtNum(totalSms, 0)}`;
    m2Val = `৳ ${fmtNum(totalCost, 2)}`;
  } else if (kind === 'recharges') {
    const totalAmt = items.reduce((s, r) => s + Number(r.amount || 0), 0);
    m1Label = 'Total Recharged';
    m1Val = `৳ ${fmtNum(totalAmt, 2)}`;
    m2Label = 'Average';
    m2Val = items.length ? `৳ ${fmtNum(totalAmt / items.length, 2)}` : '৳ 0.00';
    m2Sub = 'Per recharge';
  } else if (kind === 'loyalty-points') {
    const earned = items.filter((r) => r.is_earned !== false).reduce((s, r) => s + Number(r.points || 0), 0);
    const spent = items.filter((r) => r.is_earned === false).reduce((s, r) => s + Number(r.points || 0), 0);
    m1Label = 'Coins Earned';
    m1Val = `+${fmtNum(earned, 0)}`;
    m1Sub = 'In selected month';
    m2Label = 'Coins Used';
    m2Val = fmtNum(spent, 0);
    m2Sub = 'Redeemed';
  }

  document.getElementById('insight-m1-label').textContent = m1Label;
  document.getElementById('insight-m1-val').textContent = m1Val;
  document.getElementById('insight-m1-sub').textContent = m1Sub;
  document.getElementById('insight-m2-label').textContent = m2Label;
  document.getElementById('insight-m2-val').textContent = m2Val;
  document.getElementById('insight-m2-sub').textContent = m2Sub;
  document.getElementById('insight-m3-label').textContent = 'Records';
  document.getElementById('insight-m3-val').textContent = fmtNum(items.length, 0);
  document.getElementById('insight-m3-sub').textContent = items.length === 1 ? 'Entry' : 'Entries';
}

function formatHistoryRowCard(row, kind) {
  let title = 'Activity';
  let sub = '';
  let primary = '';
  let secondary = '';

  if (kind === 'internet') {
    const mb = Number(row.usage || 0);
    title = mb >= 1024 ? `${fmtNum(mb / 1024, 2)} GB Session` : `${fmtNum(mb, 1)} MB Session`;
    sub = formatBstDateTime(row.start_at || row.end_at || '');
    primary = mb >= 1024 ? `${fmtNum(mb / 1024, 2)} GB` : `${fmtNum(mb, 1)} MB`;
    secondary = `৳${fmtNum(row.cost || 0, 2)}`;
  } else if (kind === 'calls') {
    title = row.msisdn || 'Call';
    sub = formatBstDateTime(row.date || '');
    primary = formatDurationMMSS(row.duration, row.duration_unit);
    secondary = `৳${fmtNum(row.cost || 0, 2)}`;
  } else if (kind === 'sms') {
    title = row.msisdn || 'SMS';
    sub = formatBstDateTime(row.date || '');
    primary = `${fmtNum(row.usage ?? 1, 0)} SMS`;
    secondary = `৳${fmtNum(row.cost || 0, 2)}`;
  } else if (kind === 'recharges') {
    title = row.msisdn ? `Recharge · ${row.msisdn}` : 'Account Recharge';
    sub = formatBstDateTime(row.date || '');
    primary = `+৳${fmtNum(row.amount || 0, 2)}`;
    secondary = 'Credited';
  } else {
    title = row.title || 'Coin Activity';
    sub = formatBstDateTime(row.created_at || '');
    const sign = row.is_earned === false ? '-' : '+';
    primary = `${sign}${fmtNum(row.points || 0, 0)}`;
    secondary = row.expire_at ? `Exp ${formatBstDateTime(row.expire_at)}` : 'Coins';
  }

  const iconHtml = (kind === 'calls' || kind === 'sms')
    ? renderDirectionIcon(row.is_outgoing, false)
    : `<div class="soft-icon-box sm"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg></div>`;

  return `
    <div class="activity-row-card">
      <div class="activity-row-left">
        ${iconHtml}
        <div style="min-width:0;">
          <div class="activity-row-title">${esc(title)}</div>
          <div class="muted small">${esc(sub || '—')}</div>
        </div>
      </div>
      <div class="activity-row-right">
        <div class="activity-row-amt">${esc(primary)}</div>
        <div class="muted small">${esc(secondary)}</div>
      </div>
    </div>`;
}

async function loadHistory() {
  const wrap = document.getElementById('history-table-wrap');
  if (!state.selectedMsisdn) {
    wrap.innerHTML = '<div class="muted small">Select an active SIM first.</div>';
    return;
  }
  wrap.innerHTML = '<div class="muted small">Loading records...</div>';
  const q = new URLSearchParams({
    msisdn: state.selectedMsisdn,
    from: document.getElementById('hist-from').value,
    to: document.getElementById('hist-to').value,
    month: document.getElementById('hist-month').value,
    year: document.getElementById('hist-year').value,
  });
  const { ok, data } = await apiFetch(`/api/history/${state.historyKind}?${q.toString()}`);
  if (!ok || !data.ok) {
    renderInsightSummary([], state.historyKind);
    wrap.innerHTML = `<div class="alert alert-error">${esc(data.error || 'Failed to load history')}</div>`;
    return;
  }
  const items = data.items || [];
  renderInsightSummary(items, state.historyKind);
  if (!items.length) {
    wrap.innerHTML = '<div class="muted small">No records found for this period.</div>';
    return;
  }

  const dateCols = new Set(['date', 'start_at', 'end_at', 'created_at', 'expire_at', 'expiry']);
  const skipCols = state.historyKind === 'calls' ? new Set(['duration_unit']) : new Set();
  const cols = Object.keys(items[0])
    .filter((k) => typeof items[0][k] !== 'object' && !skipCols.has(k))
    .slice(0, 7);
  const head = cols
    .map((c) => `<th>${esc(c === 'is_outgoing' ? 'type' : c.replace(/_/g, ' '))}</th>`)
    .join('');
  const body = items
    .slice(0, 80)
    .map((row) => {
      const tds = cols
        .map((c) => {
          if (c === 'is_outgoing') {
            return `<td>${renderDirectionIcon(row[c], true)}</td>`;
          }
          if (state.historyKind === 'calls' && c === 'duration') {
            return `<td>${esc(formatDurationMMSS(row.duration, row.duration_unit))}</td>`;
          }
          return `<td>${esc(dateCols.has(c) ? formatBstDateTime(row[c]) : row[c])}</td>`;
        })
        .join('');
      return `<tr>${tds}</tr>`;
    })
    .join('');

  const mobileCards = items.slice(0, 80).map((r) => formatHistoryRowCard(r, state.historyKind)).join('');
  wrap.innerHTML = `
    <div class="activity-feed-mobile">${mobileCards}</div>
    <div class="table-wrap activity-feed-desktop"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

// ================= MANAGE: SIM FLEET & ADMIN =================

function renderSimsTable() {
  const wrap = document.getElementById('sims-table-wrap');
  if (!state.sims.length) {
    wrap.innerHTML = '<div class="muted small">No SIMs stored in MongoDB yet.</div>';
    return;
  }
  wrap.innerHTML = state.sims
    .map((s) => {
      const badge = s.connected ? (s.is_active ? 'Active' : 'Connected') : s.session_status;
      return `
        <div class="pack-row-item">
          <div class="pack-item-top">
            <span>${esc(s.local_msisdn)}</span>
            <span class="soft-pill">${esc(badge)}</span>
          </div>
          <div class="muted small" style="margin-bottom:8px;">${fmtNum(s.current_coins)} coins · ${s.streak_days || 0}d streak · ${esc(s.last_auto_claim || '—')}</div>
          <div class="action-row">
            ${s.connected && !s.is_active ? `<button class="btn btn-primary btn-sm" onclick="simAction('switch','${esc(s.msisdn)}')">Activate</button>` : ''}
            ${s.connected ? `<button class="btn btn-soft btn-sm" onclick="simAction('refresh','${esc(s.msisdn)}')">Refresh</button>` : ''}
            ${s.connected ? `<button class="btn btn-ghost btn-sm" onclick="simAction('logout','${esc(s.msisdn)}')">Logout</button>` : ''}
            <button class="btn btn-danger btn-sm" onclick="simAction('delete','${esc(s.msisdn)}')">Delete</button>
          </div>
        </div>`;
    })
    .join('');
}

window.simAction = async (action, msisdn) => {
  if (action === 'delete') {
    openConfirm('Delete SIM', `Remove ${msisdn} from MongoDB?`, async () => {
      const { ok, data } = await apiFetch(`/api/sims/${encodeURIComponent(msisdn)}`, { method: 'DELETE' });
      toast(ok ? 'SIM removed' : (data.error || 'Delete failed'), ok ? 'info' : 'err');
      await loadOverview(false);
    });
    return;
  }
  if (action === 'logout') {
    openConfirm('Logout SIM', `Disconnect ${msisdn} on Ryze servers?`, async () => {
      const { ok, data } = await apiFetch('/api/sims/logout', { method: 'POST', body: JSON.stringify({ msisdn }) });
      toast(ok ? 'SIM logged out' : (data.error || 'Logout failed'), ok ? 'info' : 'err');
      await loadOverview(false);
    });
    return;
  }
  const ep = action === 'switch' ? '/api/sims/switch' : '/api/sims/refresh';
  const { ok, data } = await apiFetch(ep, { method: 'POST', body: JSON.stringify({ msisdn }) });
  if (ok) setSelectedSim(msisdn);
  toast(ok ? (data.message || 'Done') : (data.error || 'Action failed'), ok ? 'info' : 'err');
  await loadOverview(false);
};

document.getElementById('btn-refresh-sims').addEventListener('click', () => loadOverview(false));

document.getElementById('btn-send-otp').addEventListener('click', async () => {
  const msisdn = document.getElementById('otp-msisdn').value.trim();
  const status = document.getElementById('otp-status');
  status.textContent = 'Sending OTP...';
  const { ok, data } = await apiFetch('/api/sims/otp/send', { method: 'POST', body: JSON.stringify({ msisdn }) });
  status.textContent = ok ? data.message : (data.error || 'Failed to send OTP');
  toast(status.textContent, ok ? 'info' : 'err');
});

document.getElementById('btn-verify-otp').addEventListener('click', async () => {
  const msisdn = document.getElementById('otp-msisdn').value.trim();
  const otp = document.getElementById('otp-code').value.trim();
  const status = document.getElementById('otp-status');
  status.textContent = 'Verifying OTP...';
  const { ok, data } = await apiFetch('/api/sims/otp/verify', { method: 'POST', body: JSON.stringify({ msisdn, otp }) });
  if (ok && data.ok) {
    status.textContent = data.message;
    document.getElementById('otp-code').value = '';
    if (data.sim && data.sim.msisdn) setSelectedSim(data.sim.msisdn);
    toast('SIM connected!');
    await loadOverview(false);
  } else {
    status.textContent = data.error || 'Verification failed';
    toast(status.textContent, 'err');
  }
});

async function loadAdminData() {
  const sRes = await apiFetch('/api/admin/settings');
  if (sRes.ok && sRes.data.ok) {
    const s = sRes.data.settings;
    document.getElementById('set-claim-time').value = s.auto_claim_time || '12:05 PM';
    document.getElementById('set-sim-limit').value = s.max_sim_limit ?? '4';
    document.getElementById('auto-claim-switch').checked = (s.auto_claim_enabled ?? '0') === '1';
  }
}

document.getElementById('auto-claim-switch').addEventListener('change', async (e) => {
  const enabled = e.target.checked ? '1' : '0';
  const { ok } = await apiFetch('/api/admin/settings', { method: 'POST', body: JSON.stringify({ auto_claim_enabled: enabled }) });
  if (ok) toast(`Daily Auto-Claim ${e.target.checked ? 'enabled' : 'paused'}`);
});

document.getElementById('admin-settings-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const payload = {
    auto_claim_enabled: document.getElementById('auto-claim-switch').checked ? '1' : '0',
    auto_claim_time: document.getElementById('set-claim-time').value.trim(),
    max_sim_limit: document.getElementById('set-sim-limit').value,
  };
  const { ok, data } = await apiFetch('/api/admin/settings', { method: 'POST', body: JSON.stringify(payload) });
  toast(ok ? 'Settings saved' : (data.error || 'Save failed'), ok ? 'info' : 'err');
  if (ok) await loadOverview(false);
});

async function runFleetClaimAll() {
  const btn = document.getElementById('btn-claim-all');
  const out = document.getElementById('claim-all-output');
  btn.disabled = true;
  btn.textContent = 'Running...';
  if (out) out.innerHTML = '<div class="muted small">Executing claims across all active SIMs...</div>';
  try {
    const { ok, data } = await apiFetch('/api/admin/claim-all', { method: 'POST', body: '{}' });
    if (ok && data.ok) {
      const s = data.summary;
      const rows = (data.results || [])
        .map((r) => `<div class="pack-row-item"><strong>${esc(r.msisdn)}</strong> · ${esc(r.status)} · +${fmtNum(r.gained)} coins</div>`)
        .join('');
      if (out) out.innerHTML = `<div class="soft-pill">Claimed: ${s.claimed} | Skipped: ${s.skipped} | +${fmtNum(s.total_gained)} Coins</div>${rows}`;
      toast(`Fleet claim done (+${fmtNum(s.total_gained)} coins)`);
      await loadOverview(false);
    } else if (out) {
      out.innerHTML = `<div class="alert alert-error">${esc(data.error || 'Claim-all failed')}</div>`;
    }
  } finally {
    btn.disabled = false;
    btn.textContent = 'Run Fleet Claim-All';
  }
}

document.getElementById('btn-claim-all').addEventListener('click', runFleetClaimAll);
document.getElementById('btn-notif-claim').addEventListener('click', () => {
  openConfirm('Run Fleet Claim-All?', 'Trigger daily coin claim across all active SIMs now?', runFleetClaimAll);
});

// Boot
function updateBstClocks() {
  const txt = formatBstClock(new Date());
  const hClock = document.getElementById('bst-clock');
  const rClock = document.getElementById('rail-bst-clock');
  if (hClock) hClock.textContent = txt;
  if (rClock) rClock.textContent = txt;
}
updateBstClocks();
setInterval(updateBstClocks, 1000);

switchTab(state.activeTab, false);
loadOverview(false).then(() => {
  if (state.activeTab === 'offers') loadProducts(false);
  if (state.activeTab === 'insight') loadHistory();
  if (state.activeTab === 'manage') {
    renderManageDonut();
    loadAdminData();
  }
});
