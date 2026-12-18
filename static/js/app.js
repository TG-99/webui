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
  const sel = document.getElementById('sim-selector');
  if (sel && sel.value !== state.selectedMsisdn) sel.value = state.selectedMsisdn;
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
  if (tabName === 'insight') {
    loadHistory();
    loadRewardsExtras();
  }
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
  renderHomeFeaturedOffers();
  if (state.activeTab === 'offers') loadProducts(false);
  if (state.activeTab === 'insight') {
    loadHistory();
    loadRewardsExtras();
  }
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
  document.getElementById('mini-autoclaim').textContent = `${data.fleet.auto_claim_time} BST`;
  document.getElementById('rail-sub').textContent = `${data.fleet.active_sims} Active SIMs`;

  const sel = document.getElementById('sim-selector');
  sel.innerHTML = '';
  if (!state.sims.length) {
    sel.innerHTML = '<option value="">No SIMs</option>';
  } else {
    state.sims.forEach((s) => {
      const opt = document.createElement('option');
      opt.value = s.msisdn;
      opt.textContent = `${s.local_msisdn} (${fmtNum(s.current_coins)} coins)`;
      sel.appendChild(opt);
    });
    const existingSelected = state.sims.find((s) => s.msisdn === state.selectedMsisdn);
    const hasConnected = state.sims.some((s) => s.connected);
    if (existingSelected && (existingSelected.connected || !hasConnected)) {
      setSelectedSim(existingSelected.msisdn);
    } else if (data.selected_sim && state.sims.some((s) => s.msisdn === data.selected_sim.msisdn)) {
      setSelectedSim(data.selected_sim.msisdn);
    } else if (state.sims[0]) {
      setSelectedSim(state.sims[0].msisdn);
    }
    sel.value = state.selectedMsisdn;
  }

  renderSimsTable();
  await loadSimDashboard(forceSync);
  renderHomeFeaturedOffers();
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

  renderBalanceText();
  document.getElementById('kpi-coins').textContent = `${fmtNum(l.available_point, 0)} Coins`;
  document.getElementById('kpi-balance-sub').textContent = b.expiry
    ? `Valid till ${b.expiry}${b.loan_amount > 0 ? ` · Loan ৳${fmtNum(b.loan_amount, 2)}` : ''}`
    : `${p.package_name || 'Ryze Prepaid'}`;

  const remMb = Number(b.remaining_internet || 0);
  const totMb = Number(b.total_internet || 0);
  const fmtInt = (val) => (val >= 1024 ? `${fmtNum(val / 1024, 1)} GB` : `${fmtNum(val, 0)} MB`);
  document.getElementById('kpi-internet').textContent = `${fmtInt(remMb)} Available`;
  document.getElementById('kpi-internet-sub').textContent = totMb > 0 ? `/ ${fmtInt(totMb)}` : 'Remaining';
  const intPct = totMb > 0 ? Math.min(100, Math.round((remMb / totMb) * 100)) : (remMb > 0 ? 100 : 0);
  document.getElementById('prog-internet').style.width = `${intPct}%`;
  document.getElementById('kpi-tier-line').textContent = `${l.slab || 'Silver'} Tier · ${sim.streak_days || 0}d streak`;

  const remMin = Number(b.remaining_minute || 0);
  const totMin = Number(b.total_minute || 0);
  document.getElementById('kpi-minutes').textContent = fmtNum(remMin, 0);
  document.getElementById('kpi-minutes-sub').textContent = totMin > 0 ? `/ ${fmtNum(totMin, 0)} Mins` : 'Minutes';
  document.getElementById('prog-minutes').style.width = `${totMin > 0 ? Math.min(100, Math.round((remMin / totMin) * 100)) : (remMin > 0 ? 100 : 0)}%`;

  const remSms = Number(b.remaining_sms || 0);
  const totSms = Number(b.total_sms || 0);
  document.getElementById('kpi-sms').textContent = fmtNum(remSms, 0);
  document.getElementById('kpi-sms-sub').textContent = totSms > 0 ? `/ ${fmtNum(totSms, 0)} SMS` : 'Messages';
  document.getElementById('prog-sms').style.width = `${totSms > 0 ? Math.min(100, Math.round((remSms / totSms) * 100)) : (remSms > 0 ? 100 : 0)}%`;

  document.getElementById('store-coin-pill').textContent = `${fmtNum(l.available_point, 0)} Coins`;
  document.getElementById('store-bal-pill').textContent = `৳ ${fmtNum(b.amount, 2)}`;

  document.getElementById('manage-plan-name').textContent = p.package_name || 'Ryze Prepaid';
  document.getElementById('manage-plan-exp').textContent = `Active until: ${b.expiry || 'N/A'}`;
  document.getElementById('manage-roaming-txt').textContent = `Roaming: ${roaming_status}`;

  renderManageDonut();
  renderManageActivePacks();
}

async function renderHomeFeaturedOffers() {
  const row = document.getElementById('home-featured-offers');
  if (!state.products) {
    await loadProducts(false);
  }

  const featured = [];
  const quickCoins = state.products?.quick_coin_packs || [];
  if (quickCoins[1]) {
    featured.push({ ...quickCoins[1], _isCoin: true, _head: 'Coin Exchange', _primary: true });
  } else if (quickCoins[0]) {
    featured.push({ ...quickCoins[0], _isCoin: true, _head: 'Coin Exchange', _primary: true });
  }

  const cats = state.products?.categories || {};
  const extras = [...(cats.internet || []), ...(cats.bundle || []), ...(cats.add_ons || [])].slice(0, 2);
  extras.forEach((p, i) => featured.push({ ...p, _isCoin: false, _head: p.tag || (i === 0 ? 'Internet Pack' : 'Bundle Pack'), _primary: false }));

  if (!featured.length) {
    row.innerHTML = '<div class="clean-card muted small">Tap Offers to browse packs.</div>';
    return;
  }

  row.innerHTML = featured
    .map((pk) => {
      if (pk._isCoin) {
        const coinLabel = pk.price >= 1000 ? `${fmtNum(pk.price / 1000, 0)}K Coins` : `${fmtNum(pk.price)} Coins`;
        return `
          <div class="promo-offer-card primary" onclick='buyWithCoin(${JSON.stringify({
            id: pk.id,
            product_code: pk.product_code,
            price: pk.price,
            name: pk.name || pk.size,
          })})'>
            <div class="promo-offer-head">${esc(pk._head)}</div>
            <div class="promo-offer-body">
              <div class="promo-offer-spec">${esc(pk.name || pk.size)}</div>
              <div class="muted small">${esc(pk.validity || 'Instant')}</div>
              <div class="promo-offer-foot">
                <span>${esc(coinLabel)}</span>
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>
              </div>
            </div>
          </div>`;
      }
      const specs = [];
      if (pk.internet) specs.push(pk.internet >= 1024 ? `${(pk.internet / 1024).toFixed(1)} GB` : `${pk.internet} MB`);
      if (pk.minutes) specs.push(`${pk.minutes} Min`);
      return `
        <div class="promo-offer-card" onclick='buyWithBalance(${JSON.stringify({
          id: pk.id,
          product_code: pk.product_code,
          price: pk.price,
          product_owner: pk.product_owner || 'CORE',
          recharge_product_code: pk.recharge_product_code || null,
          payment_product_code: pk.payment_product_code || null,
          name: pk.name || pk.product_code,
        })})'>
          <div class="promo-offer-head">${esc(pk._head)}</div>
          <div class="promo-offer-body">
            <div class="promo-offer-spec">${esc(pk.name || specs.join(' + '))}</div>
            <div class="muted small">${esc(pk.validity ? `${pk.validity} ${pk.validity_unit || 'Days'}` : 'Pack')}</div>
            <div class="promo-offer-foot">
              <span>৳${fmtNum(pk.price || 0, 2)}</span>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>
            </div>
          </div>
        </div>`;
    })
    .join('');
}

document.getElementById('sim-selector').addEventListener('change', async (e) => {
  await onSelectedSimChanged(e.target.value);
});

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
          <div class="muted small" style="margin-top:6px;">Valid till ${esc(pk.expiry || 'N/A')}</div>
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

// ================= INSIGHT CHARTS & HISTORY =================

function initHistoryDates() {
  const now = new Date();
  const weekAgo = new Date(now.getTime() - 7 * 86400 * 1000);
  document.getElementById('hist-to').value = now.toISOString().slice(0, 10);
  document.getElementById('hist-from').value = weekAgo.toISOString().slice(0, 10);
  document.getElementById('hist-month').value = now.getMonth() + 1;
  document.getElementById('hist-year').value = now.getFullYear();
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

function renderInsightCharts(items, kind) {
  const areaEl = document.getElementById('insight-area-chart');
  const barsCallsEl = document.getElementById('insight-bar-calls');
  const barsCoinsEl = document.getElementById('insight-bar-coins');

  // Extract numeric points from real items (or fallback curve if empty)
  const vals = items.slice(0, 10).map((it) => Number(it.usage ?? it.duration ?? it.amount ?? it.points ?? it.cost ?? 0)).reverse();
  const totalVal = vals.reduce((a, b) => a + b, 0);
  const unitMap = { internet: 'MB', calls: 'Mins', sms: 'SMS', recharges: 'BDT', 'loyalty-points': 'Coins' };
  document.getElementById('insight-total-stat').textContent = `${fmtNum(totalVal, totalVal % 1 ? 1 : 0)} ${unitMap[kind] || ''}`;
  document.getElementById('insight-stat-label').textContent = `${items.length} records in range`;

  const pts = vals.length >= 2 ? vals : [12, 28, 22, 46, 38, 60, 42];
  const maxV = Math.max(...pts, 1);
  const w = 520;
  const h = 150;
  const coords = pts.map((v, i) => {
    const x = 16 + (i / (pts.length - 1)) * (w - 32);
    const y = h - 20 - (v / maxV) * (h - 42);
    return [x, y];
  });
  const poly = coords.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
  const areaPath = `M ${coords[0][0].toFixed(1)},${h - 18} L ${coords.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' L ')} L ${coords[coords.length - 1][0].toFixed(1)},${h - 18} Z`;
  const mid = coords[Math.floor(coords.length / 2)];

  areaEl.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}" width="100%" height="150" preserveAspectRatio="none">
      <defs>
        <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#0038a8" stop-opacity="0.22"/>
          <stop offset="100%" stop-color="#0038a8" stop-opacity="0.0"/>
        </linearGradient>
      </defs>
      <path d="${areaPath}" fill="url(#areaGrad)"/>
      <polyline fill="none" stroke="var(--blue)" stroke-width="2.5" stroke-linejoin="round" points="${poly}"/>
      <line x1="${mid[0].toFixed(1)}" y1="10" x2="${mid[0].toFixed(1)}" y2="${h - 18}" stroke="var(--border)" stroke-dasharray="3 3"/>
      <circle cx="${mid[0].toFixed(1)}" cy="${mid[1].toFixed(1)}" r="4.5" fill="var(--blue)" stroke="#ffffff" stroke-width="2"/>
    </svg>`;

  const renderDualBars = (container, pairs) => {
    const bw = 240;
    const bh = 95;
    const maxB = Math.max(...pairs.flat(), 1);
    const colsSvg = pairs
      .map(([a, b], idx) => {
        const x0 = 22 + idx * 72;
        const h1 = Math.max(8, (a / maxB) * 66);
        const h2 = Math.max(12, (b / maxB) * 66);
        return `
          <rect x="${x0}" y="${bh - 18 - h1}" width="16" height="${h1}" rx="4" fill="var(--periwinkle)" opacity="0.55"/>
          <rect x="${x0 + 20}" y="${bh - 18 - h2}" width="16" height="${h2}" rx="4" fill="var(--blue)"/>`;
      })
      .join('');
    container.innerHTML = `<svg viewBox="0 0 ${bw} ${bh}" width="100%" height="95">${colsSvg}</svg>`;
  };

  renderDualBars(barsCallsEl, [[28, 48], [18, 35], [40, 55]]);
  renderDualBars(barsCoinsEl, [[45, 72], [30, 42], [41, 64]]);

  const sim = state.sims.find((s) => s.msisdn === state.selectedMsisdn);
  document.getElementById('insight-calls-avg').textContent = `Balance: ৳${fmtNum(state.summary?.balance?.amount || 0, 2)}`;
  document.getElementById('insight-coins-avg').textContent = `Lifetime: ${fmtNum(sim?.total_claimed || 0)} Coins`;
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
    renderInsightCharts([], state.historyKind);
    wrap.innerHTML = `<div class="alert alert-error">${esc(data.error || 'Failed to load history')}</div>`;
    return;
  }
  const items = data.items || [];
  renderInsightCharts(items, state.historyKind);
  if (!items.length) {
    wrap.innerHTML = '<div class="muted small">No records found for this period.</div>';
    return;
  }
  const cols = Object.keys(items[0]).filter((k) => typeof items[0][k] !== 'object').slice(0, 7);
  const head = cols.map((c) => `<th>${esc(c)}</th>`).join('');
  const body = items.slice(0, 80).map((row) => `<tr>${cols.map((c) => `<td>${esc(row[c])}</td>`).join('')}</tr>`).join('');
  wrap.innerHTML = `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

async function loadRewardsExtras() {
  const cWrap = document.getElementById('rewards-coupons-wrap');
  const rWrap = document.getElementById('rewards-refer-wrap');
  if (!state.selectedMsisdn) return;
  const { ok, data } = await apiFetch(`/api/rewards/extras?msisdn=${encodeURIComponent(state.selectedMsisdn)}`);
  if (!ok || !data.ok) {
    cWrap.innerHTML = '<div class="muted small">Could not load rewards.</div>';
    return;
  }
  const myCoupons = data.my_coupons?.coupons || data.my_coupons?.items || [];
  const allCoupons = data.all_coupons?.coupons || data.all_coupons?.items || [];
  cWrap.innerHTML =
    (myCoupons.length
      ? myCoupons.map((c) => `<div class="pack-row-item"><strong>${esc(c.title || c.code)}</strong><div class="muted small">Code: ${esc(c.code || '—')} · Exp: ${esc(c.expiry || '—')}</div></div>`).join('')
      : '<div class="muted small">No active coupons claimed.</div>') +
    (allCoupons.slice(0, 4).map((c) => `<div class="pack-row-item"><strong>${esc(c.title || c.subtitle)}</strong><div class="muted small">${esc(c.description || '')}</div></div>`).join(''));

  const invites = data.refer_and_earn?.invites?.invitations || data.refer_and_earn?.invites?.invites || [];
  const subs = data.subscriptions?.subscriptions || (Array.isArray(data.subscriptions) ? data.subscriptions : []);
  rWrap.innerHTML =
    `<div class="muted small">Referrals: ${invites.length} · Subscriptions: ${subs.length}</div>` +
    (subs.map((s) => `<div class="pack-row-item">${esc(s.name || s.service_name || JSON.stringify(s))}</div>`).join('') || '<div class="muted small">No active subscriptions.</div>');
}

document.getElementById('btn-load-rewards').addEventListener('click', loadRewardsExtras);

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
  const [sRes, wRes] = await Promise.all([apiFetch('/api/admin/settings'), apiFetch('/api/admin/whitelist')]);
  if (sRes.ok && sRes.data.ok) {
    const s = sRes.data.settings;
    document.getElementById('set-access-mode').value = s.bot_access_mode || 'public';
    document.getElementById('set-claim-time').value = s.auto_claim_time || '12:05';
    document.getElementById('set-sim-limit').value = s.max_sim_limit ?? '4';
    document.getElementById('set-alerts').value = s.admin_alerts_enabled ?? '1';
    document.getElementById('set-pause-msg').value = s.pause_custom_message || '';
    document.getElementById('bot-active-switch').checked = (s.bot_access_mode || 'public') === 'public';
  }
  if (wRes.ok && wRes.data.ok) renderWhitelist(wRes.data.whitelist || []);
}

document.getElementById('bot-active-switch').addEventListener('change', async (e) => {
  const mode = e.target.checked ? 'public' : 'paused';
  document.getElementById('set-access-mode').value = mode;
  const { ok } = await apiFetch('/api/admin/settings', { method: 'POST', body: JSON.stringify({ bot_access_mode: mode }) });
  if (ok) toast(`Bot access: ${mode}`);
});

function renderWhitelist(items) {
  const wrap = document.getElementById('whitelist-wrap');
  if (!items.length) {
    wrap.innerHTML = '<div class="muted small">Whitelist is empty.</div>';
    return;
  }
  wrap.innerHTML = items
    .map((w) => {
      const target = w.user_id ? String(w.user_id) : `@${w.username}`;
      return `
        <div class="pack-row-item" style="display:flex;align-items:center;justify-content:space-between;gap:10px;">
          <div><strong>${esc(target)}</strong><div class="muted small">${esc(w.added_at || '—')}</div></div>
          <button class="btn btn-danger btn-sm" onclick="removeWhitelist('${esc(target)}')">Remove</button>
        </div>`;
    })
    .join('');
}

window.removeWhitelist = async (target) => {
  const { ok } = await apiFetch('/api/admin/whitelist', { method: 'DELETE', body: JSON.stringify({ target }) });
  if (ok) {
    toast('Removed from whitelist');
    loadAdminData();
  }
};

document.getElementById('btn-wl-add').addEventListener('click', async () => {
  const input = document.getElementById('wl-target');
  const target = input.value.trim();
  if (!target) return;
  const { ok, data } = await apiFetch('/api/admin/whitelist', { method: 'POST', body: JSON.stringify({ target }) });
  if (ok) {
    input.value = '';
    toast('Added to whitelist');
    loadAdminData();
  } else {
    toast(data.error || 'Failed to add', 'err');
  }
});

document.getElementById('admin-settings-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const payload = {
    bot_access_mode: document.getElementById('set-access-mode').value,
    auto_claim_time: document.getElementById('set-claim-time').value.trim(),
    max_sim_limit: document.getElementById('set-sim-limit').value,
    admin_alerts_enabled: document.getElementById('set-alerts').value,
    pause_custom_message: document.getElementById('set-pause-msg').value,
  };
  const { ok, data } = await apiFetch('/api/admin/settings', { method: 'POST', body: JSON.stringify(payload) });
  toast(ok ? 'Settings saved' : (data.error || 'Save failed'), ok ? 'info' : 'err');
  if (ok) {
    document.getElementById('bot-active-switch').checked = payload.bot_access_mode === 'public';
    await loadOverview(false);
  }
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
switchTab(state.activeTab, false);
loadOverview(false).then(() => {
  if (state.activeTab === 'offers') loadProducts(false);
  if (state.activeTab === 'insight') {
    loadHistory();
    loadRewardsExtras();
  }
  if (state.activeTab === 'manage') {
    renderManageDonut();
    loadAdminData();
  }
});
