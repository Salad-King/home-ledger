/* HomeLedger SPA — zero-framework mobile-first PWA client */
const state = {
  user: null,
  users: [],
  accounts: [],
  currency: "INR",
  month: new Date().toISOString().slice(0, 7),
  txnScope: "all",
  txnAccountId: "",
  txnQuery: "",
  mapScope: "all",
  mapPeriod: "month",
  mapTypes: "expense",
  splitsPeriod: "month",
  billStatus: "active",
  tab: "overview",
  openrouterConfigured: false,
  openrouterModel: "",
};

const TXN_TYPE_DEFAULTS = {
  expense: { direction: "debit", category: "General", label: "Expense" },
  credit: { direction: "credit", category: "Credit", label: "Credit (Non-Income)" },
  income: { direction: "credit", category: "Income", label: "Income" },
  investment: { direction: "debit", category: "Investments", label: "Investment" },
  self_transfer: { direction: null, category: "Transfer", label: "Self Transfer" },
  settlement: { direction: null, category: "Settlement", label: "Settlement" },
  borrowed: { direction: null, category: "Borrowed", label: "Borrowed" },
  bill_payment: { direction: "debit", category: "Bill Payment", label: "Bill Payment" },
  refunded: { direction: "credit", category: "Refunded", label: "Refunded" },
};
const TXN_DEFAULT_CATEGORIES = new Set(Object.values(TXN_TYPE_DEFAULTS).map((v) => v.category.toLowerCase()));

let expenseMap = null;
let expenseMarkersLayer = null;
let overviewMap = null;
let overviewMarkersLayer = null;
const mapPinMarkers = new Map();

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function money(val, cur) {
  const c = (cur || state.currency || "INR").toUpperCase();
  const sym = { INR: "₹", USD: "$", EUR: "€", GBP: "£" }[c] || `${c} `;
  const n = Number(val || 0);
  return `${sym}${n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

let toastTimer = null;
function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
}

async function api(path, opts = {}) {
  const init = {
    method: opts.method || "GET",
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    credentials: "same-origin",
  };
  if (opts.body !== undefined) init.body = JSON.stringify(opts.body);
  const res = await fetch(path, init);
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

function openModal(title, html) {
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = html;
  $("#modal-backdrop").classList.remove("hidden");
}
function closeModal() {
  $("#modal-backdrop").classList.add("hidden");
  $("#modal-body").innerHTML = "";
}

const MONTH_NAMES_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
let monthPopoverYear = new Date().getFullYear();

function currentRealMonth() {
  return new Date().toISOString().slice(0, 7);
}

function formatMonthLabel(ym) {
  const [yStr, mStr] = String(ym || "").split("-");
  const y = Number(yStr);
  const m = Number(mStr);
  if (!y || !m || m < 1 || m > 12) return ym || "";
  return `${MONTH_NAMES_SHORT[m - 1]} ${y}`;
}

function shiftMonth(ym, delta) {
  const [yStr, mStr] = String(ym || currentRealMonth()).split("-");
  const d = new Date(Number(yStr), Number(mStr) - 1 + delta, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function updateMonthNav() {
  const label = $("#btn-month-label");
  if (label) label.textContent = formatMonthLabel(state.month);
  const todayBtn = $("#btn-month-today");
  if (todayBtn) todayBtn.disabled = state.month === currentRealMonth();
}

function setMonth(ym) {
  if (!ym || !/^\d{4}-\d{2}$/.test(ym)) return;
  state.month = ym;
  updateMonthNav();
  closeMonthPopover();
  loadTab(state.tab);
}

function closeMonthPopover() {
  const pop = $("#month-popover");
  const btn = $("#btn-month-label");
  if (pop) pop.classList.add("hidden");
  if (btn) btn.setAttribute("aria-expanded", "false");
}

function renderMonthPopover() {
  const pop = $("#month-popover");
  if (!pop) return;
  const realYm = currentRealMonth();
  const cells = MONTH_NAMES_SHORT.map((name, idx) => {
    const ym = `${monthPopoverYear}-${String(idx + 1).padStart(2, "0")}`;
    const cls = ["month-cell"];
    if (ym === realYm) cls.push("is-current");
    if (ym === state.month) cls.push("active");
    return `<button type="button" class="${cls.join(" ")}" data-pick-ym="${ym}">${name}</button>`;
  }).join("");
  pop.innerHTML = `
    <div class="month-popover-head">
      <button type="button" class="month-nav-btn" data-pop-yr="-1" aria-label="Previous year">‹</button>
      <span class="month-popover-year">${monthPopoverYear}</span>
      <button type="button" class="month-nav-btn" data-pop-yr="1" aria-label="Next year">›</button>
    </div>
    <div class="month-popover-grid">${cells}</div>
    <div class="month-popover-foot">
      <button type="button" class="btn btn-ghost btn-sm" data-pick-ym="${realYm}">Jump to ${formatMonthLabel(realYm)}</button>
    </div>`;
  $$("[data-pop-yr]", pop).forEach((b) => {
    b.onclick = (e) => {
      e.stopPropagation();
      monthPopoverYear += Number(b.dataset.popYr);
      renderMonthPopover();
    };
  });
  $$("[data-pick-ym]", pop).forEach((b) => {
    b.onclick = (e) => {
      e.stopPropagation();
      setMonth(b.dataset.pickYm);
    };
  });
}

async function boot() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  updateMonthNav();
  wireEvents();
  await checkAuth();
}

const KNOWN_HOSTS = [
  "http://192.0.2.10:3005", // Home LAN
  "http://198.51.100.10:3005", // ZeroTier VPN
];

async function tryFailoverHost() {
  const curOrigin = window.location.origin.replace(/\/+$/, "");
  const others = KNOWN_HOSTS.filter((h) => h !== curOrigin);
  if (!others.length) return false;
  for (const host of others) {
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 1800);
      const res = await fetch(`${host}/api/health`, { mode: "cors", cache: "no-store", signal: ctrl.signal });
      clearTimeout(timer);
      if (res.ok) {
        window.location.replace(`${host}${window.location.pathname}${window.location.search}`);
        return true;
      }
    } catch {
      // keep trying
    }
  }
  return false;
}

async function checkAuth() {
  let st;
  try {
    st = await api("/api/auth/status");
  } catch (err) {
    const redirected = await tryFailoverHost();
    if (redirected) return;
    throw err;
  }
  state.currency = st.default_currency || "INR";
  state.openrouterConfigured = !!st.openrouter_configured;
  state.openrouterModel = st.openrouter_model || "";

  if (st.authenticated && st.user) {
    state.user = st.user;
    const isAdmin = (st.user.role || "member") === "admin";
    $("#auth-view").classList.add("hidden");
    $("#app-shell").classList.remove("hidden");
    $("#user-pill").textContent = `${st.user.display_name || st.user.username}${isAdmin ? " · Admin" : ""}`;
    const settingsBtn = $(`.tab-btn[data-tab="settings"]`);
    const syncTopBtn = $("#btn-sync-top");
    if (settingsBtn) settingsBtn.classList.toggle("hidden", !isAdmin);
    if (syncTopBtn) syncTopBtn.classList.toggle("hidden", !isAdmin);
    if (!isAdmin && state.tab === "settings") state.tab = "overview";
    await loadCoreData();
    await loadTab(state.tab);
    refreshBillsBadge();
    return;
  }

  $("#app-shell").classList.add("hidden");
  $("#auth-view").classList.remove("hidden");
  if (st.needs_setup) {
    $("#setup-panel").classList.remove("hidden");
    $("#login-panel").classList.add("hidden");
  } else {
    $("#setup-panel").classList.add("hidden");
    $("#login-panel").classList.remove("hidden");
  }
}

async function loadCoreData() {
  const [usersRes, acctsRes] = await Promise.all([api("/api/users"), api("/api/accounts")]);
  state.users = usersRes.users || [];
  state.accounts = acctsRes.accounts || [];
}

async function refreshBillsBadge() {
  try {
    const data = await api(`/api/dashboard?month=${encodeURIComponent(state.month)}`);
    const badge = $("#bills-badge");
    const alertCount = Number(data.bills?.my_active_reminders || 0);
    if (alertCount > 0) {
      badge.textContent = String(alertCount);
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  } catch {
    // Non-fatal
  }
}

async function loadTab(tab) {
  const isAdmin = (state.user?.role || "member") === "admin";
  if (tab === "settings" && !isAdmin) tab = "overview";
  state.tab = tab;
  $$(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  try {
    if (tab === "overview") await renderOverview();
    if (tab === "transactions") await renderTransactions();
    if (tab === "map") await renderMap();
    if (tab === "splits") await renderSplits();
    if (tab === "stories") await renderStories();
    if (tab === "bills") await renderBills();
    if (tab === "accounts") await renderAccounts();
    if (tab === "settings") await renderSettings();
  } catch (err) {
    toast(err.message);
  }
}

async function renderOverview() {
  const data = await api(`/api/dashboard?month=${encodeURIComponent(state.month)}`);
  $("#stat-home-total").textContent = money(data.home.total_expenses);
  $("#stat-home-sub").textContent = `Joint ${money(data.home.joint_spend)} + personal ${money(data.home.personal_covered)}`;
  $("#stat-personal-spend").textContent = money(data.personal.spends);
  $("#stat-personal-shared").textContent = `${money(data.personal.shared_to_home)} shared to Home`;
  const totalInv = Number(data.personal.investments || 0) + Number(data.home.joint_investments || 0);
  $("#stat-investments").textContent = money(totalInv);
  $("#stat-inv-sub").textContent = `Mine ${money(data.personal.investments)} · Joint ${money(data.home.joint_investments)}`;
  $("#stat-bills-due").textContent = money(data.bills.total_remaining);
  $("#stat-bills-sub").textContent = `${data.bills.pending_count} pending · ${data.bills.my_active_reminders} assigned to me`;

  const badge = $("#bills-badge");
  const alertCount = Number(data.bills.my_active_reminders || 0);
  if (alertCount > 0) {
    badge.textContent = String(alertCount);
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }

  const banner = $("#alert-banner");
  if (alertCount > 0) {
    banner.innerHTML = `<span><strong>${alertCount}</strong> unpaid bill reminder(s) assigned to you. Daily alerts keep firing until the <strong>total amount due</strong> is paid (or silenced).</span><button class="btn btn-warn btn-sm" id="banner-view-bills">View Bills</button>`;
    banner.classList.remove("hidden");
    $("#banner-view-bills").onclick = () => loadTab("bills");
  } else {
    banner.classList.add("hidden");
  }

  const ccBanner = $("#cc-health-banner");
  const redCards = (data.accounts || []).filter((a) => a.account_type === "credit_card" && a.payment_health === "red");
  const amberCards = (data.accounts || []).filter((a) => a.account_type === "credit_card" && a.payment_health === "amber");
  if (redCards.length > 0) {
    const names = redCards.map((c) => `<strong>${esc(c.name)}${c.identifier ? ` ••${esc(c.identifier)}` : ""}</strong> (${c.last_payment_date ? `${c.days_since_payment}d ago` : `no payment recorded, spend ${c.days_since_payment}d ago`})`).join(", ");
    ccBanner.className = "alert-banner danger";
    ccBanner.innerHTML = `<span><strong>Immediate action:</strong> ${names} — settlement overdue (&gt;20 days).</span><button class="btn btn-danger btn-sm" id="banner-view-cards">View Cards</button>`;
    $("#banner-view-cards").onclick = () => loadTab("accounts");
  } else if (amberCards.length > 0) {
    const names = amberCards.map((c) => `<strong>${esc(c.name)}${c.identifier ? ` ••${esc(c.identifier)}` : ""}</strong> (${c.last_payment_date ? `${c.days_since_payment}d ago` : `no payment recorded yet`})`).join(", ");
    ccBanner.className = "alert-banner";
    ccBanner.innerHTML = `<span><strong>Upcoming settlement:</strong> ${names}</span><button class="btn btn-warn btn-sm" id="banner-view-cards">View Cards</button>`;
    $("#banner-view-cards").onclick = () => loadTab("accounts");
  } else {
    ccBanner.className = "alert-banner hidden";
    ccBanner.innerHTML = "";
  }

  // Month-end reconciliation
  const contribHtml = (data.home.contributions || [])
    .map(
      (c) => `<div class="kv-row"><span>${esc(c.display_name)} covered from personal</span><strong>${money(c.paid_from_personal)}</strong></div>`
    )
    .join("");
  const jointRow = `<div class="kv-row"><span>Paid from Joint account</span><strong>${money(data.home.joint_spend)}</strong></div>`;
  const settledRow = Number(data.home.settlements_total || 0) > 0
    ? `<div class="kv-row"><span>Settlements recorded</span><strong>${money(data.home.settlements_total)}</strong></div>`
    : "";
  const borrowedRow = Number(data.home.borrowed_total || 0) > 0
    ? `<div class="kv-row"><span>Borrowed (cross-transfers, excluded from spend)</span><strong>${money(data.home.borrowed_total)}</strong></div>`
    : "";
  const splitsHint = `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:10px;padding-top:8px;border-top:1px dashed var(--border)"><span class="muted small">Settlements are tracked in the <strong>Splits</strong> tab.</span><button type="button" class="btn btn-ghost btn-sm" id="btn-ov-open-splits">Open Splits</button></div>`;
  $("#settlement-box").innerHTML = jointRow + contribHtml + settledRow + borrowedRow + splitsHint;
  const openSplitsBtn = $("#btn-ov-open-splits");
  if (openSplitsBtn) openSplitsBtn.onclick = () => loadTab("splits");

  // Categories
  const cats = data.home.by_category || [];
  if (!cats.length) {
    $("#category-bars").innerHTML = `<p class="muted small">No shared home expenses recorded for ${esc(state.month)}.</p>`;
  } else {
    const maxVal = Math.max(...cats.map((c) => c.amount), 1);
    $("#category-bars").innerHTML = cats
      .map(
        (c) => `
        <div class="cat-row">
          <div class="cat-meta"><span>${esc(c.category)}</span><strong>${money(c.amount)}</strong></div>
          <div class="bar-track"><div class="bar-fill" style="width:${Math.max(4, Math.round((c.amount / maxVal) * 100))}%"></div></div>
        </div>`
      )
      .join("");
  }

  // Per-account totals
  const tbody = $("#overview-accounts-body");
  tbody.innerHTML = (data.accounts || [])
    .map(
      (a) => {
        const payPill =
          a.account_type === "credit_card" && a.payment_health && a.payment_health !== "none"
            ? a.last_payment_date
              ? ` <span class="pill ${a.payment_health === "green" ? "pill-shared" : a.payment_health === "red" ? "pill-danger" : "pill-warn"}">${a.days_since_payment === 0 ? "Paid today" : `Paid ${a.days_since_payment}d ago`}</span>`
              : ` <span class="pill ${a.payment_health === "red" ? "pill-danger" : "pill-warn"}">No payment yet</span>`
            : "";
        const rowCls =
          a.payment_health === "green"
            ? "row-payment-green"
            : a.payment_health === "red"
            ? "row-payment-red"
            : a.payment_health === "amber"
            ? "row-payment-amber"
            : "";
        return `
      <tr class="${rowCls}">
        <td><strong>${esc(a.name)}</strong>${payPill}<br><span class="muted small">${esc(a.institution || a.account_type)}${a.identifier ? ` · ••${esc(a.identifier)}` : ""}</span></td>
        <td><span class="pill ${a.owner_type === "joint" ? "pill-shared" : "pill-private"}">${a.owner_type === "joint" ? "Joint" : "Personal"}</span></td>
        <td class="num">${money(a.spends, a.currency)}</td>
        <td class="num">${money(a.investments, a.currency)}</td>
        <td class="num">${money(a.income, a.currency)}</td>
        <td class="num">${money(a.shared_home_spend, a.currency)}</td>
      </tr>`;
      }
    )
    .join("");

  // Where I Spent (Google Maps Timeline summary — strictly private)
  const placesCard = $("#places-card");
  const placesList = $("#places-summary-list");
  if (placesCard && placesList) {
    try {
      const pRes = await api(`/api/timeline/summary?month=${encodeURIComponent(state.month)}`);
      const places = pRes.places || [];
      if (!places.length) {
        placesCard.classList.add("hidden");
        placesList.innerHTML = "";
      } else {
        placesCard.classList.remove("hidden");
        const openMapBtn = $("#btn-open-map-from-overview");
        if (openMapBtn) openMapBtn.onclick = () => loadTab("map");
        const maxPlace = Math.max(...places.map((p) => Number(p.total_spent || 0)), 1);
        placesList.innerHTML = places
          .slice(0, 10)
          .map((p) => {
            const url = `https://www.google.com/maps?q=${encodeURIComponent(`${p.lat},${p.lng}`)}`;
            const merch = (p.merchants || []).join(", ");
            return `
            <div class="cat-row">
              <div class="cat-meta">
                <span><a href="${url}" target="_blank" rel="noopener" class="loc-link">📍 ${esc(p.label)}</a> <span class="muted small">(${p.txn_count} txn${p.txn_count === 1 ? "" : "s"}${merch ? ` · ${esc(merch)}` : ""})</span></span>
                <strong>${money(p.total_spent, p.currency)}</strong>
              </div>
              <div class="bar-track"><div class="bar-fill" style="width:${Math.max(4, Math.round((Number(p.total_spent) / maxPlace) * 100))}%"></div></div>
            </div>`;
          })
          .join("");
      }
    } catch {
      placesCard.classList.add("hidden");
    }
  }

  // Overview stays uncluttered — full interactive map lives on the dedicated Map tab.
}

async function openDashboardBreakdownModal(metric) {
  try {
    const data = await api(`/api/dashboard/breakdown?metric=${encodeURIComponent(metric)}&month=${encodeURIComponent(state.month)}`);
    const items = data.items || [];
    const fmtT = (raw) => {
      if (!raw || !/^\d{1,2}:\d{2}/.test(String(raw).trim())) return "";
      const [hhStr, mmStr] = String(raw).trim().split(":");
      const hh = Number(hhStr);
      if (isNaN(hh)) return "";
      return `${hh % 12 === 0 ? 12 : hh % 12}:${mmStr.slice(0, 2)} ${hh >= 12 ? "PM" : "AM"}`;
    };
    let listHtml = "";
    if (!items.length) {
      listHtml = `<p class="muted small center" style="padding:16px 0">No items contributing to this total for ${esc(state.month)}.</p>`;
    } else if (metric === "bills") {
      listHtml = items
        .map(
          (b) => `
          <div class="kv-row" style="align-items:flex-start;gap:10px">
            <div style="min-width:0;flex:1">
              <strong>${esc(b.biller_name)}</strong>
              <div class="muted small">Due ${esc(b.due_date)} · ${esc(b.assigned_name)}${b.account_name ? ` · ${esc(b.account_name)}` : ""} · ${esc(b.status)}</div>
            </div>
            <div style="text-align:right;white-space:nowrap">
              <strong>${money(b.remaining_due, b.currency)}</strong>
              ${b.paid_amount > 0 ? `<div class="muted small">of ${money(b.total_amount_due, b.currency)}</div>` : ""}
            </div>
          </div>`
        )
        .join("");
    } else {
      listHtml = items
        .map((t) => {
          const timeLbl = fmtT(t.txn_time);
          const partialNote =
            Math.abs(Number(t.original_amount) - Number(t.counted_amount)) > 0.01
              ? `<div class="muted small">of ${money(t.original_amount, t.currency)}</div>`
              : "";
          return `
          <div class="kv-row" style="align-items:flex-start;gap:10px">
            <div style="min-width:0;flex:1">
              <strong>${esc(t.merchant)}</strong> <span class="pill ${t.scope === "Joint" || t.scope.startsWith("Personal (") || t.scope === "Shared to Home" ? "pill-shared" : "pill-private"}">${esc(t.scope)}</span>
              <div class="muted small">${esc(t.txn_date)}${timeLbl ? ` · ${esc(timeLbl)}` : ""} · ${esc(t.account_name)}${t.account_identifier ? ` ••${esc(t.account_identifier)}` : ""} · ${esc(t.category)}</div>
              ${t.notes ? `<div class="txn-note">📝 ${esc(t.notes)}</div>` : ""}
            </div>
            <div style="text-align:right;white-space:nowrap">
              <strong>${money(t.counted_amount, t.currency)}</strong>
              ${partialNote}
            </div>
          </div>`;
        })
        .join("");
    }

    const actionBtn =
      metric === "bills"
        ? `<button type="button" class="btn btn-primary btn-sm" id="bd-jump-btn">Open Bills Tab</button>`
        : `<button type="button" class="btn btn-ghost btn-sm" id="bd-jump-btn">Open Transactions</button>`;

    openModal(
      `${data.title} — ${state.month}`,
      `<div style="display:flex;justify-content:space-between;align-items:center;padding-bottom:8px;margin-bottom:8px;border-bottom:1px solid var(--border)">
         <span class="muted small">${items.length} item${items.length === 1 ? "" : "s"}</span>
         <strong style="font-size:1.1rem;color:var(--accent)">${money(data.total)}</strong>
       </div>
       <div style="max-height:55vh;overflow-y:auto;padding-right:4px">${listHtml}</div>
       <div class="row-actions" style="margin-top:12px">
         ${actionBtn}
         <button type="button" class="btn btn-primary btn-sm" onclick="closeModal()">Close</button>
       </div>`
    );
    const jb = $("#bd-jump-btn");
    if (jb) {
      jb.onclick = () => {
        closeModal();
        loadTab(metric === "bills" ? "bills" : "transactions");
      };
    }
  } catch (err) {
    toast(err.message);
  }
}

async function renderOverviewMap() {
  const mapEl = $("#overview-expense-map");
  const emptyEl = $("#overview-map-empty");
  const statsEl = $("#overview-map-stats");
  if (!mapEl || !emptyEl) return;

  try {
    const data = await api(`/api/timeline/map?month=${encodeURIComponent(state.month)}&scope=all&all_types=0`);
    const pins = data.pins || [];
    const st = data.stats || {};
    if (statsEl) {
      statsEl.textContent = pins.length
        ? `${money(st.total_spent || 0)} · ${st.place_count || 0} place(s)`
        : "No mapped expenses this month";
    }
    if (typeof window.L === "undefined") {
      mapEl.classList.add("hidden");
      emptyEl.classList.remove("hidden");
      emptyEl.innerHTML = `<span class="muted small">Map tiles require internet access in your browser.</span>`;
      return;
    }
    if (!overviewMap) {
      overviewMap = window.L.map("overview-expense-map", {
        zoomControl: true,
        scrollWheelZoom: false,
      }).setView([12.9716, 77.5946], 12);
      window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap",
      }).addTo(overviewMap);
      overviewMarkersLayer = window.L.layerGroup().addTo(overviewMap);
    }
    overviewMarkersLayer.clearLayers();
    if (!pins.length) {
      mapEl.classList.add("hidden");
      emptyEl.classList.remove("hidden");
      emptyEl.innerHTML = `<span class="muted small">Import <code>Timeline.json</code> under <strong>Sync &amp; Settings</strong> to see your spending map here.</span>`;
      return;
    }
    mapEl.classList.remove("hidden");
    emptyEl.classList.add("hidden");
    const maxSpend = Math.max(...pins.map((p) => Number(p.total_spent || 0)), 1);
    const bounds = [];
    for (const p of pins) {
      const lat = Number(p.lat);
      const lng = Number(p.lng);
      bounds.push([lat, lng]);
      const spend = Number(p.total_spent || 0);
      const ratio = spend / maxSpend;
      const radius = Math.max(8, Math.min(24, 8 + Math.sqrt(ratio) * 16));
      const marker = window.L.circleMarker([lat, lng], {
        radius,
        color: ratio >= 0.65 && spend > 0 ? "#b45309" : "#0f6e5b",
        weight: 2,
        fillColor: ratio >= 0.65 && spend > 0 ? "#f59e0b" : "#14b898",
        fillOpacity: 0.72,
      }).addTo(overviewMarkersLayer);
      marker.bindTooltip(`<strong>${esc(p.label)}</strong><br>${money(spend, p.currency)} · ${p.txn_count} txn${p.txn_count === 1 ? "" : "s"}`, { direction: "top" });
      marker.bindPopup(`<strong>📍 ${esc(p.label)}</strong><br>${money(spend, p.currency)} (${p.txn_count} txn${p.txn_count === 1 ? "" : "s"})`);
    }
    setTimeout(() => {
      overviewMap.invalidateSize();
      if (bounds.length === 1) overviewMap.setView(bounds[0], 14);
      else if (bounds.length > 1) overviewMap.fitBounds(bounds, { padding: [28, 28], maxZoom: 15 });
    }, 60);
  } catch {
    mapEl.classList.add("hidden");
  }
}

async function renderTransactions() {
  const acctFilter = $("#txn-account-filter");
  if (acctFilter) {
    const prev = state.txnAccountId;
    acctFilter.innerHTML =
      `<option value="">All cards / accounts</option>` +
      state.accounts
        .map(
          (a) =>
            `<option value="${a.id}" ${String(a.id) === String(prev) ? "selected" : ""}>${esc(a.name)}${a.identifier ? ` ••${esc(a.identifier)}` : ""} (${a.owner_type === "joint" ? "Joint" : "Personal"})</option>`
        )
        .join("");
  }
  const isReviewFilter = state.txnScope === "review";
  const qs = new URLSearchParams({
    scope: isReviewFilter ? "all" : state.txnScope,
    month: state.month,
  });
  if (isReviewFilter) qs.set("needs_review", "1");
  if (state.txnAccountId) qs.set("account_id", state.txnAccountId);
  if (state.txnQuery) qs.set("q", state.txnQuery);
  const res = await api(`/api/transactions?${qs.toString()}`);
  const items = res.transactions || [];
  const revCnt = Number(res.needs_review_count || 0);
  const revBadge = $("#txn-review-badge");
  if (revBadge) {
    revBadge.textContent = String(revCnt);
    revBadge.classList.toggle("hidden", revCnt === 0);
  }
  const box = $("#txn-list");
  if (!items.length) {
    box.innerHTML = `<div class="card center muted">${isReviewFilter ? "No transactions currently need review." : "No transactions found for this filter."}</div>`;
    return;
  }
  const formatTxnTime = (raw) => {
    if (!raw || !/^\d{1,2}:\d{2}/.test(String(raw).trim())) return "";
    const [hhStr, mmStr] = String(raw).trim().split(":");
    const hh = Number(hhStr);
    const mm = mmStr.slice(0, 2);
    if (isNaN(hh)) return "";
    const ampm = hh >= 12 ? "PM" : "AM";
    const h12 = hh % 12 === 0 ? 12 : hh % 12;
    return `${h12}:${mm} ${ampm}`;
  };
  const formatDateDivider = (iso) => {
    if (!iso) return "Unknown Date";
    const todayIso = new Date().toISOString().slice(0, 10);
    const yest = new Date();
    yest.setDate(yest.getDate() - 1);
    const yestIso = yest.toISOString().slice(0, 10);
    const dt = new Date(`${iso}T00:00:00`);
    const pretty = isNaN(dt.getTime())
      ? iso
      : dt.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
    if (iso === todayIso) return `Today · ${pretty}`;
    if (iso === yestIso) return `Yesterday · ${pretty}`;
    return pretty;
  };
  // Precompute daily genuine expense total & count for clean date dividers
  const dayStats = new Map();
  for (const t of items) {
    const dk = t.txn_date || "";
    const s = dayStats.get(dk) || { count: 0, spent: 0 };
    s.count += 1;
    if (t.category_type === "expense" && t.direction === "debit") s.spent += Number(t.amount || 0);
    dayStats.set(dk, s);
  }
  // Ensure rows sharing a date are sorted newest time first
  items.sort((a, b) => {
    const da = a.txn_date || "";
    const db = b.txn_date || "";
    if (da !== db) return db.localeCompare(da);
    const ta = a.txn_time || "";
    const tb = b.txn_time || "";
    if (ta !== tb) return tb.localeCompare(ta);
    return Number(b.id) - Number(a.id);
  });

  let lastDate = null;
  box.innerHTML = items
    .map((t) => {
      let dividerHtml = "";
      const curDate = t.txn_date || "";
      if (curDate !== lastDate) {
        lastDate = curDate;
        const st = dayStats.get(curDate) || { count: 1, spent: 0 };
        const spendStr = st.spent > 0 ? ` · ${money(st.spent)}` : "";
        dividerHtml = `<div class="txn-date-divider"><span>${esc(formatDateDivider(curDate))}</span><span class="muted small">${st.count} txn${st.count === 1 ? "" : "s"}${spendStr}</span></div>`;
      }
      const timeLabel = formatTxnTime(t.txn_time);
      const isJoint = t.account_owner_type === "joint";
      // Only show scope pill when shared/joint (keeps private personal rows visually quiet)
      const scopePill = isJoint
        ? `<span class="pill pill-shared">Joint</span>`
        : t.is_shared
        ? t.home_share_amount !== null && t.home_share_amount !== undefined && Math.abs(Number(t.home_share_amount) - Number(t.amount)) > 0.01
          ? `<span class="pill pill-shared">Home ${money(t.home_share_amount, t.currency)}</span>`
          : `<span class="pill pill-shared">Home${Number(t.home_share_pct) !== 100 ? ` ${Number(t.home_share_pct)}%` : ""}</span>`
        : "";
      const cardLabel = `${esc(t.account_name)}${t.account_identifier ? ` ••${esc(t.account_identifier)}` : ""}`;
      const typePill =
        t.category_type === "investment"
          ? `<span class="pill pill-inv">Investment</span>`
          : t.category_type === "credit"
          ? `<span class="pill pill-shared">Credit</span>`
          : t.category_type === "settlement"
          ? `<span class="pill pill-shared">Settlement</span>`
          : t.category_type === "borrowed"
          ? `<span class="pill pill-warn">Borrowed</span>`
          : t.transfer_kind === "card_payment"
          ? `<span class="pill pill-private">Card Payment</span>`
          : t.category_type === "refunded"
          ? `<span class="pill pill-private">Refunded</span>`
          : t.category_type === "bill_payment"
          ? `<span class="pill pill-private">Bill Payment</span>`
          : t.category_type === "self_transfer"
          ? `<span class="pill pill-private">${
              t.transfer_kind === "cross_user"
                ? "Transfer (Cross-User)"
                : t.transfer_kind === "same_user"
                ? "Transfer (Same User)"
                : "Transfer"
            }</span>`
          : "";
      const storyPills = (t.stories || [])
        .map((st) => `<span class="pill pill-inv">${esc(st.title)}</span>`)
        .join(" ");
      const splitTypeLabels = {
        equal_50_50: "50/50%",
        custom_pct: "Custom %",
        exact_amount: "Exact",
        shares: "Shares",
      };
      const splitPill = t.split
        ? `<span class="pill pill-shared">Split · ${esc(splitTypeLabels[t.split.split_type] || t.split.split_type)}</span>`
        : "";
      const hasLoc = t.location_lat !== null && t.location_lat !== undefined && t.location_lng !== null && t.location_lng !== undefined;
      const locPill = hasLoc
        ? (() => {
            const label = t.location_label || `${Number(t.location_lat).toFixed(4)}, ${Number(t.location_lng).toFixed(4)}`;
            const suffix =
              t.location_match_type === "same_day"
                ? " · ~day"
                : t.location_match_type === "nearby" && t.location_offset_min
                ? ` · ${t.location_offset_min}m`
                : "";
            const mapsUrl = `https://www.google.com/maps?q=${encodeURIComponent(`${t.location_lat},${t.location_lng}`)}`;
            return `<a href="${mapsUrl}" target="_blank" rel="noopener" class="pill pill-loc" title="Open in Google Maps (${esc(t.location_match_type || "match")})">📍 ${esc(label)}${esc(suffix)}</a>`;
          })()
        : "";
      const amtClass = t.category_type === "refunded"
        ? "refunded"
        : t.direction === "credit"
        ? "credit"
        : t.category_type === "investment"
        ? "investment"
        : "";
      const sign = t.direction === "credit" ? "+" : "−";
      const reviewPill = t.needs_review ? `<span class="pill pill-warn" title="${esc(t.review_reason || "Needs review")}">Needs Review</span>` : "";
      const canModify = isJoint || t.owner_user_id === state.user?.id;
      const typeForm = canModify
        ? `<form class="txn-type-form" data-type-form="${t.id}" style="display:inline-flex;gap:4px;align-items:center;flex-wrap:wrap">
             <select name="direction" class="month-input" style="padding:4px 6px;font-size:0.78rem" aria-label="Debit or Credit">
               <option value="debit" ${t.direction === "debit" ? "selected" : ""}>Debit (−)</option>
               <option value="credit" ${t.direction === "credit" ? "selected" : ""}>Credit (+)</option>
             </select>
             <select name="category_type" class="month-input" style="padding:4px 6px;font-size:0.78rem" aria-label="Transaction type">
               <option value="expense" ${t.category_type === "expense" ? "selected" : ""}>Expense</option>
               <option value="credit" ${t.category_type === "credit" ? "selected" : ""}>Credit (Non-Income)</option>
               <option value="income" ${t.category_type === "income" ? "selected" : ""}>Income</option>
               <option value="investment" ${t.category_type === "investment" ? "selected" : ""}>Investment</option>
               <option value="self_transfer" ${t.category_type === "self_transfer" ? "selected" : ""}>Self Transfer</option>
               <option value="settlement" ${t.category_type === "settlement" ? "selected" : ""}>Settlement</option>
               <option value="borrowed" ${t.category_type === "borrowed" ? "selected" : ""}>Borrowed</option>
               <option value="bill_payment" ${t.category_type === "bill_payment" ? "selected" : ""}>Bill Payment</option>
               <option value="refunded" ${t.category_type === "refunded" ? "selected" : ""}>Refunded</option>
             </select>
             <button type="submit" class="btn btn-ghost btn-sm">Update</button>
           </form>`
        : "";
      const editBtn = canModify
        ? `<button class="btn ${t.needs_review ? "btn-primary" : "btn-ghost"} btn-sm" data-edit-txn="${t.id}">${t.needs_review ? "Review" : "Edit"}</button>`
        : "";
      const storyBtn = `<button class="btn btn-ghost btn-sm" data-add-story="${t.id}">+ Story</button>`;
      const splitActionBtn = canModify
        ? `<button class="btn ${t.split ? "btn-ghost" : "btn-primary"} btn-sm" data-open-split="${t.id}">${t.split ? "Edit Split" : "+ Split"}</button>`
        : "";
      const noteBtn = canModify
        ? `<button class="btn btn-ghost btn-sm" data-edit-note="${t.id}">${t.notes ? "Edit Note" : "+ Note"}</button>`
        : "";
      const labelPlaceBtn = hasLoc ? `<button class="btn btn-ghost btn-sm" data-label-place="${t.id}">Label Place</button>` : "";
      const shareBtn = t.can_toggle_share && t.category_type !== "self_transfer" && t.category_type !== "settlement" && t.category_type !== "refunded" && t.category_type !== "borrowed"
        ? t.is_shared
          ? `<button class="btn btn-ghost btn-sm" data-share="${t.id}">Home Split</button><button class="btn btn-ghost btn-sm" data-unshare="${t.id}">Make Private</button>`
          : `<button class="btn btn-ghost btn-sm" data-share="${t.id}">Mark as Home</button>`
        : "";
      const noteLine = t.notes
        ? `<div class="txn-note">📝 ${esc(t.notes)}</div>`
        : "";
      return `${dividerHtml}
      <div class="txn-item">
        <div class="txn-top">
          <div class="txn-main">
            <div class="txn-title">${esc(t.merchant)} ${scopePill} ${typePill} ${reviewPill} ${splitPill} ${storyPills} ${locPill}</div>
            <div class="txn-meta">${timeLabel ? `<strong class="txn-time">${esc(timeLabel)}</strong> · ` : ""}${cardLabel} · ${esc(t.category)}${t.description && t.description !== t.merchant ? ` · ${esc(t.description)}` : ""}</div>
            ${noteLine}
          </div>
          <div class="txn-right">
            <div class="txn-amt ${amtClass}">${sign}${money(t.amount, t.currency)}</div>
            <button type="button" class="btn btn-ghost btn-sm txn-more-btn" data-toggle-actions aria-label="Actions">⋯</button>
          </div>
        </div>
        <div class="txn-actions">
          ${editBtn}
          ${splitActionBtn}
          ${noteBtn}
          ${typeForm}
          ${storyBtn}
          ${labelPlaceBtn}
          ${shareBtn}
        </div>
      </div>`;
    })
    .join("");

  $$("[data-open-split]", box).forEach((btn) => {
    btn.onclick = () => {
      const txn = items.find((x) => Number(x.id) === Number(btn.dataset.openSplit));
      if (txn) openTxnSplitModal(txn);
    };
  });
  $$("[data-edit-note]", box).forEach((btn) => {
    btn.onclick = () => {
      const txn = items.find((x) => Number(x.id) === Number(btn.dataset.editNote));
      if (txn) openTxnNoteModal(txn);
    };
  });

  $$("[data-label-place]", box).forEach((btn) => {
    btn.onclick = () => {
      const txn = items.find((x) => Number(x.id) === Number(btn.dataset.labelPlace));
      if (txn) openLabelPlaceModal(txn);
    };
  });

  $$("[data-toggle-actions]", box).forEach((btn) => {
    btn.onclick = () => btn.closest(".txn-item").classList.toggle("expanded");
  });

  $$("[data-edit-txn]", box).forEach((btn) => {
    btn.onclick = () => {
      const txn = items.find((x) => Number(x.id) === Number(btn.dataset.editTxn));
      if (txn) openEditTxnModal(txn);
    };
  });

  $$("[data-type-form]", box).forEach((form) => {
    const dirSel = form.querySelector('select[name="direction"]');
    const typeSel = form.querySelector('select[name="category_type"]');
    if (typeSel && dirSel) {
      typeSel.onchange = () => {
        const def = TXN_TYPE_DEFAULTS[typeSel.value];
        if (def && def.direction) dirSel.value = def.direction;
      };
    }
    form.onsubmit = async (e) => {
      e.preventDefault();
      const tid = Number(form.dataset.typeForm);
      const fd = new FormData(form);
      const nextType = String(fd.get("category_type") || "");
      const nextDir = String(fd.get("direction") || "");
      const body = { category_type: nextType, direction: nextDir };
      if (nextType === "settlement") {
        const other = state.users.find((u) => u.id !== state.user?.id);
        if (other) body.settlement_to_user_id = other.id;
      }
      await api(`/api/transactions/${tid}/category-type`, { method: "POST", body });
      toast(`Updated: ${nextDir} · ${nextType.replace("_", " ")}`);
      await renderTransactions();
    };
  });

  $$("[data-add-story]", box).forEach((btn) => {
    btn.onclick = () => openAttachToStoryModal(Number(btn.dataset.addStory));
  });

  $$("[data-share]", box).forEach((btn) => {
    btn.onclick = () => {
      const txn = items.find((x) => Number(x.id) === Number(btn.dataset.share));
      openShareModal(Number(btn.dataset.share), txn);
    };
  });
  $$("[data-unshare]", box).forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/transactions/${btn.dataset.unshare}/share`, {
        method: "POST",
        body: { is_shared: false },
      });
      toast("Moved back to private");
      await renderTransactions();
    };
  });
}

async function renderSplits() {
  const qs = new URLSearchParams();
  if (state.splitsPeriod === "month") qs.set("month", state.month);
  else qs.set("month", "all");
  const data = await api(`/api/splits?${qs.toString()}`);
  const st = data.stats || {};
  const net = Number(st.my_net || 0);
  const netEl = $("#splits-stat-net");
  const netSub = $("#splits-stat-net-sub");
  const sumCard = $("#splits-summary-card");
  netEl.textContent = (net > 0 ? "+" : net < 0 ? "−" : "") + money(Math.abs(net));
  netEl.style.color = net < -0.01 ? "var(--danger)" : net > 0.01 ? "var(--accent)" : "";
  if (sumCard) {
    sumCard.classList.toggle("owe", net < -0.01);
    sumCard.classList.toggle("owed", net > 0.01);
  }
  netSub.textContent = net > 0.01 ? "Owed to you" : net < -0.01 ? "You owe" : "All settled";
  const carriedTxt = Number(st.carried_over_count || 0) > 0 ? ` · ${st.carried_over_count} carried over` : "";
  const volSub = $("#splits-stat-vol-sub");
  if (volSub) volSub.textContent = `${st.unsettled_count || 0} open / ${st.split_count || 0} total · ${money(st.total_volume || 0)}${carriedTxt}`;

  const settleBox = $("#splits-settle-box");
  if ((data.settle_lines || []).length > 0) {
    settleBox.innerHTML = data.settle_lines
      .map((s) => {
        const iOwe = Number(s.from_user_id) === Number(state.user?.id);
        return `<div style="color:${iOwe ? "var(--danger)" : "var(--accent)"}">${esc(s.summary)} ${money(s.amount)}</div>`;
      })
      .join("");
  } else {
    settleBox.innerHTML = `<span class="muted">All even.</span>`;
  }

  const splitTypeLabels = {
    equal_50_50: "50/50%",
    custom_pct: "Custom %",
    exact_amount: "Exact",
    shares: "Shares",
  };
  const list = $("#splits-list");
  const splits = data.splits || [];
  if (!splits.length) {
    list.innerHTML = `<div class="card center muted small">No splits here. Tap <strong>+ Add Split</strong> or open any transaction.</div>`;
    return;
  }

  list.innerHTML = splits
    .map((sp) => {
      const partHtml = (sp.participants || [])
        .map((p) => {
          const hint =
            sp.split_type === "custom_pct"
              ? ` (${p.input_value}%)`
              : sp.split_type === "shares"
              ? ` (${p.input_value} sh)`
              : "";
          return `<span class="pill pill-private">${esc(p.display_name)}: ${money(p.owed_amount, sp.currency)}${hint}</span>`;
        })
        .join(" ");
      const iOweRow = Number(sp.impact_from_user_id) === Number(state.user?.id);
      const compactDelta = sp.is_settled
        ? `<span class="split-row-delta muted">Settled</span>`
        : Number(sp.impact_amount || 0) > 0.01
        ? `<span class="split-row-delta ${iOweRow ? "owe" : "owed"}">${iOweRow ? "−" : "+"}${money(sp.impact_amount, sp.currency)}</span>`
        : `<span class="split-row-delta warn">₹0</span>`;
      const titleText = sp.note || sp.merchant;
      const shortDate = (sp.txn_date || "").slice(5);
      const carryTag = sp.carried_over ? ` · <span class="split-carry">carried</span>` : "";
      const payerMismatch =
        sp.owner_user_id && sp.paid_by_user_id && Number(sp.owner_user_id) !== Number(sp.paid_by_user_id)
          ? ` · Acct: ${esc(sp.owner_name || "other")}`
          : "";
      return `
      <details class="split-row${sp.is_settled ? " is-settled" : ""}">
        <summary class="split-row-summary">
          <div class="split-row-left">
            <span class="split-row-title">${esc(titleText)}</span>
            <span class="split-row-meta">${esc(shortDate)} · ${esc(sp.paid_by_name)}${carryTag}</span>
          </div>
          <div class="split-row-right">
            ${compactDelta}
            <span class="split-row-total">${money(sp.total_amount, sp.currency)}</span>
          </div>
        </summary>
        <div class="split-row-body">
          <div class="muted small">${esc(sp.txn_date)}${sp.txn_time ? ` ${esc(sp.txn_time)}` : ""} · ${esc(sp.merchant)} · ${esc(sp.account_name)}${sp.account_identifier ? ` ••${esc(sp.account_identifier)}` : ""} · ${esc(splitTypeLabels[sp.split_type] || sp.split_type)}${payerMismatch}</div>
          ${sp.txn_notes && sp.txn_notes !== sp.note ? `<div class="txn-note">💬 ${esc(sp.txn_notes)}</div>` : ""}
          <div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:6px">${partHtml}</div>
          ${
            sp.can_edit
              ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">
                   <button class="btn btn-ghost btn-sm" data-settle-split-row="${sp.transaction_id}" data-next-settled="${sp.is_settled ? "0" : "1"}">${sp.is_settled ? "Reopen" : "Mark Settled"}</button>
                   <button class="btn btn-ghost btn-sm" data-edit-split-row="${sp.transaction_id}">Edit</button>
                   <button class="btn btn-danger btn-sm" data-del-split-row="${sp.transaction_id}">Remove</button>
                 </div>`
              : ""
          }
        </div>
      </details>`;
    })
    .join("");

  $$("[data-settle-split-row]", list).forEach((btn) => {
    btn.onclick = async () => {
      const nextSettled = btn.dataset.nextSettled === "1";
      await api(`/api/transactions/${btn.dataset.settleSplitRow}/split/settle`, {
        method: "POST",
        body: { is_settled: nextSettled },
      });
      toast(nextSettled ? "Marked split settled" : "Reopened split");
      await renderSplits();
    };
  });

  $$("[data-edit-split-row]", list).forEach((btn) => {
    btn.onclick = () => {
      const sp = splits.find((x) => Number(x.transaction_id) === Number(btn.dataset.editSplitRow));
      if (!sp) return;
      openTxnSplitModal({
        id: sp.transaction_id,
        merchant: sp.merchant,
        amount: sp.total_amount,
        currency: sp.currency,
        owner_user_id: sp.paid_by_user_id,
        notes: sp.txn_notes,
        split: sp,
      });
    };
  });
  $$("[data-del-split-row]", list).forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/transactions/${btn.dataset.delSplitRow}/split`, { method: "DELETE" });
      toast("Removed from Splits (transaction kept)");
      await renderSplits();
    };
  });
}

async function openPickTransactionForSplitModal() {
  let searchTimer = null;
  openModal(
    "Add Transaction to Splits",
    `<form class="form-stack">
       <label>Search by merchant, amount, date, card, or note
         <input id="split-txn-search" type="search" placeholder="e.g. 1500, groceries, dinner, 1234..." autofocus autocomplete="off" />
       </label>
       <div id="split-txn-results" style="max-height:280px;overflow-y:auto;border:1px solid var(--border);border-radius:10px;background:var(--bg);padding:4px;display:flex;flex-direction:column;gap:4px">
         <div class="muted small center" style="padding:12px">Loading...</div>
       </div>
     </form>`
  );
  const resultsBox = $("#split-txn-results");
  const searchInput = $("#split-txn-search");
  const loadMatches = async (q) => {
    const qs = new URLSearchParams({ scope: "all", limit: "30" });
    if (q) qs.set("q", q);
    const res = await api(`/api/transactions?${qs.toString()}`);
    const txns = res.transactions || [];
    if (!txns.length) {
      resultsBox.innerHTML = `<div class="muted small center" style="padding:12px">No matching transactions.</div>`;
      return;
    }
    resultsBox.innerHTML = txns
      .map(
        (t) => `
        <button type="button" data-pick-split-txn="${t.id}" style="text-align:left;width:100%;border:1px solid transparent;border-radius:8px;padding:8px 10px;cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:8px;background:var(--surface);color:var(--text)">
          <div style="min-width:0;flex:1">
            <div style="font-weight:600;font-size:0.88rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(t.merchant)} ${t.split ? `<span class="pill pill-shared">In Split</span>` : ""}</div>
            <div class="muted small">${esc(t.txn_date)} · ${esc(t.account_name)}${t.account_identifier ? ` ••${esc(t.account_identifier)}` : ""}</div>
          </div>
          <strong style="white-space:nowrap;font-size:0.88rem">${money(t.amount, t.currency)}</strong>
        </button>`
      )
      .join("");
    $$("[data-pick-split-txn]", resultsBox).forEach((btn) => {
      btn.onclick = () => {
        const txn = txns.find((x) => Number(x.id) === Number(btn.dataset.pickSplitTxn));
        if (txn) openTxnSplitModal(txn);
      };
    });
  };
  searchInput.oninput = () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadMatches(searchInput.value.trim()), 150);
  };
  await loadMatches("");
}

function openTxnSplitModal(txn) {
  const total = Number(txn.amount || 0);
  const cur = txn.currency || state.currency;
  const ex = txn.split || null;
  const initType = ex?.split_type || "equal_50_50";
  const initPayer = ex?.paid_by_user_id ?? txn.owner_user_id ?? state.user?.id;
  const existingMap = new Map((ex?.participants || []).map((p) => [Number(p.user_id), p]));
  const allUsers = state.users || [];
  const defaultIncluded = existingMap.size > 0 ? new Set(existingMap.keys()) : new Set(allUsers.map((u) => Number(u.id)));

  const payerOpts = allUsers
    .map((u) => `<option value="${u.id}" ${Number(u.id) === Number(initPayer) ? "selected" : ""}>${esc(u.display_name || u.username)}</option>`)
    .join("");

  const userRowsHtml = allUsers
    .map((u, idx) => {
      const uid = Number(u.id);
      const prev = existingMap.get(uid);
      const checked = defaultIncluded.has(uid) ? "checked" : "";
      let initVal = "";
      if (prev) {
        initVal = prev.input_value;
      } else if (initType === "custom_pct") {
        initVal = Math.round((100 / Math.max(1, allUsers.length)) * 100) / 100;
      } else if (initType === "exact_amount") {
        initVal = idx === allUsers.length - 1
          ? Math.max(0, total - Math.round((total / Math.max(1, allUsers.length)) * 100) / 100 * (allUsers.length - 1)).toFixed(2)
          : (Math.round((total / Math.max(1, allUsers.length)) * 100) / 100).toFixed(2);
      } else {
        initVal = 1;
      }
      return `
      <div class="split-part-row" data-part-row="${uid}">
        <label style="flex-direction:row;align-items:center;gap:8px;flex:1;color:var(--text);font-weight:600;cursor:pointer">
          <input type="checkbox" class="split-part-check" data-uid="${uid}" ${checked} style="width:auto" />
          ${esc(u.display_name || u.username)} owes
        </label>
        <input type="number" step="0.01" min="0" class="split-part-val" data-uid="${uid}" value="${initVal}" style="width:110px" />
        <span class="split-part-preview muted small" data-preview-uid="${uid}" style="min-width:90px;text-align:right;font-variant-numeric:tabular-nums"></span>
      </div>`;
    })
    .join("");

  const quickBtns = allUsers.length === 2
    ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin:2px 0 4px">
         <button type="button" class="btn btn-ghost btn-sm" id="ts-q-equal">50 / 50</button>
         <button type="button" class="btn btn-ghost btn-sm" id="ts-q-u0">100% for ${esc(allUsers[0].display_name || allUsers[0].username)}</button>
         <button type="button" class="btn btn-ghost btn-sm" id="ts-q-u1">100% for ${esc(allUsers[1].display_name || allUsers[1].username)}</button>
       </div>`
    : "";

  openModal(
    ex ? `Edit Split: ${txn.merchant}` : `Split Transaction: ${txn.merchant}`,
    `<p class="muted small" style="margin-top:0">Total: <strong>${money(total, cur)}</strong></p>
     <form id="txn-split-form" class="form-stack">
       <div class="grid-2">
         <label>1. Who paid the full amount?
           <select name="paid_by_user_id" id="ts-payer">${payerOpts}</select>
         </label>
         <label>Split Type
           <select name="split_type" id="ts-type">
             <option value="equal_50_50" ${initType === "equal_50_50" ? "selected" : ""}>50/50% (Equal)</option>
             <option value="custom_pct" ${initType === "custom_pct" ? "selected" : ""}>Custom %</option>
             <option value="exact_amount" ${initType === "exact_amount" ? "selected" : ""}>Exact Amount</option>
             <option value="shares" ${initType === "shares" ? "selected" : ""}>By Shares (e.g. 2 vs 1)</option>
           </select>
         </label>
       </div>
       ${quickBtns}
       <div id="ts-participants" class="stack-sm" style="margin:2px 0">${userRowsHtml}</div>
       <div id="ts-validation" class="small" style="font-weight:600"></div>
       <div id="ts-impact" class="settlement-highlight small" style="margin-top:2px"></div>
       <label>Split Note (optional) <input name="note" value="${esc(ex?.note || "")}" placeholder="e.g. Dinner for anniversary, extra appetizer" /></label>
       <div class="row-actions" style="justify-content:space-between;flex-wrap:wrap">
         ${ex ? `<button type="button" id="ts-remove" class="btn btn-danger btn-sm">Remove from Split</button>` : `<span></span>`}
         <div style="display:flex;gap:8px">
           <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
           <button type="submit" id="ts-submit" class="btn btn-primary">Save Split</button>
         </div>
       </div>
     </form>`
  );

  const typeSel = $("#ts-type");
  const payerSel = $("#ts-payer");
  const valEl = $("#ts-validation");
  const impactEl = $("#ts-impact");
  const submitBtn = $("#ts-submit");

  const resetDefaultsForType = (t) => {
    const active = $$(".split-part-check").filter((c) => c.checked);
    const n = Math.max(1, active.length);
    active.forEach((chk, i) => {
      const inp = $(`.split-part-val[data-uid="${chk.dataset.uid}"]`);
      if (!inp) return;
      if (t === "custom_pct") {
        inp.value = i === n - 1 ? (100 - Math.round((100 / n) * 100) / 100 * (n - 1)).toFixed(2) : (Math.round((100 / n) * 100) / 100).toFixed(2);
      } else if (t === "exact_amount") {
        const each = Math.round((total / n) * 100) / 100;
        inp.value = i === n - 1 ? (total - each * (n - 1)).toFixed(2) : each.toFixed(2);
      } else if (t === "shares") {
        inp.value = "1";
      }
    });
  };

  const recalc = () => {
    const t = typeSel.value;
    const checks = $$(".split-part-check");
    const active = checks.filter((c) => c.checked);
    checks.forEach((c) => {
      const inp = $(`.split-part-val[data-uid="${c.dataset.uid}"]`);
      const prev = $(`.split-part-preview[data-preview-uid="${c.dataset.uid}"]`);
      inp.disabled = !c.checked || t === "equal_50_50";
      inp.style.display = t === "equal_50_50" ? "none" : "block";
      if (!c.checked && prev) prev.textContent = "—";
    });
    if (!active.length) {
      valEl.textContent = "Select at least one person.";
      valEl.style.color = "var(--danger)";
      submitBtn.disabled = true;
      return;
    }
    let ok = true;
    if (t === "equal_50_50") {
      const each = total / active.length;
      active.forEach((c) => {
        $(`.split-part-preview[data-preview-uid="${c.dataset.uid}"]`).textContent = money(each, cur);
      });
      valEl.textContent = `Equal split: ${(100 / active.length).toFixed(1)}% each`;
      valEl.style.color = "var(--accent)";
    } else if (t === "custom_pct") {
      let sum = 0;
      active.forEach((c) => {
        const v = Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0);
        sum += v;
        $(`.split-part-preview[data-preview-uid="${c.dataset.uid}"]`).textContent = money(total * (v / 100), cur);
      });
      ok = Math.abs(sum - 100) <= 0.05;
      valEl.textContent = `Total: ${sum.toFixed(2)}%` + (ok ? " ✓" : " (must equal 100%)");
      valEl.style.color = ok ? "var(--accent)" : "var(--danger)";
    } else if (t === "exact_amount") {
      let sum = 0;
      active.forEach((c) => {
        const v = Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0);
        sum += v;
        $(`.split-part-preview[data-preview-uid="${c.dataset.uid}"]`).textContent = `${total > 0 ? ((v / total) * 100).toFixed(1) : 0}%`;
      });
      const rem = total - sum;
      ok = Math.abs(rem) <= 0.05;
      valEl.textContent = ok ? `Exact total matches ${money(total, cur)} ✓` : `Remaining: ${money(rem, cur)} (must equal ${money(0, cur)})`;
      valEl.style.color = ok ? "var(--accent)" : "var(--danger)";
    } else if (t === "shares") {
      let sum = 0;
      active.forEach((c) => {
        sum += Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0);
      });
      ok = sum > 0;
      active.forEach((c) => {
        const v = Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0);
        $(`.split-part-preview[data-preview-uid="${c.dataset.uid}"]`).textContent = sum > 0 ? money(total * (v / sum), cur) : money(0, cur);
      });
      valEl.textContent = ok ? `Total shares: ${sum}` : "Total shares must be > 0";
      valEl.style.color = ok ? "var(--accent)" : "var(--danger)";
    }
    submitBtn.disabled = !ok;
    if (impactEl) {
      if (!ok) {
        impactEl.style.display = "none";
      } else {
        const payerId = Number(payerSel.value);
        const payerName = (allUsers.find((u) => Number(u.id) === payerId) || {}).display_name || "Payer";
        const owedByUid = new Map();
        if (t === "equal_50_50") {
          active.forEach((c) => owedByUid.set(Number(c.dataset.uid), total / active.length));
        } else if (t === "custom_pct") {
          active.forEach((c) => owedByUid.set(Number(c.dataset.uid), total * (Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0) / 100)));
        } else if (t === "exact_amount") {
          active.forEach((c) => owedByUid.set(Number(c.dataset.uid), Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0)));
        } else if (t === "shares") {
          const sumSh = active.reduce((s, c) => s + Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0), 0);
          active.forEach((c) => owedByUid.set(Number(c.dataset.uid), sumSh > 0 ? total * (Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0) / sumSh) : 0));
        }
        const owesLines = [];
        for (const u of allUsers) {
          const uid = Number(u.id);
          if (uid === payerId) continue;
          const owed = owedByUid.get(uid) || 0;
          if (owed > 0.01) owesLines.push(`${u.display_name || u.username} owes ${payerName} ${money(owed, cur)}`);
        }
        impactEl.style.display = "block";
        if (owesLines.length) {
          const iOweAny = Number(payerId) !== Number(state.user?.id) && (owedByUid.get(Number(state.user?.id)) || 0) > 0.01;
          impactEl.style.background = iOweAny ? "var(--danger-soft)" : "var(--accent-soft)";
          impactEl.style.color = iOweAny ? "var(--danger)" : "var(--accent)";
          impactEl.textContent = `Net impact: ${owesLines.join(" · ")}`;
        } else {
          impactEl.style.background = "var(--warn-soft)";
          impactEl.style.color = "var(--warn)";
          impactEl.textContent = `Net impact: ₹0.00 owed (${payerName} paid 100% of their own share — check "Paid By")`;
        }
      }
    }
  };

  typeSel.onchange = () => {
    resetDefaultsForType(typeSel.value);
    recalc();
  };
  payerSel.onchange = recalc;
  const qEqual = $("#ts-q-equal");
  const qU0 = $("#ts-q-u0");
  const qU1 = $("#ts-q-u1");
  const applyOneUserAll = (targetUid) => {
    typeSel.value = "custom_pct";
    $$(".split-part-check").forEach((c) => {
      c.checked = true;
      const inp = $(`.split-part-val[data-uid="${c.dataset.uid}"]`);
      if (inp) inp.value = Number(c.dataset.uid) === Number(targetUid) ? "100" : "0";
    });
    recalc();
  };
  if (qEqual) {
    qEqual.onclick = () => {
      typeSel.value = "equal_50_50";
      $$(".split-part-check").forEach((c) => { c.checked = true; });
      recalc();
    };
  }
  if (qU0 && allUsers[0]) qU0.onclick = () => applyOneUserAll(allUsers[0].id);
  if (qU1 && allUsers[1]) qU1.onclick = () => applyOneUserAll(allUsers[1].id);
  $$(".split-part-check, .split-part-val").forEach((el) => {
    el.oninput = recalc;
    el.onchange = recalc;
  });
  recalc();

  const rmBtn = $("#ts-remove");
  if (rmBtn) {
    rmBtn.onclick = async () => {
      await api(`/api/transactions/${txn.id}/split`, { method: "DELETE" });
      closeModal();
      toast("Removed from Splits");
      if (state.tab === "splits") await renderSplits();
      else await renderTransactions();
    };
  }

  $("#txn-split-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const t = typeSel.value;
    const participants = $$(".split-part-check")
      .filter((c) => c.checked)
      .map((c) => ({
        user_id: Number(c.dataset.uid),
        value: t === "equal_50_50" ? 0 : Number($(`.split-part-val[data-uid="${c.dataset.uid}"]`).value || 0),
      }));
    try {
      await api(`/api/transactions/${txn.id}/split`, {
        method: "POST",
        body: {
          split_type: t,
          paid_by_user_id: Number(fd.get("paid_by_user_id")),
          note: String(fd.get("note") || "").trim(),
          participants,
        },
      });
      closeModal();
      toast("Split saved");
      if (state.tab === "splits") await renderSplits();
      else await renderTransactions();
    } catch (err) {
      toast(err.message);
    }
  };
}

function openTxnNoteModal(txn) {
  openModal(
    `Note: ${txn.merchant}`,
    `<p class="muted small">${esc(txn.txn_date)} · ${money(txn.amount, txn.currency)}</p>
     <form id="txn-note-form" class="form-stack">
       <label>Transaction Note
         <textarea name="note" rows="3" maxlength="500" placeholder="Add context (e.g. reimbursed later, warranty ref, ordered for parents...)" autofocus>${esc(txn.notes || "")}</textarea>
       </label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Save Note</button>
       </div>
     </form>`
  );
  $("#txn-note-form").onsubmit = async (e) => {
    e.preventDefault();
    const note = String(new FormData(e.target).get("note") || "").trim();
    try {
      await api(`/api/transactions/${txn.id}/note`, { method: "POST", body: { note } });
      closeModal();
      toast(note ? "Note saved" : "Note cleared");
      await renderTransactions();
    } catch (err) {
      toast(err.message);
    }
  };
}

async function renderStories() {
  const res = await api("/api/stories");
  const stories = res.stories || [];
  const box = $("#story-list");
  if (!stories.length) {
    box.innerHTML = `<div class="card center muted">No stories yet. Click <strong>+ New Story</strong> (e.g. "Buy TV for parents") to group related debits &amp; reimbursements.</div>`;
    return;
  }
  box.innerHTML = stories
    .map((s) => {
      const netCls = s.net >= 0 ? "credit" : "";
      const netSign = s.net > 0 ? "+" : "";
      const entries = (s.transactions || []).length
        ? s.transactions
            .map(
              (t) => `
              <div class="kv-row" style="align-items:center;gap:8px">
                <div>
                  <strong>${esc(t.merchant)}</strong>
                  <span class="muted small"> · ${esc(t.txn_date)} · ${esc(t.account_name)}${t.account_identifier ? ` ••${esc(t.account_identifier)}` : ""}</span>
                  ${t.story_note ? `<div class="small" style="color:var(--accent)">${esc(t.story_note)}</div>` : ""}
                </div>
                <div style="display:flex;align-items:center;gap:8px;white-space:nowrap">
                  <strong class="${t.direction === "credit" ? "credit" : ""}">${t.direction === "credit" ? "+" : "−"}${money(t.amount, t.currency)}</strong>
                  <button class="btn btn-ghost btn-sm" data-rm-story-txn="${s.id}:${t.id}" title="Remove from story">✕</button>
                </div>
              </div>`
            )
            .join("")
        : `<p class="muted small" style="margin:6px 0">No transactions linked yet. Click <strong>+ Add Transaction</strong> below or <strong>+ Story</strong> from the Transactions tab.</p>`;
      return `
      <div class="card">
        <div class="card-head" style="flex-wrap:wrap">
          <div>
            <h3 style="margin:0;display:inline-flex;align-items:center;gap:8px;flex-wrap:wrap">
              ${esc(s.title)}
              <span class="pill ${s.status === "settled" ? "pill-shared" : "pill-warn"}">${s.status === "settled" ? "Settled" : "Open"}</span>
              <span class="pill ${s.is_shared ? "pill-shared" : "pill-private"}">${s.is_shared ? "Shared" : "Private"}</span>
              ${s.exclude_from_totals ? `<span class="pill pill-warn">Excluded from totals</span>` : ""}
            </h3>
            ${s.notes ? `<div class="muted small" style="margin-top:4px">${esc(s.notes)}</div>` : ""}
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button class="btn btn-primary btn-sm" data-story-add-txn="${s.id}">+ Add Transaction</button>
            ${
              s.can_edit
                ? `<button class="btn btn-ghost btn-sm" data-story-excl="${s.id}" data-next-excl="${s.exclude_from_totals ? "0" : "1"}">${s.exclude_from_totals ? "Include in Totals" : "Exclude from Totals"}</button>
                   <button class="btn btn-ghost btn-sm" data-story-status="${s.id}" data-next="${s.status === "open" ? "settled" : "open"}">${s.status === "open" ? "Mark Settled" : "Reopen"}</button>
                   <button class="btn btn-danger btn-sm" data-story-del="${s.id}">Delete</button>`
                : ""
            }
          </div>
        </div>
        <div class="stats-grid" style="grid-template-columns:repeat(3,minmax(0,1fr));margin-bottom:10px">
          <div class="stat-card" style="padding:10px 12px"><div class="stat-label">Total Out</div><div class="stat-value" style="font-size:1.15rem">${money(s.total_debit)}</div></div>
          <div class="stat-card" style="padding:10px 12px"><div class="stat-label">Total In</div><div class="stat-value" style="font-size:1.15rem;color:var(--accent)">${money(s.total_credit)}</div></div>
          <div class="stat-card" style="padding:10px 12px"><div class="stat-label">Net Balance</div><div class="stat-value ${netCls}" style="font-size:1.15rem">${netSign}${money(s.net)}</div></div>
        </div>
        <div>${entries}</div>
      </div>`;
    })
    .join("");

  $$("[data-rm-story-txn]", box).forEach((btn) => {
    btn.onclick = async () => {
      const [sid, tid] = btn.dataset.rmStoryTxn.split(":");
      await api(`/api/stories/${sid}/transactions/${tid}`, { method: "DELETE" });
      toast("Removed from story");
      await renderStories();
    };
  });
  $$("[data-story-add-txn]", box).forEach((btn) => {
    btn.onclick = () => openAddTxnToStoryModal(Number(btn.dataset.storyAddTxn));
  });
  $$("[data-story-excl]", box).forEach((btn) => {
    btn.onclick = async () => {
      const excl = btn.dataset.nextExcl === "1";
      await api(`/api/stories/${btn.dataset.storyExcl}`, {
        method: "PUT",
        body: { exclude_from_totals: excl },
      });
      toast(excl ? "Excluded story transactions from monthly totals & map" : "Included story transactions in monthly totals & map");
      await renderStories();
    };
  });
  $$("[data-story-status]", box).forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/stories/${btn.dataset.storyStatus}`, {
        method: "PUT",
        body: { status: btn.dataset.next },
      });
      await renderStories();
    };
  });
  $$("[data-story-del]", box).forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/stories/${btn.dataset.storyDel}`, { method: "DELETE" });
      toast("Story deleted (transactions kept)");
      await renderStories();
    };
  });
}

function openNewStoryModal(onCreated) {
  openModal(
    "New Transaction Story",
    `<form id="story-form" class="form-stack">
       <label>Story Title <input name="title" required placeholder="Buy TV for parents" /></label>
       <label>Notes (optional) <textarea name="notes" rows="2" placeholder="TV ~1.5L, reimbursed by brother &amp; dad"></textarea></label>
       <label style="flex-direction:row;align-items:center;gap:8px">
         <input name="exclude_from_totals" type="checkbox" style="width:auto" />
         Exclude linked transactions from monthly totals &amp; map (pass-through)
       </label>
       <label style="flex-direction:row;align-items:center;gap:8px">
         <input name="is_shared" type="checkbox" style="width:auto" />
         Visible to both household members
       </label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Create Story</button>
       </div>
     </form>`
  );
  $("#story-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const res = await api("/api/stories", {
      method: "POST",
      body: {
        title: fd.get("title"),
        notes: fd.get("notes"),
        exclude_from_totals: fd.get("exclude_from_totals") === "on",
        is_shared: fd.get("is_shared") === "on",
      },
    });
    closeModal();
    toast("Story created");
    if (onCreated) await onCreated(res.id);
    else await renderStories();
  };
}

async function openAttachToStoryModal(txnId) {
  const res = await api("/api/stories");
  const stories = res.stories || [];
  if (!stories.length) {
    openNewStoryModal(async (sid) => {
      await api(`/api/stories/${sid}/transactions`, {
        method: "POST",
        body: { transaction_id: txnId, note: "" },
      });
      toast("Transaction added to new story");
      await renderTransactions();
    });
    return;
  }
  const opts = stories.map((s) => `<option value="${s.id}">${esc(s.title)}</option>`).join("");
  openModal(
    "Add Transaction to Story",
    `<form id="attach-story-form" class="form-stack">
       <label>Story <select name="story_id">${opts}</select></label>
       <label>Note (optional) <input name="note" placeholder="e.g. Money received from dad" /></label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" id="btn-create-story-inline">+ New Story</button>
         <button type="submit" class="btn btn-primary">Add to Story</button>
       </div>
     </form>`
  );
  $("#btn-create-story-inline").onclick = () =>
    openNewStoryModal(async (sid) => {
      await api(`/api/stories/${sid}/transactions`, {
        method: "POST",
        body: { transaction_id: txnId, note: "" },
      });
      toast("Added to new story");
      await renderTransactions();
    });
  $("#attach-story-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api(`/api/stories/${fd.get("story_id")}/transactions`, {
      method: "POST",
      body: { transaction_id: txnId, note: fd.get("note") },
    });
    closeModal();
    toast("Added to story");
    await renderTransactions();
  };
}

async function openAddTxnToStoryModal(storyId) {
  let selectedId = null;
  let searchTimer = null;

  openModal(
    "Link Transaction to Story",
    `<form id="story-add-txn-form" class="form-stack">
       <label>Search by merchant, amount, date, card name, or last-4
         <input id="story-txn-search" type="search" placeholder="e.g. 75000, Croma, 1234, 2026-12-20..." autofocus autocomplete="off" />
       </label>
       <div id="story-txn-results" style="max-height:240px;overflow-y:auto;border:1px solid var(--border);border-radius:10px;background:var(--bg);padding:4px;display:flex;flex-direction:column;gap:4px">
         <div class="muted small center" style="padding:12px">Loading...</div>
       </div>
       <label>Note (optional) <input name="note" placeholder="e.g. Money received from brother" /></label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" id="story-link-submit" class="btn btn-primary" disabled>Link Transaction</button>
       </div>
     </form>`
  );

  const resultsBox = $("#story-txn-results");
  const submitBtn = $("#story-link-submit");
  const searchInput = $("#story-txn-search");

  const loadMatches = async (query) => {
    const qs = new URLSearchParams({ scope: "all", limit: "30" });
    if (query) qs.set("q", query);
    const res = await api(`/api/transactions?${qs.toString()}`);
    const txns = res.transactions || [];
    if (!txns.length) {
      resultsBox.innerHTML = `<div class="muted small center" style="padding:12px">No matching transactions.</div>`;
      return;
    }
    resultsBox.innerHTML = txns
      .map((t) => {
        const isSel = Number(t.id) === Number(selectedId);
        const sign = t.direction === "credit" ? "+" : "−";
        const bg = isSel ? "background:var(--accent-soft);border-color:var(--accent);" : "background:var(--surface);border-color:transparent;";
        return `
        <button type="button" data-pick-txn="${t.id}" style="text-align:left;width:100%;border:1px solid transparent;border-radius:8px;padding:8px 10px;cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:8px;color:var(--text);${bg}">
          <div style="min-width:0;flex:1">
            <div style="font-weight:600;font-size:0.88rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(t.merchant)}</div>
            <div class="muted small">${esc(t.txn_date)} · ${esc(t.account_name)}${t.account_identifier ? ` ••${esc(t.account_identifier)}` : ""}</div>
          </div>
          <strong class="${t.direction === "credit" ? "credit" : ""}" style="white-space:nowrap;font-size:0.88rem">${sign}${money(t.amount, t.currency)}</strong>
        </button>`;
      })
      .join("");
    $$("[data-pick-txn]", resultsBox).forEach((btn) => {
      btn.onclick = () => {
        selectedId = Number(btn.dataset.pickTxn);
        submitBtn.disabled = false;
        $$("[data-pick-txn]", resultsBox).forEach((x) => {
          const active = Number(x.dataset.pickTxn) === selectedId;
          x.style.background = active ? "var(--accent-soft)" : "var(--surface)";
          x.style.borderColor = active ? "var(--accent)" : "transparent";
        });
      };
    });
  };

  searchInput.oninput = () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadMatches(searchInput.value.trim()), 150);
  };
  await loadMatches("");

  $("#story-add-txn-form").onsubmit = async (e) => {
    e.preventDefault();
    if (!selectedId) {
      toast("Select a transaction first");
      return;
    }
    const fd = new FormData(e.target);
    await api(`/api/stories/${storyId}/transactions`, {
      method: "POST",
      body: { transaction_id: selectedId, note: fd.get("note") },
    });
    closeModal();
    toast("Transaction linked to story");
    await renderStories();
  };
}

function openShareModal(txnId, txn = null) {
  const total = txn ? Number(txn.amount) : 0;
  const cur = txn?.currency || state.currency;
  const existingExact =
    txn && txn.home_share_amount !== null && txn.home_share_amount !== undefined
      ? Number(txn.home_share_amount)
      : total || "";
  const defMode = txn?.is_shared ? (txn.split_mode || "custom") : "custom";
  openModal(
    txn?.is_shared ? "Edit Home Share Split" : "Mark as Home Expense",
    `<p class="muted small">${txn ? `<strong>${esc(txn.merchant)}</strong> · Total ${money(total, cur)}. ` : ""}Enter the exact amount that counts as a Home expense; the rest stays personal.</p>
     <form id="share-form" class="form-stack">
       <label>Split Mode
         <select name="split_mode" id="share-split-mode">
           <option value="custom" ${defMode === "custom" ? "selected" : ""}>Exact Home Amount</option>
           <option value="joint_covered" ${defMode === "joint_covered" ? "selected" : ""}>Full Amount (100% Home)</option>
           <option value="split_50_50" ${defMode === "split_50_50" ? "selected" : ""}>50/50 Split</option>
         </select>
       </label>
       <label id="share-exact-wrap">Home Amount (${esc(cur)})
         <input name="home_share_amount" id="share-exact-input" type="number" step="0.01" min="0" ${total ? `max="${total}"` : ""} value="${existingExact}" />
         <span id="share-remainder" class="muted small"></span>
       </label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Save Home Split</button>
       </div>
     </form>`
  );
  const modeSel = $("#share-split-mode");
  const exactWrap = $("#share-exact-wrap");
  const exactInput = $("#share-exact-input");
  const remEl = $("#share-remainder");
  const syncUI = () => {
    const m = modeSel.value;
    exactWrap.style.display = m === "custom" ? "flex" : "none";
    if (total > 0) {
      const homeVal = m === "joint_covered" ? total : m === "split_50_50" ? total / 2 : Number(exactInput.value || 0);
      const personalRem = Math.max(0, total - homeVal);
      remEl.textContent = `Personal remainder (hidden): ${money(personalRem, cur)}`;
    }
  };
  modeSel.onchange = syncUI;
  exactInput.oninput = syncUI;
  syncUI();

  $("#share-form").onsubmit = async (e) => {
    e.preventDefault();
    const m = modeSel.value;
    const payload = { is_shared: true, split_mode: m };
    if (m === "custom") {
      const val = Number(exactInput.value);
      if (isNaN(val) || val < 0 || (total > 0 && val > total)) {
        toast("Enter a valid amount between 0 and total");
        return;
      }
      payload.home_share_amount = val;
    }
    await api(`/api/transactions/${txnId}/share`, {
      method: "POST",
      body: payload,
    });
    closeModal();
    toast("Home share split saved");
    await renderTransactions();
  };
}

async function renderBills() {
  const [billsRes, alertsRes] = await Promise.all([
    api(`/api/bills?status=${encodeURIComponent(state.billStatus)}`),
    api("/api/alerts"),
  ]);
  const bills = billsRes.bills || [];
  const box = $("#bill-list");
  if (!bills.length) {
    box.innerHTML = `<div class="card center muted">No bills in this view.</div>`;
  } else {
    box.innerHTML = bills
      .map((b) => {
        const isOverdue = b.status !== "paid" && b.days_until_due !== null && b.days_until_due < 0;
        const statusCls = b.status === "paid" ? "paid" : isOverdue ? "overdue" : b.status === "partial" ? "partial" : "";
        let duePill = "";
        if (b.status === "paid") {
          duePill = `<span class="pill pill-shared">Paid in Full</span>`;
        } else if (isOverdue) {
          duePill = `<span class="pill pill-danger">Overdue ${Math.abs(b.days_until_due)}d</span>`;
        } else if (b.days_until_due === 0) {
          duePill = `<span class="pill pill-danger">Due Today</span>`;
        } else if (b.days_until_due !== null) {
          duePill = `<span class="pill pill-warn">Due in ${b.days_until_due}d</span>`;
        }
        const silPill = b.is_silenced
          ? `<span class="pill pill-private">Silenced${b.silenced_until !== "forever" ? ` until ${esc(b.silenced_until)}` : ""}</span>`
          : "";
        const partialPill =
          b.status === "partial"
            ? `<span class="pill pill-warn">Partial — alerts stay on</span>`
            : "";
        const minNote = b.minimum_amount_due
          ? ` · Min due ${money(b.minimum_amount_due, b.currency)} (ignored)`
          : "";
        const pct = Math.min(100, Math.round((Number(b.paid_amount) / Math.max(Number(b.total_amount_due), 1)) * 100));
        const actions =
          b.status !== "paid"
            ? `<div class="bill-actions">
                <button class="btn btn-primary btn-sm" data-bill-pay="${b.id}">Mark Total Paid</button>
                ${
                  b.is_silenced
                    ? `<button class="btn btn-ghost btn-sm" data-bill-unsilence="${b.id}">Unsilence</button>`
                    : `<button class="btn btn-ghost btn-sm" data-bill-snooze="${b.id}" data-mode="1d">Snooze 1d</button>
                       <button class="btn btn-ghost btn-sm" data-bill-snooze="${b.id}" data-mode="3d">Snooze 3d</button>
                       <button class="btn btn-danger btn-sm" data-bill-snooze="${b.id}" data-mode="forever">Silence</button>`
                }
                <button class="btn btn-ghost btn-sm" data-bill-assign="${b.id}">Reassign (${esc(b.assigned_name || "Unassigned")})</button>
              </div>`
            : "";
        return `
        <div class="bill-item ${statusCls}">
          <div class="bill-main">
            <div class="bill-title">${esc(b.biller_name)} ${duePill} ${partialPill} ${silPill}</div>
            <div class="bill-meta">
              Due ${esc(b.due_date)} · Assigned to <strong>${esc(b.assigned_name || "Unassigned")}</strong> · ${b.is_shared ? "Shared" : "Private"}${minNote}
            </div>
            ${
              Number(b.paid_amount) > 0 && b.status !== "paid"
                ? `<div class="bar-track" style="margin-top:8px"><div class="bar-fill" style="width:${pct}%"></div></div>`
                : ""
            }
          </div>
          <div class="bill-right">
            <div style="text-align:right">
              <div class="txn-amt">${money(b.remaining_due, b.currency)}</div>
              <div class="muted small">Total ${money(b.total_amount_due, b.currency)}${Number(b.paid_amount) > 0 ? ` · Paid ${money(b.paid_amount, b.currency)}` : ""}</div>
            </div>
          </div>
          ${actions}
        </div>`;
      })
      .join("");

    $$("[data-bill-pay]", box).forEach((btn) => {
      btn.onclick = async () => {
        await api(`/api/bills/${btn.dataset.billPay}/mark-paid`, { method: "POST", body: {} });
        toast("Bill marked paid in full — daily alerts stopped");
        await renderBills();
        await renderOverview();
      };
    });
    $$("[data-bill-snooze]", box).forEach((btn) => {
      btn.onclick = async () => {
        const mode = btn.dataset.mode;
        await api(`/api/bills/${btn.dataset.billSnooze}/silence`, {
          method: "POST",
          body: { mode },
        });
        toast(mode === "forever" ? "Bill reminders silenced" : `Bill snoozed (${mode})`);
        await renderBills();
      };
    });
    $$("[data-bill-unsilence]", box).forEach((btn) => {
      btn.onclick = async () => {
        await api(`/api/bills/${btn.dataset.billUnsilence}/unsilence`, { method: "POST", body: {} });
        toast("Daily reminders re-enabled");
        await renderBills();
      };
    });
    $$("[data-bill-assign]", box).forEach((btn) => {
      btn.onclick = () => {
        const opts = state.users
          .map((u) => `<option value="${u.id}">${esc(u.display_name)}</option>`)
          .join("");
        openModal(
          "Assign Payer for Daily Alerts",
          `<form id="assign-form" class="form-stack">
             <label>Who should receive daily alerts &amp; pay?
               <select name="assigned_to_user_id">${opts}</select>
             </label>
             <div class="row-actions">
               <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
               <button type="submit" class="btn btn-primary">Update Payer</button>
             </div>
           </form>`
        );
        $("#assign-form").onsubmit = async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          await api(`/api/bills/${btn.dataset.billAssign}/assign`, {
            method: "POST",
            body: { assigned_to_user_id: Number(fd.get("assigned_to_user_id")) },
          });
          closeModal();
          toast("Reassigned payer");
          await renderBills();
        };
      };
    });
  }

  const alerts = alertsRes.alerts || [];
  const unreadAlerts = alerts.filter((a) => !a.is_read);
  const readAlerts = alerts.filter((a) => a.is_read);
  const renderAlertItem = (a) => `
          <div class="alert-item ${a.is_read ? "" : "unread"}">
            <div>
              <div class="txn-title">${esc(a.title)} <span class="pill pill-private">${esc(a.delivery_status)}</span></div>
              <div class="txn-meta">${esc(a.message)}</div>
              <div class="txn-meta">${esc(a.alert_date)} · ${esc(a.created_at)}</div>
            </div>
          </div>`;

  const unreadBadge = $("#alerts-unread-badge");
  const markReadBtn = $("#btn-read-alerts");
  if (unreadAlerts.length > 0) {
    unreadBadge.textContent = String(unreadAlerts.length);
    unreadBadge.classList.remove("hidden");
    markReadBtn.classList.remove("hidden");
  } else {
    unreadBadge.classList.add("hidden");
    markReadBtn.classList.add("hidden");
  }

  $("#alerts-list").innerHTML = unreadAlerts.length
    ? unreadAlerts.map(renderAlertItem).join("")
    : `<p class="muted small" style="margin:0">No unread alerts.</p>`;

  const histDetails = $("#alerts-history-details");
  const histSummary = $("#alerts-history-summary");
  const histList = $("#alerts-history-list");
  if (readAlerts.length > 0) {
    histSummary.textContent = `Show alert history (${readAlerts.length})`;
    histList.innerHTML = readAlerts.map(renderAlertItem).join("");
    histDetails.classList.remove("hidden");
    histDetails.open = false;
  } else {
    histDetails.classList.add("hidden");
    histList.innerHTML = "";
  }
}

async function renderAccounts() {
  const data = await api(`/api/dashboard?month=${encodeURIComponent(state.month)}`);
  state.accounts = data.accounts || [];
  const userMap = Object.fromEntries(state.users.map((u) => [u.id, u.display_name || u.username]));
  $("#accounts-grid").innerHTML = state.accounts
    .map(
      (a) => {
        const ownerLabel = a.owner_type === "joint" ? "Joint" : (userMap[a.owner_user_id] || "Personal");
        const healthCls =
          a.payment_health === "green"
            ? "payment-green"
            : a.payment_health === "red"
            ? "payment-red"
            : a.payment_health === "amber"
            ? "payment-amber"
            : "";
        const payRow =
          a.account_type === "credit_card"
            ? a.last_payment_date
              ? `<div class="kv-row"><span>Last payment</span><span class="pill ${a.payment_health === "green" ? "pill-shared" : a.payment_health === "red" ? "pill-danger" : "pill-warn"}">${esc(a.last_payment_date)} (${a.days_since_payment === 0 ? "today" : `${a.days_since_payment}d ago`})</span></div>`
              : a.payment_health && a.payment_health !== "none"
              ? `<div class="kv-row"><span>Last payment</span><span class="pill ${a.payment_health === "red" ? "pill-danger" : "pill-warn"}">No payment recorded (${a.days_since_payment}d since spend)</span></div>`
              : `<div class="kv-row"><span>Last payment</span><span class="muted small">No payment recorded</span></div>`
            : "";
        const balRow =
          a.account_type === "credit_card"
            ? `${a.credit_limit !== null && a.credit_limit !== undefined ? `<div class="kv-row"><span>Credit limit</span><strong>${money(a.credit_limit, a.currency)}</strong></div>` : ""}${a.current_balance !== null && a.current_balance !== undefined ? `<div class="kv-row"><span>Available limit / bal</span><strong>${money(a.current_balance, a.currency)}</strong></div>` : ""}`
            : a.current_balance !== null && a.current_balance !== undefined
            ? `<div class="kv-row"><span>Current balance</span><strong>${money(a.current_balance, a.currency)}${a.balance_updated_at ? ` <span class="muted small">(${esc(String(a.balance_updated_at).slice(0, 10))})</span>` : ""}</strong></div>`
            : `<div class="kv-row"><span>Current balance</span><span class="muted small">Not set (helps LLM)</span></div>`;
        return `
      <div class="acct-card ${healthCls}">
        <div class="card-head" style="margin-bottom:6px">
          <h4>${esc(a.name)}</h4>
          <span class="pill ${a.owner_type === "joint" ? "pill-shared" : "pill-private"}">${esc(ownerLabel)}</span>
        </div>
        <div class="muted small">${esc(a.institution || a.account_type)} · ${esc(a.account_type)}${a.identifier ? ` · <strong>••${esc(a.identifier)}</strong>` : " · no last-4 set"}</div>
        <div style="margin-top:10px">
          <div class="kv-row"><span>Spends (${esc(state.month)})</span><strong>${money(a.spends, a.currency)}</strong></div>
          <div class="kv-row"><span>Investments</span><strong>${money(a.investments, a.currency)}</strong></div>
          <div class="kv-row"><span>Income</span><strong>${money(a.income, a.currency)}</strong></div>
          ${balRow}
          ${payRow}
        </div>
        <div style="margin-top:10px;display:flex;justify-content:flex-end;gap:6px;flex-wrap:wrap">
          ${a.account_type === "credit_card" ? `<button class="btn btn-primary btn-sm" data-mark-acct-paid="${a.id}">Mark Paid</button>` : ""}
          <button class="btn btn-ghost btn-sm" data-edit-acct="${a.id}">Edit / Balance</button>
        </div>
      </div>`;
      }
    )
    .join("");
  $$("[data-mark-acct-paid]").forEach((btn) => {
    btn.onclick = () => openMarkCardPaidModal(Number(btn.dataset.markAcctPaid));
  });
  $$("[data-edit-acct]").forEach((btn) => {
    btn.onclick = () => openEditAccountModal(Number(btn.dataset.editAcct));
  });
}

function openMarkCardPaidModal(acctId) {
  const a = state.accounts.find((x) => x.id === acctId);
  if (!a) return;
  const today = new Date().toISOString().slice(0, 10);
  openModal(
    `Mark Paid: ${a.name}`,
    `<p class="muted small">Records a manual bill payment for <strong>${esc(a.name)}</strong>${a.identifier ? ` (••${esc(a.identifier)})` : ""}, resets its payment health to <strong>green</strong>, and marks any pending bills on this card as paid.</p>
     <form id="mark-card-paid-form" class="form-stack">
       <label>Payment Date <input name="paid_date" type="date" required value="${today}" /></label>
       <label>Amount Paid (${esc(a.currency || state.currency)}) <input name="amount" type="number" step="0.01" min="0.01" required placeholder="e.g. 5000.00" autofocus /></label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Mark Paid</button>
       </div>
     </form>`
  );
  $("#mark-card-paid-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const amount = Number(fd.get("amount"));
    const paidDate = String(fd.get("paid_date") || "").trim();
    if (!paidDate || !(amount > 0)) {
      toast("Enter both a valid payment date and amount paid");
      return;
    }
    try {
      await api(`/api/accounts/${acctId}/mark-paid`, {
        method: "POST",
        body: { paid_date: paidDate, amount },
      });
      closeModal();
      toast(`${a.name} marked paid (${money(amount, a.currency || state.currency)})`);
      await renderAccounts();
    } catch (err) {
      toast(err.message);
    }
  };
}

function openEditAccountModal(acctId) {
  const a = state.accounts.find((x) => x.id === acctId);
  if (!a) return;
  const currentOwnerVal = a.owner_type === "joint" ? "joint" : `user:${a.owner_user_id}`;
  const ownerOptions =
    `<option value="joint" ${currentOwnerVal === "joint" ? "selected" : ""}>Joint (shared by default)</option>` +
    state.users
      .map(
        (u) =>
          `<option value="user:${u.id}" ${currentOwnerVal === `user:${u.id}` ? "selected" : ""}>Personal — ${esc(u.display_name || u.username)}</option>`
      )
      .join("");
  openModal(
    `Edit Account / Card`,
    `<form id="edit-acct-form" class="form-stack">
       <label>Custom Card / Account Name <input name="name" required value="${esc(a.name)}" placeholder="Card A" /></label>
       <div class="grid-2">
         <label>Institution <input name="institution" value="${esc(a.institution || "")}" placeholder="HDFC Bank" /></label>
         <label>Last 4 Digits / ID <input name="identifier" value="${esc(a.identifier || "")}" placeholder="1234" /></label>
       </div>
       <div class="grid-2">
         <label>Type
           <select name="account_type">
             <option value="bank" ${a.account_type === "bank" ? "selected" : ""}>Bank Account</option>
             <option value="credit_card" ${a.account_type === "credit_card" ? "selected" : ""}>Credit Card</option>
             <option value="investment" ${a.account_type === "investment" ? "selected" : ""}>Investment / Demat</option>
             <option value="wallet" ${a.account_type === "wallet" ? "selected" : ""}>Wallet</option>
           </select>
         </label>
         <label>Ownership
           <select name="owner_choice">${ownerOptions}</select>
         </label>
       </div>
       <div class="grid-2">
         <label>Current Balance / Avail Limit (optional) <input name="current_balance" type="number" step="0.01" value="${a.current_balance !== null && a.current_balance !== undefined ? esc(String(a.current_balance)) : ""}" placeholder="e.g. 7258.00" /></label>
         <label>Credit Limit (cards only) <input name="credit_limit" type="number" step="0.01" value="${a.credit_limit !== null && a.credit_limit !== undefined ? esc(String(a.credit_limit)) : ""}" placeholder="e.g. 50000.00" /></label>
       </div>
       <label style="flex-direction:row;align-items:center;gap:8px;">
         <input name="apply_to_existing" type="checkbox" checked style="width:auto" />
         Update ownership &amp; default visibility on existing transactions for this card
       </label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Save Changes</button>
       </div>
     </form>`
  );
  $("#edit-acct-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const choice = String(fd.get("owner_choice") || "joint");
    const isJoint = choice === "joint";
    await api(`/api/accounts/${acctId}`, {
      method: "PUT",
      body: {
        name: fd.get("name"),
        institution: fd.get("institution"),
        identifier: fd.get("identifier"),
        account_type: fd.get("account_type"),
        owner_type: isJoint ? "joint" : "personal",
        owner_user_id: isJoint ? null : Number(choice.replace("user:", "")),
        current_balance: fd.get("current_balance") !== "" ? Number(fd.get("current_balance")) : null,
        credit_limit: fd.get("credit_limit") !== "" ? Number(fd.get("credit_limit")) : null,
        apply_to_existing: fd.get("apply_to_existing") === "on",
      },
    });
    closeModal();
    toast("Account updated");
    await loadCoreData();
    await renderAccounts();
  };
}

function ensureLeafletMap() {
  if (typeof window.L === "undefined") {
    return null;
  }
  if (!expenseMap) {
    expenseMap = window.L.map("expense-map", {
      zoomControl: true,
      scrollWheelZoom: true,
    }).setView([12.9716, 77.5946], 12);
    window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: "&copy; OpenStreetMap contributors",
    }).addTo(expenseMap);
    expenseMarkersLayer = window.L.layerGroup().addTo(expenseMap);
  }
  return expenseMap;
}

async function renderMap() {
  const qs = new URLSearchParams({
    scope: state.mapScope,
    all_types: state.mapTypes === "all" ? "1" : "0",
  });
  if (state.mapPeriod === "month") qs.set("month", state.month);

  const data = await api(`/api/timeline/map?${qs.toString()}`);
  const pins = data.pins || [];
  const stats = data.stats || {};
  const statsBar = $("#map-stats-bar");
  const emptyEl = $("#map-empty-state");
  const mapEl = $("#expense-map");
  const hotspotsWrap = $("#map-hotspots-wrap");
  const hotspotsList = $("#map-hotspots-list");

  const periodLabel = state.mapPeriod === "month" ? esc(state.month) : "All time";
  statsBar.innerHTML =
    `<strong>${money(stats.total_spent || 0)}</strong> mapped across <strong>${stats.place_count || 0}</strong> place(s) ` +
    `(<strong>${stats.matched_txns || 0}</strong> txn(s), ${periodLabel})` +
    (stats.unmatched_txns ? ` · <span class="muted">${stats.unmatched_txns} unmapped</span>` : "");

  if (typeof window.L === "undefined") {
    mapEl.classList.add("hidden");
    emptyEl.classList.remove("hidden");
    emptyEl.innerHTML = `<div><strong>Map library couldn't load</strong><p class="muted small">OpenStreetMap / Leaflet requires an internet connection in your browser. Check connectivity and reload.</p></div>`;
    hotspotsWrap.classList.add("hidden");
    return;
  }

  mapEl.classList.remove("hidden");
  const map = ensureLeafletMap();
  expenseMarkersLayer.clearLayers();
  mapPinMarkers.clear();

  if (!pins.length) {
    emptyEl.classList.remove("hidden");
    emptyEl.innerHTML = `<div><strong>No mapped expenses for ${periodLabel}</strong><p class="muted small">Import your Android <code>Timeline.json</code> under <strong>Sync &amp; Settings</strong>, or switch to <strong>All Time</strong> / <strong>All Types</strong>.</p><div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:8px"><button type="button" class="btn btn-primary btn-sm" id="map-go-settings">Import Timeline.json</button>${state.mapPeriod === "month" ? `<button type="button" class="btn btn-ghost btn-sm" id="map-show-all-time">Show All Time</button>` : ""}</div></div>`;
    const gs = $("#map-go-settings");
    if (gs) gs.onclick = () => loadTab("settings");
    const sat = $("#map-show-all-time");
    if (sat) sat.onclick = () => { state.mapPeriod = "all"; $("#map-period").value = "all"; renderMap(); };
    hotspotsWrap.classList.add("hidden");
    setTimeout(() => map.invalidateSize(), 60);
    return;
  }

  emptyEl.classList.add("hidden");
  const maxSpend = Math.max(...pins.map((p) => Number(p.total_spent || 0)), 1);
  const bounds = [];

  for (const p of pins) {
    const lat = Number(p.lat);
    const lng = Number(p.lng);
    bounds.push([lat, lng]);
    const spend = Number(p.total_spent || 0);
    const ratio = spend / maxSpend;
    const radius = Math.max(9, Math.min(28, 9 + Math.sqrt(ratio) * 19));
    const sem = String(p.semantic_type || "").toUpperCase();
    const color =
      ratio >= 0.65 && spend > 0
        ? "#b45309"
        : sem === "HOME" || sem === "WORK" || sem === "INFERRED_HOME" || sem === "INFERRED_WORK"
        ? "#1d4ed8"
        : "#0f6e5b";
    const fillColor =
      ratio >= 0.65 && spend > 0
        ? "#f59e0b"
        : sem === "HOME" || sem === "WORK" || sem === "INFERRED_HOME" || sem === "INFERRED_WORK"
        ? "#3b82f6"
        : "#14b898";

    const marker = window.L.circleMarker([lat, lng], {
      radius,
      color,
      weight: 2,
      fillColor,
      fillOpacity: 0.72,
    }).addTo(expenseMarkersLayer);

    const headlineAmt = spend > 0 ? money(spend, p.currency) : `${p.txn_count} txn(s)`;
    marker.bindTooltip(`<strong>${esc(p.label)}</strong><br>${headlineAmt} · ${p.txn_count} txn${p.txn_count === 1 ? "" : "s"}`, {
      direction: "top",
      offset: [0, -radius * 0.6],
    });

    const txnsHtml = (p.transactions || [])
      .slice(0, 12)
      .map((t) => {
        const sign = t.direction === "credit" ? "+" : "−";
        const mTag =
          t.location_match_type === "same_day"
            ? "~day"
            : t.location_match_type === "nearby" && t.location_offset_min
            ? `${t.location_offset_min}m`
            : "exact";
        return `<div class="map-popup-txn">
          <div>
            <strong>${esc(t.merchant)}</strong>
            <div class="map-popup-sub">${esc(t.txn_date)}${t.txn_time ? ` ${esc(t.txn_time)}` : ""} · ${esc(t.account_name)}${t.account_identifier ? ` ••${esc(t.account_identifier)}` : ""} · ${mTag}</div>
          </div>
          <span class="map-popup-amt">${sign}${money(t.amount, t.currency)}</span>
        </div>`;
      })
      .join("");
    const moreNote = (p.transactions || []).length > 12
      ? `<div class="map-popup-sub" style="margin-top:4px">+ ${p.transactions.length - 12} more transaction(s)</div>`
      : "";
    const mapsUrl = `https://www.google.com/maps?q=${encodeURIComponent(`${lat},${lng}`)}`;
    const popupHtml = `
      <div class="map-popup">
        <div class="map-popup-head">
          <strong>📍 ${esc(p.label)}</strong>
          <span>${headlineAmt}</span>
        </div>
        <div class="map-popup-list">${txnsHtml}${moreNote}</div>
        <div class="map-popup-actions">
          <button type="button" class="btn btn-primary btn-sm" data-popup-label-key="${esc(p.key)}">Label Place</button>
          <a href="${mapsUrl}" target="_blank" rel="noopener" class="btn btn-ghost btn-sm">Google Maps ↗</a>
        </div>
      </div>`;
    marker.bindPopup(popupHtml, { maxWidth: 320 });
    marker.on("popupopen", () => {
      const btn = document.querySelector(`[data-popup-label-key="${CSS.escape(p.key)}"]`);
      if (btn) {
        btn.onclick = () => {
          openLabelPlaceModal({
            location_lat: lat,
            location_lng: lng,
            location_label: p.is_custom_label ? p.label : (p.semantic_type === "HOME" || p.semantic_type === "WORK" ? p.label : ""),
            location_place_id: p.place_id || "",
          });
        };
      }
    });
    mapPinMarkers.set(p.key, marker);
  }

  // Hotspots strip synced with map
  hotspotsWrap.classList.remove("hidden");
  hotspotsList.innerHTML = pins
    .map((p) => {
      const topMerch = [...new Set((p.transactions || []).map((t) => t.merchant).filter(Boolean))].slice(0, 2).join(", ");
      const amtText = Number(p.total_spent || 0) > 0 ? money(p.total_spent, p.currency) : `${p.txn_count} txn(s)`;
      return `
      <button type="button" class="hotspot-card" data-fly-key="${esc(p.key)}">
        <div class="hotspot-top">
          <strong>📍 ${esc(p.label)}</strong>
          <span class="hotspot-amt">${amtText}</span>
        </div>
        <div class="muted small">${p.txn_count} txn${p.txn_count === 1 ? "" : "s"}${topMerch ? ` · ${esc(topMerch)}` : ""}</div>
      </button>`;
    })
    .join("");
  $$("[data-fly-key]", hotspotsList).forEach((btn) => {
    btn.onclick = () => {
      const marker = mapPinMarkers.get(btn.dataset.flyKey);
      if (!marker) return;
      map.flyTo(marker.getLatLng(), Math.max(map.getZoom(), 15), { duration: 0.5 });
      setTimeout(() => marker.openPopup(), 350);
    };
  });

  setTimeout(() => {
    map.invalidateSize();
    if (bounds.length === 1) {
      map.setView(bounds[0], 15);
    } else if (bounds.length > 1) {
      map.fitBounds(bounds, { padding: [36, 36], maxZoom: 15 });
    }
  }, 60);
}

function openLabelPlaceModal(txn) {
  const lat = Number(txn.location_lat);
  const lng = Number(txn.location_lng);
  const mapsUrl = `https://www.google.com/maps?q=${encodeURIComponent(`${lat},${lng}`)}`;
  openModal(
    "Label Timeline Place",
    `<p class="muted small">Coordinates: <code>${lat.toFixed(5)}, ${lng.toFixed(5)}</code> · <a href="${mapsUrl}" target="_blank" rel="noopener" class="loc-link">Open in Google Maps</a><br>Naming this spot retroactively labels all matching visits and transactions within the radius (private to you).</p>
     <form id="label-place-form" class="form-stack">
       <label>Place Name <input name="label" required value="${esc(txn.location_label || "")}" placeholder="e.g. Koramangala Mall, Favorite Cafe" autofocus /></label>
       <label>Match Radius (meters) <input name="radius_m" type="number" min="25" max="5000" value="150" /></label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Save Label</button>
       </div>
     </form>`
  );
  $("#label-place-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await api("/api/timeline/places", {
        method: "POST",
        body: {
          label: String(fd.get("label") || "").trim(),
          lat,
          lng,
          radius_m: Number(fd.get("radius_m") || 150),
          place_id: txn.location_place_id || "",
        },
      });
      closeModal();
      toast(`Labeled "${res.place.label}" (${res.place.relabeled_transactions} txn(s) updated)`);
      if (state.tab === "map") await renderMap();
      else await renderTransactions();
    } catch (err) {
      toast(err.message);
    }
  };
}

function formatSyncToast(results) {
  const list = results || [];
  if (!list.length) return "No enabled mailboxes to pull";
  if (list.length === 1 && list[0].error) return `Pull failed: ${list[0].error}`;
  if (list.length === 1 && list[0].skipped_busy) return "Pull already running for this mailbox";
  const parsed = list.reduce((s, r) => s + Number(r.parsed_txn || 0) + Number(r.parsed_bill || 0), 0);
  const skipped = list.reduce((s, r) => s + Number(r.skipped || 0), 0);
  const dups = list.reduce((s, r) => s + Number(r.duplicate || 0), 0);
  const failed = list.reduce((s, r) => s + Number(r.failed || 0), 0);
  const fetched = list.reduce((s, r) => s + Number(r.fetched || 0), 0);
  const errs = list.filter((r) => r.ok === false).length;
  const prefix = list.length === 1 ? "Pulled" : `Pulled ${list.length} mailbox(es)`;
  const parts = [`${fetched} fetched`, `${parsed} parsed`, `${skipped} skipped`];
  if (dups) parts.push(`${dups} dup`);
  if (failed) parts.push(`${failed} failed`);
  if (errs) parts.push(`${errs} error(s)`);
  return `${prefix}: ${parts.join(", ")}`;
}

function openExampleModal(ex = null) {
  const isEdit = Boolean(ex && ex.id);
  let prettyJson = "";
  if (ex && ex.expected_json) {
    try {
      prettyJson = JSON.stringify(typeof ex.expected_json === "string" ? JSON.parse(ex.expected_json) : ex.expected_json, null, 2);
    } catch {
      prettyJson = String(ex.expected_json);
    }
  } else {
    prettyJson = JSON.stringify(
      {
        kind: "transaction",
        transaction: {
          txn_date: new Date().toISOString().slice(0, 10),
          txn_time: "12:00",
          amount: 100.0,
          currency: "INR",
          direction: "debit",
          category_type: "expense",
          category: "General",
          merchant: "Merchant Name",
          description: "Short description",
          reference_id: "",
          account_identifier: "1234",
          institution: "Bank Name",
        },
      },
      null,
      2
    );
  }
  openModal(
    isEdit ? `Edit Example: ${ex.sender_email}` : "Add Few-Shot LLM Example",
    `<form id="llm-example-form" class="form-stack">
       <div class="grid-2">
         <label>From Email Address <input name="sender_email" required value="${esc(ex?.sender_email || "")}" placeholder="dbsbank@dbs.com" /></label>
         <label>Label / Name <input name="name" value="${esc(ex?.name || "")}" placeholder="DBS Funds Transfer Debit" /></label>
       </div>
       <div class="grid-2">
         <label>Subject Pattern (optional) <input name="subject_pattern" value="${esc(ex?.subject_pattern || "")}" placeholder="funds transfer" /></label>
         <label>Processing Context (optional) <input name="processing_context" value="${esc(ex?.processing_context || "")}" placeholder="Previous balance: 7676.00" /></label>
       </div>
       <label>Sample Email <textarea name="sample_email" rows="5" required placeholder="Paste representative email text...">${esc(ex?.sample_email || "")}</textarea></label>
       <label>Expected Output JSON (app schema) <textarea name="expected_json" rows="9" required style="font-family:monospace;font-size:0.78rem">${esc(prettyJson)}</textarea></label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">${isEdit ? "Update Example" : "Save Example"}</button>
       </div>
     </form>`
  );
  $("#llm-example-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    let parsedJson;
    try {
      parsedJson = JSON.parse(String(fd.get("expected_json") || ""));
    } catch (err) {
      toast(`Invalid JSON: ${err.message}`);
      return;
    }
    try {
      await api(isEdit ? `/api/llm-examples/${ex.id}` : "/api/llm-examples", {
        method: isEdit ? "PUT" : "POST",
        body: {
          sender_email: fd.get("sender_email"),
          name: fd.get("name"),
          subject_pattern: fd.get("subject_pattern"),
          processing_context: fd.get("processing_context"),
          sample_email: fd.get("sample_email"),
          expected_json: parsedJson,
        },
      });
      closeModal();
      toast(isEdit ? "Example updated" : "Example saved");
      await renderSettings();
    } catch (err) {
      toast(err.message);
    }
  };
}

function openEditTxnModal(txn) {
  const typeOpts = Object.entries(TXN_TYPE_DEFAULTS)
    .map(
      ([val, meta]) =>
        `<option value="${val}" ${txn.category_type === val ? "selected" : ""}>${esc(meta.label)}</option>`
    )
    .join("");
  const emailHint = txn.email_subject
    ? `<div class="muted small" style="margin-bottom:8px"><strong>From email:</strong> ${esc(txn.email_sender || "—")} · ${esc(txn.email_subject)}</div>`
    : "";
  const canSaveEx = Boolean(txn.email_log_id && state.user?.role === "admin");
  const saveExRow = canSaveEx
    ? `<label style="flex-direction:row;align-items:center;gap:8px">
         <input name="save_as_example" type="checkbox" style="width:auto" /> Save as few-shot example for <code>${esc(txn.email_sender || "this sender")}</code>
       </label>`
    : "";
  openModal(
    txn.needs_review ? `Review Transaction #${txn.id}` : `Edit Transaction #${txn.id}`,
    `${emailHint}
     <form id="edit-txn-form" class="form-stack">
       <div class="grid-2">
         <label>Direction (Sign)
           <select name="direction">
             <option value="debit" ${txn.direction === "debit" ? "selected" : ""}>Debit (− Outflow)</option>
             <option value="credit" ${txn.direction === "credit" ? "selected" : ""}>Credit (+ Inflow)</option>
           </select>
         </label>
         <label>Transaction Type
           <select name="category_type">${typeOpts}</select>
         </label>
       </div>
       <p class="muted small" style="margin:-4px 0 0">Changing Type auto-fills a sensible default Direction &amp; Category, which you can override manually.</p>
       <div class="grid-2">
         <label>Amount <input name="amount" type="number" step="0.01" min="0.01" value="${esc(txn.amount)}" required /></label>
         <label>Date <input name="txn_date" type="date" value="${esc((txn.txn_date || "").slice(0, 10))}" required /></label>
       </div>
       <div class="grid-2">
         <label>Merchant / Counterparty <input name="merchant" value="${esc(txn.merchant || "")}" required /></label>
         <label>Category <input name="category" value="${esc(txn.category || "General")}" /></label>
       </div>
       <label>Description <input name="description" value="${esc(txn.description || "")}" /></label>
       <label>Note (optional) <input name="notes" value="${esc(txn.notes || "")}" placeholder="Personal note..." /></label>
       ${saveExRow}
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">${txn.needs_review ? "Mark Reviewed & Save" : "Save Changes"}</button>
       </div>
     </form>`
  );
  const form = $("#edit-txn-form");
  form.category_type.onchange = () => {
    const def = TXN_TYPE_DEFAULTS[form.category_type.value];
    if (!def) return;
    if (def.direction) form.direction.value = def.direction;
    const curCat = String(form.category.value || "").trim().toLowerCase();
    if (!curCat || TXN_DEFAULT_CATEGORIES.has(curCat)) {
      form.category.value = def.category;
    }
  };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    try {
      const res = await api(`/api/transactions/${txn.id}`, {
        method: "PUT",
        body: {
          direction: String(fd.get("direction") || "debit"),
          category_type: String(fd.get("category_type") || "expense"),
          amount: Number(fd.get("amount")),
          txn_date: String(fd.get("txn_date") || ""),
          merchant: String(fd.get("merchant") || "").trim(),
          category: String(fd.get("category") || "").trim(),
          description: String(fd.get("description") || "").trim(),
          notes: String(fd.get("notes") || "").trim(),
          clear_review: true,
          save_as_example: fd.get("save_as_example") === "on",
        },
      });
      closeModal();
      toast(res.saved_example ? "Saved transaction & sender example!" : "Transaction updated");
      await renderTransactions();
    } catch (err) {
      toast(err.message);
    }
  };
}

async function renderAdminLogs() {
  const out = $("#admin-logs-output");
  const cnt = $("#admin-logs-count");
  if (!out) return;
  const level = $("#admin-logs-level")?.value || "";
  const q = ($("#admin-logs-search")?.value || "").trim();
  const qs = new URLSearchParams({ limit: "500" });
  if (level) qs.set("level", level);
  if (q) qs.set("q", q);
  try {
    const res = await api(`/api/admin/logs?${qs.toString()}`);
    const lines = res.lines || [];
    if (cnt) cnt.textContent = `${lines.length} shown · ${res.total_buffered || 0}/${res.capacity || 500} buffered`;
    out.textContent = lines.length ? lines.join("\n") : "(No matching log lines buffered yet.)";
    out.scrollTop = out.scrollHeight;
  } catch (err) {
    out.textContent = `Failed to load logs: ${err.message}`;
  }
}

async function renderSettings() {
  const [mbRes, logsRes, usersRes, rulesRes, tlRes, exRes] = await Promise.all([
    api("/api/mailboxes"),
    api("/api/email-logs"),
    api("/api/users"),
    api("/api/regex-rules"),
    api("/api/timeline/status"),
    api("/api/llm-examples"),
  ]);
  state.users = usersRes.users || [];

  const tlBadge = $("#timeline-status-badge");
  const tlSum = $("#timeline-status-summary");
  if (tlBadge && tlSum && tlRes) {
    if (tlRes.visit_count > 0) {
      tlBadge.textContent = `${tlRes.visit_count} visits · ${tlRes.matched_transactions} matched`;
      tlBadge.className = "pill pill-shared";
      tlSum.innerHTML = `Range: <code>${esc((tlRes.earliest || "").slice(0, 10))}</code> → <code>${esc((tlRes.latest || "").slice(0, 10))}</code> · <strong>${tlRes.matched_transactions}</strong> transaction(s) correlated.`;
    } else {
      tlBadge.textContent = "No Timeline imported";
      tlBadge.className = "pill pill-private";
      tlSum.textContent = "Upload your Android Timeline.json to correlate where you spent money.";
    }
    const spDetails = $("#saved-places-details");
    const spSummary = $("#saved-places-summary");
    const spList = $("#saved-places-list");
    const saved = tlRes.saved_places || [];
    if (saved.length > 0) {
      spSummary.textContent = `Saved place labels (${saved.length})`;
      spList.innerHTML = saved
        .map(
          (sp) => `
          <div class="kv-row" style="align-items:center">
            <span><strong>${esc(sp.label)}</strong> · <a href="https://www.google.com/maps?q=${encodeURIComponent(`${sp.lat},${sp.lng}`)}" target="_blank" rel="noopener" class="loc-link small">${Number(sp.lat).toFixed(4)}, ${Number(sp.lng).toFixed(4)}</a> <span class="muted small">(${Math.round(sp.radius_m)}m)</span></span>
            <button class="btn btn-danger btn-sm" data-del-place="${sp.id}">Del</button>
          </div>`
        )
        .join("");
      spDetails.classList.remove("hidden");
      $$("[data-del-place]", spList).forEach((btn) => {
        btn.onclick = async () => {
          await api(`/api/timeline/places/${btn.dataset.delPlace}`, { method: "DELETE" });
          toast("Saved place removed");
          await renderSettings();
        };
      });
    } else {
      spDetails.classList.add("hidden");
      spList.innerHTML = "";
    }
  }

  const nf = $("#notif-form");
  const nuSel = $("#notif-user-select");
  const fillNotifForm = (uid) => {
    const target = state.users.find((u) => Number(u.id) === Number(uid)) || state.user;
    if (!target || !nf) return;
    nf.ntfy_topic.value = target.ntfy_topic || "";
    nf.telegram_chat_id.value = target.telegram_chat_id || "";
    nf.webhook_url.value = target.webhook_url || "";
    nf.default_split_mode.value = target.default_split_mode || "joint_covered";
  };
  if (nuSel) {
    const prevUid = nuSel.value || String(state.user?.id || "");
    nuSel.innerHTML = state.users
      .map((u) => `<option value="${u.id}" ${String(u.id) === prevUid ? "selected" : ""}>${esc(u.display_name || u.username)} (${esc(u.role || "member")})</option>`)
      .join("");
    nuSel.onchange = () => fillNotifForm(nuSel.value);
    fillNotifForm(nuSel.value);
  }
  const mbOwnerSel = $("#mailbox-owner-choice");
  if (mbOwnerSel) {
    mbOwnerSel.innerHTML =
      state.users
        .map((u) => `<option value="user:${u.id}" ${Number(u.id) === Number(state.user?.id) ? "selected" : ""}>Personal — ${esc(u.display_name || u.username)}</option>`)
        .join("") + `<option value="joint">Joint (shared inbox — routes by last 4)</option>`;
  }

  $("#llm-status-box").innerHTML = state.openrouterConfigured
    ? `OpenRouter fallback: <strong>Enabled</strong> · active model <code>${esc(state.openrouterModel)}</code> (changes apply immediately, no restart needed)`
    : `OpenRouter fallback: <strong>Not configured</strong> (add <code>OPENROUTER_API_KEY</code> via <code>secrets.env</code> / <code>pass</code>; active model <code>${esc(state.openrouterModel)}</code>).`;
  const lf = $("#llm-form");
  if (lf) lf.openrouter_model.value = state.openrouterModel || "";

  const mbs = mbRes.mailboxes || [];
  const mbSel = $("#preview-mailbox-select");
  if (mbSel) {
    const prevMb = mbSel.value;
    mbSel.innerHTML = mbs.length
      ? mbs
          .map(
            (m) =>
              `<option value="${m.id}" ${String(m.id) === String(prevMb) ? "selected" : ""}>${esc(m.label)} (${esc(m.folder)})</option>`
          )
          .join("")
      : `<option value="">No mailboxes connected</option>`;
  }

  $("#mailbox-list").innerHTML = mbs.length
    ? mbs
        .map(
          (m) => {
            const filtersDesc = [
              m.subject_filter ? `Subj: <code>${esc(m.subject_filter)}</code>` : "",
              m.body_filter ? `Body: <code>${esc(m.body_filter)}</code>` : "",
            ]
              .filter(Boolean)
              .join(` ${m.filter_match === "all" ? "AND" : "OR"} `);
            return `
          <div class="txn-item">
            <div class="txn-main">
              <div class="txn-title">${esc(m.label)} <span class="pill ${m.owner_type === "joint" ? "pill-shared" : "pill-private"}">${esc(m.owner_type === "joint" ? "joint" : (m.owner_name || "personal"))}</span></div>
              <div class="txn-meta">${esc(m.imap_user)} @ ${esc(m.imap_host)} · folder <code>${esc(m.folder)}</code> · last UID ${m.last_uid}${m.last_synced_at ? ` · synced ${esc(m.last_synced_at)}` : ""}</div>
              <div class="txn-meta">Filters: ${filtersDesc || '<span class="muted">all emails in folder/label</span>'}</div>
              ${m.last_error ? `<div class="small" style="color:var(--danger)">${esc(m.last_error)}</div>` : ""}
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button class="btn btn-primary btn-sm" data-pull-mb="${m.id}">Pull Now</button>
              <button class="btn btn-ghost btn-sm" data-edit-mb="${m.id}">Edit Filters</button>
              <button class="btn btn-danger btn-sm" data-del-mb="${m.id}">Remove</button>
            </div>
          </div>`;
          }
        )
        .join("")
    : `<p class="muted small">No IMAP mailboxes connected yet. Use the form below to connect your email label/folder.</p>`;

  $$("[data-edit-mb]").forEach((btn) => {
    btn.onclick = () => {
      const m = mbs.find((x) => String(x.id) === btn.dataset.editMb);
      if (!m) return;
      openModal(
        `Edit Mailbox: ${m.label}`,
        `<form id="edit-mb-form" class="form-stack">
           <div class="grid-2">
             <label>Label <input name="label" required value="${esc(m.label)}" /></label>
             <label>Folder / Label <input name="folder" required value="${esc(m.folder)}" /></label>
           </div>
           <label>Subject Filter (optional) <input name="subject_filter" value="${esc(m.subject_filter || "")}" placeholder="alert, statement, debited" /></label>
           <label>Body Filter (optional) <input name="body_filter" value="${esc(m.body_filter || "")}" placeholder="Rs., INR, total due" /></label>
           <label>Match Mode (when both filters are filled)
             <select name="filter_match">
               <option value="any" ${m.filter_match !== "all" ? "selected" : ""}>ANY (subject OR body)</option>
               <option value="all" ${m.filter_match === "all" ? "selected" : ""}>ALL (subject AND body)</option>
             </select>
           </label>
           <p class="muted small" style="margin:0">Both filters are optional. Leave blank to pull all emails from this folder/label.</p>
           <div class="row-actions">
             <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
             <button type="submit" class="btn btn-primary">Save Filters</button>
           </div>
         </form>`
      );
      $("#edit-mb-form").onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const sf = String(fd.get("subject_filter") || "").trim();
        const bf = String(fd.get("body_filter") || "").trim();
        try {
          await api(`/api/mailboxes/${m.id}`, {
            method: "PUT",
            body: {
              label: fd.get("label"),
              folder: fd.get("folder"),
              subject_filter: sf,
              body_filter: bf,
              filter_match: fd.get("filter_match"),
            },
          });
          closeModal();
          toast("Mailbox filters updated");
          await renderSettings();
        } catch (err) {
          toast(err.message);
        }
      };
    };
  });

  $$("[data-pull-mb]").forEach((btn) => {
    btn.onclick = async () => {
      const orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Pulling...";
      try {
        const res = await api("/api/sync", { method: "POST", body: { mailbox_id: Number(btn.dataset.pullMb) } });
        toast(formatSyncToast(res.results));
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = orig;
        await renderSettings();
      }
    };
  });
  $$("[data-del-mb]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/mailboxes/${btn.dataset.delMb}`, { method: "DELETE" });
      toast("Mailbox removed");
      await renderSettings();
    };
  });

  // Learned regex rules
  const rules = rulesRes.rules || [];
  $("#regex-rules-body").innerHTML = rules.length
    ? rules
        .map(
          (r) => `
          <tr>
            <td>
              <strong>#${r.id} ${esc(r.name)}</strong>
              <details style="margin-top:4px">
                <summary class="muted small" style="cursor:pointer">View regex</summary>
                <pre class="code-box" style="margin:6px 0 0;font-size:0.74rem">${esc(JSON.stringify({ sender_pattern: r.sender_pattern, match_pattern: r.match_pattern, patterns: JSON.parse(r.patterns_json || "{}"), fixed_fields: JSON.parse(r.fixed_fields_json || "{}") }, null, 2))}</pre>
              </details>
            </td>
            <td><span class="pill pill-private">${esc(r.kind)}</span></td>
            <td>${r.hits || 0}</td>
            <td><span class="pill ${r.enabled ? "pill-shared" : "pill-danger"}">${r.enabled ? "Active" : "Disabled"}</span></td>
            <td style="white-space:nowrap">
              <button class="btn btn-ghost btn-sm" data-toggle-rule="${r.id}">${r.enabled ? "Disable" : "Enable"}</button>
              <button class="btn btn-danger btn-sm" data-del-rule="${r.id}">Del</button>
            </td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="5" class="muted small center">No learned regex rules yet. When regex misses a finance email and OpenRouter parses it, a verified regex rule is saved here automatically.</td></tr>`;

  $$("[data-toggle-rule]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/regex-rules/${btn.dataset.toggleRule}/toggle`, { method: "POST", body: {} });
      await renderSettings();
    };
  });
  $$("[data-del-rule]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/regex-rules/${btn.dataset.delRule}`, { method: "DELETE" });
      toast("Regex rule deleted");
      await renderSettings();
    };
  });

  const examples = exRes.examples || [];
  const exBadge = $("#examples-count-badge");
  if (exBadge) exBadge.textContent = `${examples.length} example${examples.length === 1 ? "" : "s"}`;
  const exList = $("#llm-examples-list");
  if (exList) {
    exList.innerHTML = examples.length
      ? examples
          .map(
            (ex) => `
          <div class="txn-item">
            <div class="txn-main">
              <div class="txn-title"><code>${esc(ex.sender_email)}</code> ${ex.subject_pattern ? `<span class="pill pill-private">${esc(ex.subject_pattern)}</span>` : ""} <span class="pill pill-shared">${esc(ex.source || "seed")}</span></div>
              <div class="txn-meta"><strong>${esc(ex.name || "")}</strong>${ex.processing_context ? ` · ${esc(ex.processing_context)}` : ""}</div>
              <details style="margin-top:4px">
                <summary class="small" style="cursor:pointer;color:var(--accent)">View sample &amp; expected JSON</summary>
                <pre class="code-box" style="margin:6px 0;white-space:pre-wrap;max-height:140px;overflow:auto">${esc(ex.sample_email || "")}</pre>
                <pre class="code-box" style="margin:4px 0 0;font-size:0.74rem">${esc(ex.expected_json || "")}</pre>
              </details>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button type="button" class="btn btn-ghost btn-sm" data-edit-ex="${ex.id}">Edit</button>
              <button type="button" class="btn btn-danger btn-sm" data-del-ex="${ex.id}">Del</button>
            </div>
          </div>`
          )
          .join("")
      : `<p class="muted small">No few-shot examples saved yet.</p>`;
    $$("[data-edit-ex]", exList).forEach((btn) => {
      btn.onclick = () => {
        const ex = examples.find((x) => String(x.id) === btn.dataset.editEx);
        if (ex) openExampleModal(ex);
      };
    });
    $$("[data-del-ex]", exList).forEach((btn) => {
      btn.onclick = async () => {
        await api(`/api/llm-examples/${btn.dataset.delEx}`, { method: "DELETE" });
        toast("Example deleted");
        await renderSettings();
      };
    });
  }

  const st = logsRes.stats || {};
  $("#log-stats").textContent = `${st.total || 0} emails · ${st.learned_hits || 0} learned-regex · ${st.llm_calls || 0} LLM (${st.llm_tokens || 0} tokens)`;
  const logRows = logsRes.logs || [];
  $("#email-logs-body").innerHTML = logRows
    .map(
      (l) => {
        const parserText = l.matched_rule_id ? `${l.parse_method} #${l.matched_rule_id}` : (l.parse_method || "—");
        const exText = l.example_matched_id ? `<div class="muted small">ex #${l.example_matched_id}</div>` : "";
        const detailBlock = `
          <details style="margin-top:4px">
            <summary class="small" style="cursor:pointer;color:var(--accent)">View email</summary>
            <div style="margin-top:6px">
              <div class="muted small">${l.mailbox_label ? `<strong>Mailbox:</strong> ${esc(l.mailbox_label)} · ` : ""}<strong>From:</strong> ${esc(l.sender || "—")} · <strong>Date:</strong> ${esc(l.received_at || l.created_at)}</div>
              ${l.detail ? `<div class="muted small"><strong>Detail:</strong> ${esc(l.detail)}</div>` : ""}
              <pre class="code-box" style="margin:6px 0 0;white-space:pre-wrap;max-height:220px;overflow:auto">${esc(l.body_preview || "(No body captured)")}</pre>
              ${l.parsed_json ? `<pre class="code-box" style="margin:6px 0 0;font-size:0.74rem">${esc(l.parsed_json)}</pre>` : ""}
            </div>
          </details>`;
        return `
      <tr>
        <td><strong>${esc(l.subject || "(no subject)")}</strong>${detailBlock}</td>
        <td><span class="pill ${l.status === "failed" ? "pill-danger" : l.status.startsWith("parsed") ? "pill-shared" : "pill-private"}">${esc(l.status)}</span></td>
        <td>${esc(parserText)}${exText}</td>
        <td style="white-space:nowrap">
          <button type="button" class="btn btn-primary btn-sm" data-reprocess-log="${l.id}">Reprocess (LLM)</button>
          <div class="muted small" style="margin-top:2px">${l.llm_tokens || 0} tok</div>
        </td>
      </tr>`;
      }
    )
    .join("");
  $$("[data-reprocess-log]").forEach((btn) => {
    btn.onclick = async () => {
      const orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Running LLM...";
      try {
        const res = await api(`/api/email-logs/${btn.dataset.reprocessLog}/reprocess`, { method: "POST", body: {} });
        const balMsg = res.balance_info && res.balance_info.direction_corrected ? ` · fixed dir via balance` : "";
        toast(`Reprocessed: ${res.status}${res.action ? ` (${res.action})` : ""}${balMsg}`);
        await renderSettings();
      } catch (err) {
        toast(`Reprocess failed: ${err.message}`);
        btn.disabled = false;
        btn.textContent = orig;
      }
    };
  });
  await renderAdminLogs();

  $("#users-list").innerHTML = state.users
    .map(
      (u) => {
        const channels = [
          u.telegram_chat_id ? "Telegram ✓" : "",
          u.ntfy_topic ? "ntfy ✓" : "",
          u.webhook_url ? "Webhook ✓" : "",
        ].filter(Boolean).join(" · ") || "No push channel";
        return `<div class="kv-row"><span><strong>${esc(u.display_name)}</strong> (<code>${esc(u.username)}</code>) <span class="pill ${u.role === "admin" ? "pill-shared" : "pill-private"}">${esc(u.role || "member")}</span></span><span class="muted small">${esc(channels)}</span></div>`;
      }
    )
    .join("");
}

function wireEvents() {
  $$(".tab-btn").forEach((b) => {
    b.onclick = () => loadTab(b.dataset.tab);
  });
  $("#btn-month-prev").onclick = () => setMonth(shiftMonth(state.month, -1));
  $("#btn-month-next").onclick = () => setMonth(shiftMonth(state.month, 1));
  $("#btn-month-today").onclick = () => setMonth(currentRealMonth());
  $("#btn-month-label").onclick = (e) => {
    e.stopPropagation();
    const pop = $("#month-popover");
    const open = pop.classList.contains("hidden");
    if (open) {
      monthPopoverYear = Number(state.month.split("-")[0]) || new Date().getFullYear();
      renderMonthPopover();
      pop.classList.remove("hidden");
      e.currentTarget.setAttribute("aria-expanded", "true");
    } else {
      closeMonthPopover();
    }
  };
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".month-nav")) closeMonthPopover();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeMonthPopover();
  });
  $("#btn-logout").onclick = async () => {
    await api("/api/auth/logout", { method: "POST" });
    state.user = null;
    await checkAuth();
  };
  $$("[data-breakdown]").forEach((btn) => {
    btn.onclick = () => openDashboardBreakdownModal(btn.dataset.breakdown);
  });
  async function triggerPullAll(btn, onDone) {
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Pulling...";
    try {
      const res = await api("/api/sync", { method: "POST", body: {} });
      toast(formatSyncToast(res.results));
      await onDone();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }
  $("#btn-sync-top").onclick = () => triggerPullAll($("#btn-sync-top"), () => loadTab(state.tab));
  $("#btn-sync-now").onclick = () => triggerPullAll($("#btn-sync-now"), () => renderSettings());
  $("#modal-close").onclick = closeModal;
  $("#modal-backdrop").onclick = (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  };

  // Setup & Login
  $("#btn-seed-demo").onclick = async () => {
    await api("/api/demo/seed", { method: "POST" });
    toast("Demo household loaded! Log in as user1 or user2 (password: demo1234)");
    await checkAuth();
    $("#demo-hint").classList.remove("hidden");
  };
  $("#setup-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api("/api/auth/setup", { method: "POST", body: Object.fromEntries(fd.entries()) });
      await checkAuth();
      toast("Household created!");
    } catch (err) {
      toast(err.message);
    }
  };
  $("#login-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api("/api/auth/login", { method: "POST", body: Object.fromEntries(fd.entries()) });
      await checkAuth();
    } catch (err) {
      toast(err.message);
    }
  };

  // Transactions filters
  $$(".filter-pill").forEach((b) => {
    b.onclick = () => {
      state.txnScope = b.dataset.scope;
      $$(".filter-pill").forEach((x) => x.classList.toggle("active", x === b));
      renderTransactions();
    };
  });
  $$(".map-scope-pill").forEach((b) => {
    b.onclick = () => {
      state.mapScope = b.dataset.mapScope;
      $$(".map-scope-pill").forEach((x) => x.classList.toggle("active", x === b));
      renderMap();
    };
  });
  $("#map-period").onchange = (e) => {
    state.mapPeriod = e.target.value || "month";
    renderMap();
  };
  $("#map-types").onchange = (e) => {
    state.mapTypes = e.target.value || "expense";
    renderMap();
  };
  const toggleMapFullscreen = (cardEl, mapInstance, btnEl, exitBtnEl) => {
    const entering = !cardEl.classList.contains("is-fullscreen");
    cardEl.classList.toggle("is-fullscreen", entering);
    document.body.classList.toggle("map-fs-open", entering);
    if (btnEl) btnEl.textContent = entering ? "Exit Full Screen" : "Full Screen";
    if (exitBtnEl) exitBtnEl.classList.toggle("hidden", !entering);
    if (mapInstance) {
      mapInstance.scrollWheelZoom.enable();
      setTimeout(() => mapInstance.invalidateSize(), 100);
    }
  };
  const mapTabCard = $("#map-tab-card");
  const btnMapFs = $("#btn-map-fs");
  const btnMapExitFs = $("#btn-map-exit-fs");
  if (btnMapFs && mapTabCard) {
    btnMapFs.onclick = () => toggleMapFullscreen(mapTabCard, expenseMap, btnMapFs, btnMapExitFs);
  }
  if (btnMapExitFs && mapTabCard) {
    btnMapExitFs.onclick = () => toggleMapFullscreen(mapTabCard, expenseMap, btnMapFs, btnMapExitFs);
  }
  const ovMapCard = $("#overview-map-card");
  if (ovMapCard) ovMapCard.remove();
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (mapTabCard && mapTabCard.classList.contains("is-fullscreen")) {
        toggleMapFullscreen(mapTabCard, expenseMap, btnMapFs, btnMapExitFs);
      }
    }
  });
  let searchTimer = null;
  $("#txn-account-filter").onchange = (e) => {
    state.txnAccountId = e.target.value || "";
    renderTransactions();
  };
  $("#btn-reconcile-transfers").onclick = async () => {
    const res = await api("/api/transactions/reconcile-transfers", { method: "POST", body: { max_days: 2 } });
    toast(res.pairs_found ? `Matched ${res.pairs_found} internal transfer pair(s)` : "No new internal transfer pairs found");
    await renderTransactions();
  };
  $("#txn-search").oninput = (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.txnQuery = e.target.value.trim();
      renderTransactions();
    }, 200);
  };

  $("#btn-open-add-txn").onclick = () => {
    const opts = state.accounts
      .map((a) => `<option value="${a.id}">${esc(a.name)} (${a.owner_type})</option>`)
      .join("");
    openModal(
      "Add Transaction",
      `<form id="add-txn-form" class="form-stack">
         <label>Account <select name="account_id" required>${opts}</select></label>
         <div class="grid-2">
           <label>Amount <input name="amount" type="number" step="0.01" required /></label>
           <label>Date <input name="txn_date" type="date" value="${new Date().toISOString().slice(0, 10)}" required /></label>
         </div>
         <div class="grid-2">
           <label>Type
             <select name="category_type">
               <option value="expense">Expense</option>
               <option value="credit">Credit (Non-Income)</option>
               <option value="income">Income</option>
               <option value="investment">Investment / SIP</option>
               <option value="self_transfer">Self Transfer</option>
               <option value="bill_payment">Bill Payment</option>
               <option value="refunded">Refunded</option>
               <option value="borrowed">Borrowed</option>
             </select>
           </label>
           <label>Direction
             <select name="direction"><option value="debit">Debit (−)</option><option value="credit">Credit (+)</option></select>
           </label>
         </div>
         <div class="grid-2">
           <label>Merchant <input name="merchant" required placeholder="Blinkit" /></label>
           <label>Category <input name="category" value="General" /></label>
         </div>
         <label style="flex-direction:row;align-items:center;gap:8px;">
           <input name="is_shared" type="checkbox" style="width:auto" /> Mark as Home Expense (visible to both)
         </label>
         <div class="row-actions">
           <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
           <button type="submit" class="btn btn-primary">Save</button>
         </div>
       </form>`
    );
    const addForm = $("#add-txn-form");
    addForm.category_type.onchange = () => {
      const def = TXN_TYPE_DEFAULTS[addForm.category_type.value];
      if (!def) return;
      if (def.direction) addForm.direction.value = def.direction;
      const curCat = String(addForm.category.value || "").trim().toLowerCase();
      if (!curCat || TXN_DEFAULT_CATEGORIES.has(curCat)) addForm.category.value = def.category;
    };
    addForm.onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      await api("/api/transactions", {
        method: "POST",
        body: {
          account_id: Number(fd.get("account_id")),
          amount: Number(fd.get("amount")),
          txn_date: fd.get("txn_date"),
          category_type: fd.get("category_type"),
          direction: fd.get("direction"),
          merchant: fd.get("merchant"),
          category: fd.get("category"),
          is_shared: fd.get("is_shared") === "on",
        },
      });
      closeModal();
      toast("Transaction saved");
      renderTransactions();
    };
  };

  // Bills filters & actions
  $("#splits-period").onchange = (e) => {
    state.splitsPeriod = e.target.value || "month";
    renderSplits();
  };
  $("#btn-open-add-split").onclick = () => openPickTransactionForSplitModal();
  $("#btn-open-add-story").onclick = () => openNewStoryModal();
  $$(".bill-filter").forEach((b) => {
    b.onclick = () => {
      state.billStatus = b.dataset.billStatus;
      $$(".bill-filter").forEach((x) => x.classList.toggle("active", x === b));
      renderBills();
    };
  });
  $("#btn-match-bills").onclick = async () => {
    const res = await api("/api/bills/match-payments", { method: "POST", body: {} });
    const n = (res.matched || []).length;
    toast(n ? `Matched ${n} bill payment(s)` : "No new matching payments found");
    renderBills();
    renderOverview();
  };
  $("#btn-run-reminders").onclick = async () => {
    const res = await api("/api/bills/run-reminders", { method: "POST", body: { force: true } });
    toast(`Triggered ${(res.sent || []).length} daily alert(s)`);
    renderBills();
  };
  $("#btn-read-alerts").onclick = async () => {
    await api("/api/alerts/read-all", { method: "POST" });
    renderBills();
    renderOverview();
  };
  $("#btn-open-add-bill").onclick = () => {
    const uOpts = state.users.map((u) => `<option value="${u.id}">${esc(u.display_name)}</option>`).join("");
    openModal(
      "Add Bill / Payment Reminder",
      `<form id="add-bill-form" class="form-stack">
         <label>Biller Name <input name="biller_name" required placeholder="HDFC Credit Card 4321" /></label>
         <div class="grid-2">
           <label>Total Amount Due (NOT minimum) <input name="total_amount_due" type="number" step="0.01" required /></label>
           <label>Minimum Due (optional, ignored) <input name="minimum_amount_due" type="number" step="0.01" /></label>
         </div>
         <div class="grid-2">
           <label>Due Date <input name="due_date" type="date" required value="${new Date().toISOString().slice(0, 10)}" /></label>
           <label>Account Last-4 / ID <input name="account_identifier" placeholder="4321" /></label>
         </div>
         <div class="grid-2">
           <label>Assigned Payer (gets daily alerts) <select name="assigned_to_user_id">${uOpts}</select></label>
           <label>Visibility
             <select name="is_shared"><option value="1">Shared (Joint Bill)</option><option value="0">Private (Only me)</option></select>
           </label>
         </div>
         <div class="row-actions">
           <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
           <button type="submit" class="btn btn-primary">Add Bill</button>
         </div>
       </form>`
    );
    $("#add-bill-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      await api("/api/bills", {
        method: "POST",
        body: {
          biller_name: fd.get("biller_name"),
          total_amount_due: Number(fd.get("total_amount_due")),
          minimum_amount_due: fd.get("minimum_amount_due") ? Number(fd.get("minimum_amount_due")) : null,
          due_date: fd.get("due_date"),
          account_identifier: fd.get("account_identifier"),
          assigned_to_user_id: Number(fd.get("assigned_to_user_id")),
          is_shared: fd.get("is_shared") === "1",
        },
      });
      closeModal();
      toast("Bill added");
      renderBills();
    };
  };

  // Add account
  $("#btn-open-add-acct").onclick = () => {
    const ownerOptions =
      state.users
        .map(
          (u) =>
            `<option value="user:${u.id}" ${u.id === state.user?.id ? "selected" : ""}>Personal — ${esc(u.display_name || u.username)}</option>`
        )
        .join("") + `<option value="joint">Joint (shared by default)</option>`;
    openModal(
      "Add Account / Card",
      `<form id="add-acct-form" class="form-stack">
         <label>Custom Card / Account Name <input name="name" required placeholder="Card A" /></label>
         <div class="grid-2">
           <label>Institution <input name="institution" placeholder="HDFC Bank" /></label>
           <label>Last 4 / Identifier <input name="identifier" placeholder="1234" /></label>
         </div>
         <div class="grid-2">
           <label>Type
             <select name="account_type">
               <option value="bank">Bank Account</option>
               <option value="credit_card">Credit Card</option>
               <option value="investment">Investment / Demat</option>
               <option value="wallet">Wallet</option>
             </select>
           </label>
           <label>Ownership
             <select name="owner_choice">${ownerOptions}</select>
           </label>
         </div>
         <div class="grid-2">
           <label>Current Balance / Avail Limit (optional) <input name="current_balance" type="number" step="0.01" placeholder="e.g. 7258.00" /></label>
           <label>Credit Limit (cards only) <input name="credit_limit" type="number" step="0.01" placeholder="e.g. 50000.00" /></label>
         </div>
         <div class="row-actions">
           <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
           <button type="submit" class="btn btn-primary">Save Account</button>
         </div>
       </form>`
    );
    $("#add-acct-form").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const choice = String(fd.get("owner_choice") || "joint");
      const isJoint = choice === "joint";
      await api("/api/accounts", {
        method: "POST",
        body: {
          name: fd.get("name"),
          institution: fd.get("institution"),
          identifier: fd.get("identifier"),
          account_type: fd.get("account_type"),
          owner_type: isJoint ? "joint" : "personal",
          owner_user_id: isJoint ? null : Number(choice.replace("user:", "")),
          current_balance: fd.get("current_balance") !== "" ? Number(fd.get("current_balance")) : null,
          credit_limit: fd.get("credit_limit") !== "" ? Number(fd.get("credit_limit")) : null,
        },
      });
      closeModal();
      toast("Account created");
      await loadCoreData();
      renderAccounts();
    };
  };

  // Settings forms
  $("#mailbox-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const payload = Object.fromEntries(fd.entries());
    const oc = String(payload.owner_choice || "personal");
    delete payload.owner_choice;
    if (oc === "joint") {
      payload.owner_type = "joint";
      payload.owner_user_id = null;
    } else if (oc.startsWith("user:")) {
      payload.owner_type = "personal";
      payload.owner_user_id = Number(oc.replace("user:", ""));
    }
    try {
      await api("/api/mailboxes", { method: "POST", body: payload });
      e.target.reset();
      toast("Mailbox saved");
      renderSettings();
    } catch (err) {
      toast(err.message);
    }
  };
  const btnAddEx = $("#btn-open-add-example");
  if (btnAddEx) btnAddEx.onclick = () => openExampleModal();
  const btnRefreshLogs = $("#btn-refresh-admin-logs");
  if (btnRefreshLogs) btnRefreshLogs.onclick = () => renderAdminLogs();
  const logsLevel = $("#admin-logs-level");
  if (logsLevel) logsLevel.onchange = () => renderAdminLogs();
  const logsSearch = $("#admin-logs-search");
  if (logsSearch) {
    let logTimer = null;
    logsSearch.oninput = () => {
      clearTimeout(logTimer);
      logTimer = setTimeout(() => renderAdminLogs(), 200);
    };
  }
  const btnCopyLogs = $("#btn-copy-admin-logs");
  if (btnCopyLogs) {
    btnCopyLogs.onclick = async () => {
      const txt = $("#admin-logs-output")?.textContent || "";
      try {
        await navigator.clipboard.writeText(txt);
        toast("Copied logs to clipboard");
      } catch {
        toast("Could not copy logs");
      }
    };
  }
  const adminLogsDetails = $("#admin-logs-details");
  if (adminLogsDetails) {
    adminLogsDetails.ontoggle = () => {
      if (adminLogsDetails.open) renderAdminLogs();
    };
  }
  $("#batch-preview-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const sf = String(fd.get("subject_filter") || "").trim();
    const bf = String(fd.get("body_filter") || "").trim();
    const box = $("#batch-preview-results");
    box.innerHTML = `<p class="muted small">Fetching matching emails from IMAP...</p>`;
    try {
      const res = await api("/api/mailboxes/preview", {
        method: "POST",
        body: {
          mailbox_id: Number(fd.get("mailbox_id")),
          subject_filter: sf,
          body_filter: bf,
          filter_match: fd.get("filter_match"),
          limit: Number(fd.get("limit") || 5),
          use_llm_fallback: fd.get("use_llm_fallback") === "on",
        },
      });
      const items = res.items || [];
      if (!items.length) {
        box.innerHTML = `<p class="muted small">Scanned ${res.scanned || 0} recent email(s) in <code>${esc(res.folder)}</code> — 0 matched your filter.</p>`;
        return;
      }
      box.innerHTML =
        `<div class="muted small">Scanned ${res.scanned} recent email(s) in <code>${esc(res.folder)}</code> · showing <strong>${items.length}</strong> match(es):</div>` +
        items
          .map((it, idx) => {
            const p = it.parse || {};
            const methodText = p.matched_rule_id ? `${p.parse_method} #${p.matched_rule_id}` : (p.parse_method || "none");
            return `
            <div class="card" style="margin-bottom:8px">
              <div class="card-head" style="margin-bottom:6px;flex-wrap:wrap">
                <div>
                  <strong>#${idx + 1} ${esc(it.subject || "(no subject)")}</strong>
                  <div class="muted small">From: ${esc(it.sender)} · ${esc(it.received_at || "")} · UID ${it.imap_uid}</div>
                </div>
                <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                  <span class="pill ${p.kind === "unknown" ? "pill-danger" : p.kind === "skip" ? "pill-private" : "pill-shared"}">${esc(p.kind)} (${esc(methodText)})</span>
                  <button type="button" class="btn btn-primary btn-sm" data-ingest-preview="${idx}">Ingest This</button>
                </div>
              </div>
              <details open>
                <summary class="small" style="cursor:pointer;color:var(--accent)">Email contents being parsed</summary>
                <pre class="code-box" style="margin:6px 0;white-space:pre-wrap;max-height:200px;overflow:auto">${esc(it.body_preview || "(empty)")}</pre>
              </details>
              <pre class="code-box" style="margin:6px 0 0;font-size:0.76rem">${esc(JSON.stringify({ kind: p.kind, parse_method: p.parse_method, transaction: p.transaction, bill: p.bill, reason: p.reason }, null, 2))}</pre>
            </div>`;
          })
          .join("");
      $$("[data-ingest-preview]", box).forEach((btn) => {
        btn.onclick = async () => {
          const it = items[Number(btn.dataset.ingestPreview)];
          const out = await api("/api/ingest/email", {
            method: "POST",
            body: {
              sender: it.sender,
              subject: it.subject,
              body: it.body_preview,
              received_at: it.received_at,
              owner_type: "personal",
              use_llm_fallback: true,
            },
          });
          toast(`Ingested: ${out.status}`);
          btn.disabled = true;
          btn.textContent = out.status;
          await renderSettings();
        };
      });
    } catch (err) {
      box.innerHTML = `<p class="small" style="color:var(--danger)">${esc(err.message)}</p>`;
    }
  };
  $("#notif-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const body = Object.fromEntries(fd.entries());
    if (body.user_id) body.user_id = Number(body.user_id);
    await api("/api/profile/notifications", { method: "POST", body });
    toast("Alert settings saved");
    await renderSettings();
  };
  $("#llm-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const res = await api("/api/settings/llm", {
      method: "POST",
      body: { openrouter_model: String(fd.get("openrouter_model") || "").trim() },
    });
    state.openrouterModel = res.openrouter_model;
    toast(`Model saved: ${res.openrouter_model}`);
    await renderSettings();
  };
  $("#btn-fetch-models").onclick = async () => {
    try {
      const res = await api("/api/settings/llm/models");
      const dl = $("#openrouter-model-list");
      dl.innerHTML = (res.models || [])
        .map((m) => `<option value="${esc(m.id)}">${esc(m.id)} ($${m.input_per_m}/$${m.output_per_m} per 1M)</option>`)
        .join("");
      toast(`Loaded ${(res.models || []).length} live OpenRouter models`);
    } catch (err) {
      toast(err.message);
    }
  };
  $("#add-user-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api("/api/users", { method: "POST", body: Object.fromEntries(fd.entries()) });
      e.target.reset();
      toast("Household member added");
      renderSettings();
    } catch (err) {
      toast(err.message);
    }
  };

  // Google Maps Timeline (Android Timeline.json)
  $("#timeline-import-form").onsubmit = async (e) => {
    e.preventDefault();
    const fileInput = $("#timeline-file-input");
    const file = fileInput.files && fileInput.files[0];
    if (!file) {
      toast("Choose a Timeline.json file first");
      return;
    }
    const fd = new FormData(e.target);
    const windowMin = Number(fd.get("window_minutes") || 45);
    const useCutoff = fd.get("use_start_date_cutoff") === "on";
    try {
      toast("Reading Timeline.json locally...");
      const rawText = await file.text();
      const parsed = JSON.parse(rawText);
      // Strip rawSignals GPS breadcrumbs client-side for speed and privacy
      const slim = {};
      if (Array.isArray(parsed.semanticSegments)) slim.semanticSegments = parsed.semanticSegments;
      if (Array.isArray(parsed.timelineObjects)) slim.timelineObjects = parsed.timelineObjects;
      if (!slim.semanticSegments && !slim.timelineObjects) {
        toast("Unrecognized Timeline JSON format (expected semanticSegments or timelineObjects)");
        return;
      }
      const res = await api("/api/timeline/import", {
        method: "POST",
        body: {
          data: slim,
          correlate: true,
          window_minutes: windowMin,
          use_start_date_cutoff: useCutoff,
        },
      });
      const corr = res.correlation || {};
      toast(`Imported ${res.inserted} visits · matched ${corr.matched || 0} txns (${corr.exact || 0} exact, ${corr.nearby || 0} nearby)`);
      fileInput.value = "";
      await renderSettings();
    } catch (err) {
      toast(err.message);
    }
  };
  $("#btn-timeline-recorrelate").onclick = async () => {
    try {
      const f = $("#timeline-import-form");
      const win = Number(new FormData(f).get("window_minutes") || 45);
      const res = await api("/api/timeline/correlate", {
        method: "POST",
        body: { window_minutes: win, overwrite: true },
      });
      toast(`Re-correlated: ${res.matched || 0} matched (${res.exact || 0} exact, ${res.nearby || 0} nearby, ${res.same_day || 0} same-day)`);
      await renderSettings();
    } catch (err) {
      toast(err.message);
    }
  };
  $("#btn-timeline-clear").onclick = async () => {
    await api("/api/timeline", { method: "DELETE" });
    toast("Your Timeline visits & location tags cleared");
    await renderSettings();
  };

  // Email tester
  const runIngest = async (dryRun) => {
    const f = $("#ingest-form");
    const fd = new FormData(f);
    const subj = String(fd.get("subject") || "").trim();
    const bodyTxt = String(fd.get("body") || "").trim();
    if (!subj && !bodyTxt) {
      toast("Enter at least a Subject or Email Body");
      return;
    }
    const out = $("#ingest-output");
    try {
      const res = await api("/api/ingest/email", {
        method: "POST",
        body: {
          sender: fd.get("sender"),
          owner_type: fd.get("owner_type"),
          subject: subj,
          body: bodyTxt,
          dry_run: dryRun,
        },
      });
      out.textContent = JSON.stringify(res, null, 2);
      out.classList.remove("hidden");
      toast(dryRun ? `Preview: ${res.kind}` : `Result: ${res.status}`);
      if (!dryRun) await renderSettings();
    } catch (err) {
      toast(err.message);
    }
  };
  $("#btn-preview-email").onclick = () => runIngest(true);
  $("#ingest-form").onsubmit = (e) => {
    e.preventDefault();
    runIngest(false);
  };
}

boot();
