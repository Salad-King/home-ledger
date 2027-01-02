/* HomeLedger SPA — zero-framework mobile-first PWA client */
const state = {
  user: null,
  users: [],
  accounts: [],
  currency: "INR",
  month: new Date().toISOString().slice(0, 7),
  txnScope: "all",
  txnAccountId: "",
  txnTag: "",
  txnQuery: "",
  trendMonths: 6,
  trendScope: "all",
  budgetCategories: [],
  portfolioView: "table",
  lastPortfolio: null,
  lastPortfolioHistory: null,
  mapScope: "all",
  mapPeriod: "month",
  mapTypes: "expense",
  splitsPeriod: "month",
  billStatus: "active",
  showScheduledAutopay: false,
  expandedTxnDays: {},
  tab: "overview",
  gamification: null,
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

/* ==========================================================================
   SVG Icon & Badge Medallion System (Zero Emojis)
   ========================================================================== */
const ICON_PATHS = {
  pulse: `<polyline points="2 12 6 12 8.5 5 12.5 19 15.5 9 18 12 22 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>`,
  flame: `<path d="M12 2.5c1.2 3.2 4.8 5.2 4.8 9.2a4.8 4.8 0 1 1-9.6 0c0-1.6.7-3 1.8-4.2.2 1.2.9 2.1 2 2.4-.5-2.6.2-5 1-7.4Z" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"/>`,
  bolt: `<polygon points="13 2 4.5 13 11.5 13 10.5 22 19.5 10.5 12.5 10.5 13 2" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"/>`,
  check: `<polyline points="4.5 12.5 9.5 17.5 19.5 6.5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>`,
  checkCircle: `<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.9"/><polyline points="8.5 12.2 11 14.7 15.8 9.5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>`,
  bill: `<path d="M6 3.5h12v17l-2-1.4-2 1.4-2-1.4-2 1.4-2-1.4-2 1.4v-17Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><line x1="9" y1="8.5" x2="15" y2="8.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><line x1="9" y1="12.5" x2="13.5" y2="12.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>`,
  inbox: `<path d="M4 13.5 6.5 5h11L20 13.5V19a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 19v-5.5Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M4 13.5h4.5l1.3 2.5h4.4l1.3-2.5H20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>`,
  split: `<circle cx="9.2" cy="12" r="5" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="14.8" cy="12" r="5" fill="none" stroke="currentColor" stroke-width="1.8"/>`,
  wallet: `<path d="M4 7.5A2.5 2.5 0 0 1 6.5 5H19a1 1 0 0 1 1 1v12a2 2 0 0 1-2 2H6.5A2.5 2.5 0 0 1 4 17.5v-10Z" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M15.5 11.5H20v3.5h-4.5a1.75 1.75 0 1 1 0-3.5Z" fill="none" stroke="currentColor" stroke-width="1.8"/>`,
  chart: `<line x1="4" y1="19" x2="20" y2="19" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><rect x="6" y="12" width="3" height="7" rx="0.8" fill="none" stroke="currentColor" stroke-width="1.8"/><rect x="10.5" y="8" width="3" height="11" rx="0.8" fill="none" stroke="currentColor" stroke-width="1.8"/><rect x="15" y="5" width="3" height="14" rx="0.8" fill="none" stroke="currentColor" stroke-width="1.8"/>`,
  shield: `<path d="M12 3 5 6v5.5c0 4.6 3 8.1 7 9.5 4-1.4 7-4.9 7-9.5V6l-7-3Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><polyline points="9 12 11.2 14.2 15.2 9.8" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>`,
  trophy: `<path d="M7.5 4.5h9v4.5a4.5 4.5 0 0 1-9 0V4.5Z" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M7.5 6.5H4.5v1.2a3 3 0 0 0 3 3M16.5 6.5h3v1.2a3 3 0 0 1-3 3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><line x1="12" y1="13.5" x2="12" y2="18.5" stroke="currentColor" stroke-width="1.8"/><line x1="8.5" y1="19.5" x2="15.5" y2="19.5" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>`,
  star: `<polygon points="12 3.2 14.7 8.9 21 9.7 16.4 14.1 17.6 20.4 12 17.3 6.4 20.4 7.6 14.1 3 9.7 9.3 8.9 12 3.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>`,
  sync: `<path d="M20 12a8 8 0 1 1-2.3-5.6" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/><polyline points="20 4 20 8.5 15.5 8.5" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>`,
  arrowRight: `<line x1="5" y1="12" x2="19" y2="12" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><polyline points="13 6 19 12 13 18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>`,
  target: `<circle cx="12" cy="12" r="8.5" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="12" cy="12" r="4.5" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="12" cy="12" r="1.4" fill="currentColor"/>`,
  lock: `<rect x="5.5" y="10.5" width="13" height="9.5" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>`,
  spark: `<path d="M12 3 14 9l6 2-6 2-2 6-2-6-6-2 6-2 2-6Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>`,
  soundOn: `<polygon points="5 9.5 9 9.5 13.5 5.5 13.5 18.5 9 14.5 5 14.5 5 9.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M16.5 9a4.2 4.2 0 0 1 0 6M18.8 6.8a7.4 7.4 0 0 1 0 10.4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>`,
  soundOff: `<polygon points="5 9.5 9 9.5 13.5 5.5 13.5 18.5 9 14.5 5 14.5 5 9.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><line x1="16.5" y1="9.5" x2="21" y2="14.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><line x1="21" y1="9.5" x2="16.5" y2="14.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>`,
  motion: `<circle cx="15.5" cy="12" r="5" fill="none" stroke="currentColor" stroke-width="1.8"/><line x1="4" y1="8.5" x2="9" y2="8.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><line x1="3" y1="12" x2="8" y2="12" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><line x1="5" y1="15.5" x2="9" y2="15.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>`,
  close: `<line x1="6" y1="6" x2="18" y2="18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><line x1="18" y1="6" x2="6" y2="18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>`,
  plus: `<line x1="12" y1="5" x2="12" y2="19" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><line x1="5" y1="12" x2="19" y2="12" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>`,
  trash: `<path d="M4.5 7h15M9.5 7V5h5v2M7 7l1 12.5a1 1 0 0 0 1 .9h6a1 1 0 0 0 1-.9L17 7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>`,
  edit: `<path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17v3Z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>`,
};

function iconSvg(name, cls = "") {
  const body = ICON_PATHS[name] || ICON_PATHS.spark;
  const classAttr = cls ? ` class="${esc(cls)}"` : "";
  return `<svg${classAttr} viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true" focusable="false">${body}</svg>`;
}

const BADGE_GLYPHS = {
  first_checkin: (fg) => `<polyline points="7 16 10.5 16 12.8 10 15.6 22 18.2 13.5 20.5 16 25 16" fill="none" stroke="${fg}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>`,
  streak_7: (fg) => `<path d="M16 7.5c1.5 3.4 5 5.6 5 9.8a5 5 0 0 1-10 0c0-1.9.8-3.6 2.1-4.8.2 1.4 1 2.4 2.1 2.7-.5-2.6.1-5.2.8-7.7Z" fill="none" stroke="${fg}" stroke-width="2" stroke-linejoin="round"/>`,
  streak_30: (fg) => `<path d="M8.5 21h15l1.2-9-4.7 3.2L16 8.5l-4 6.7-4.7-3.2 1.2 9Z" fill="none" stroke="${fg}" stroke-width="1.9" stroke-linejoin="round"/><line x1="10" y1="23.8" x2="22" y2="23.8" stroke="${fg}" stroke-width="2" stroke-linecap="round"/>`,
  first_bill_paid: (fg) => `<path d="M10.5 8h11v16l-2.2-1.4-2.2 1.4-2.2-1.4-2.2 1.4-2.2-1.4V8Z" fill="none" stroke="${fg}" stroke-width="1.8" stroke-linejoin="round"/><polyline points="13 15.2 15.2 17.5 19.3 12.8" fill="none" stroke="${fg}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>`,
  bill_streak_5: (fg) => `<path d="M16 7 9.5 9.6v5.2c0 4.5 2.7 7.9 6.5 9.5 3.8-1.6 6.5-5 6.5-9.5V9.6L16 7Z" fill="none" stroke="${fg}" stroke-width="1.9" stroke-linejoin="round"/><polyline points="12.6 15.2 16 12.5 19.4 15.2" fill="none" stroke="${fg}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><polyline points="12.6 18.4 16 15.7 19.4 18.4" fill="none" stroke="${fg}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>`,
  zero_inbox: (fg) => `<path d="M8.5 16.5 10.6 9.5h10.8l2.1 7v5a1.5 1.5 0 0 1-1.5 1.5H10a1.5 1.5 0 0 1-1.5-1.5v-5Z" fill="none" stroke="${fg}" stroke-width="1.8" stroke-linejoin="round"/><polyline points="12.6 15.8 15.1 18.2 19.6 13" fill="none" stroke="${fg}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>`,
  split_settler: (fg) => `<circle cx="13" cy="16" r="5" fill="none" stroke="${fg}" stroke-width="2"/><circle cx="19" cy="16" r="5" fill="none" stroke="${fg}" stroke-width="2"/><circle cx="16" cy="16" r="1.4" fill="${fg}"/>`,
  budget_keeper: (fg) => `<path d="M16 7.2 9.5 9.8v5.2c0 4.3 2.7 7.6 6.5 9.2 3.8-1.6 6.5-4.9 6.5-9.2V9.8L16 7.2Z" fill="none" stroke="${fg}" stroke-width="1.8" stroke-linejoin="round"/><line x1="12.2" y1="18.2" x2="19.8" y2="18.2" stroke="${fg}" stroke-width="1.8" stroke-linecap="round"/><line x1="12.2" y1="14.5" x2="17.2" y2="14.5" stroke="${fg}" stroke-width="1.8" stroke-linecap="round"/>`,
  savings_20: (fg) => `<circle cx="16" cy="16" r="7.5" fill="none" stroke="${fg}" stroke-width="1.8" stroke-opacity="0.45"/><path d="M16 8.5A7.5 7.5 0 0 1 23.2 13.8L16 16V8.5Z" fill="${fg}"/>`,
  savings_35: (fg) => `<polygon points="16 7 23.5 13 20.5 23 11.5 23 8.5 13 16 7" fill="none" stroke="${fg}" stroke-width="1.9" stroke-linejoin="round"/><polyline points="12.5 17 16 12.2 19.5 17" fill="none" stroke="${fg}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><line x1="16" y1="12.5" x2="16" y2="19.8" stroke="${fg}" stroke-width="1.9" stroke-linecap="round"/>`,
  portfolio_starter: (fg) => `<polyline points="9 20.5 13.2 16 16.8 18 22.8 10.8" fill="none" stroke="${fg}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/><polyline points="18.8 10.5 23 10.5 23 14.8" fill="none" stroke="${fg}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="13.2" cy="16" r="1.4" fill="${fg}"/>`,
  fd_builder: (fg) => `<rect x="8.5" y="18.5" width="15" height="4.2" rx="1.2" fill="none" stroke="${fg}" stroke-width="1.8"/><rect x="10.2" y="13.5" width="11.6" height="4" rx="1.2" fill="none" stroke="${fg}" stroke-width="1.8"/><rect x="12" y="8.8" width="8" height="3.8" rx="1.2" fill="none" stroke="${fg}" stroke-width="1.8"/>`,
  level_5: (fg) => `<polygon points="16 7.2 18.7 12.8 24.8 13.6 20.4 17.8 21.5 23.8 16 20.8 10.5 23.8 11.6 17.8 7.2 13.6 13.3 12.8 16 7.2" fill="none" stroke="${fg}" stroke-width="1.9" stroke-linejoin="round"/><circle cx="16" cy="16.2" r="2.2" fill="${fg}"/>`,
  level_10: (fg) => `<polygon points="16 6.5 22.6 9.4 25.5 16 22.6 22.6 16 25.5 9.4 22.6 6.5 16 9.4 9.4 16 6.5" fill="none" stroke="${fg}" stroke-width="1.9" stroke-linejoin="round"/><polygon points="16 9.8 18.1 13.9 22.2 16 18.1 18.1 16 22.2 13.9 18.1 9.8 16 13.9 13.9 16 9.8" fill="${fg}"/>`,
};

function badgeSvg(key, unlocked = false) {
  const isJade = key === "zero_inbox" || key === "split_settler" || key === "budget_keeper" || key === "portfolio_starter" || key === "fd_builder";
  const tone = isJade ? "var(--accent)" : "var(--gold)";
  const toneSoft = isJade ? "var(--accent-soft)" : "var(--gold-soft)";
  const ringStroke = unlocked ? tone : "var(--border-strong)";
  const rimBg = unlocked ? toneSoft : "var(--surface-2)";
  const rimOpacity = unlocked ? "1" : "0.75";
  const innerStroke = unlocked ? tone : "var(--muted)";
  const fg = unlocked ? tone : "var(--muted)";
  const sheen = unlocked
    ? `<path d="M8 10.5A11 11 0 0 1 24 10.5" fill="none" stroke="var(--surface)" stroke-opacity="0.55" stroke-width="1.4" stroke-linecap="round"/>`
    : "";
  const glyph = (BADGE_GLYPHS[key] || BADGE_GLYPHS.level_5)(fg);
  const seal = unlocked
    ? `<circle cx="16" cy="16" r="14" fill="${rimBg}" fill-opacity="${rimOpacity}" stroke="${ringStroke}" stroke-width="2"/><circle cx="16" cy="16" r="11.2" fill="none" stroke="${innerStroke}" stroke-width="1.2" stroke-opacity="0.5"/>${sheen}`
    : `<circle cx="16" cy="16" r="14" fill="${rimBg}" fill-opacity="${rimOpacity}" stroke="${ringStroke}" stroke-width="1.6" stroke-dasharray="3 2.5"/><circle cx="16" cy="16" r="11" fill="none" stroke="${innerStroke}" stroke-width="1" stroke-opacity="0.35"/>`;
  return `<svg viewBox="0 0 32 32" width="32" height="32" aria-hidden="true" focusable="false">${seal}${glyph}</svg>`;
}

/* ==========================================================================
   Motion Engine, Rolling Numerals & Celebration FX (iOS / Android / Web)
   ========================================================================== */
const _counterRafs = new WeakMap();
const _counterVals = new Map();

function resetCounters() {
  for (const el of _counterVals.keys()) {
    const rafId = _counterRafs.get(el);
    if (rafId) {
      cancelAnimationFrame(rafId);
      _counterRafs.delete(el);
    }
  }
  _counterVals.clear();
  for (const sel of [
    "#stat-home-total",
    "#stat-personal-spend",
    "#stat-investments",
    "#stat-bills-due",
    "#stat-net-portfolio",
  ]) {
    const el = $(sel);
    if (el) {
      const rafId = _counterRafs.get(el);
      if (rafId) {
        cancelAnimationFrame(rafId);
        _counterRafs.delete(el);
      }
      el.textContent = "₹0.00";
    }
  }
}
const _fxState = {
  canvas: null,
  ctx: null,
  particles: [],
  rings: [],
  rafId: 0,
  lastTs: 0,
  resizeBound: false,
};
const _audioState = {
  ctx: null,
  unlockBound: false,
};
const _bannerQueue = [];
let _bannerShowing = false;
let _bannerTimer = null;
let _revealObserver = null;
let _resizeRaf = 0;

function isReducedMotion() {
  try {
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return true;
  } catch {}
  return state.gamification?.preferences?.motion_mode === "reduced";
}

function applyMotionPreference(mode) {
  const normalized = mode === "reduced" ? "reduced" : "full";
  document.documentElement.dataset.motion = normalized;
  if (normalized === "reduced") {
    $$(".btn-magnetic").forEach((btn) => {
      btn.style.transform = "";
    });
    $$("[data-reveal]:not(.is-visible)").forEach((el) => {
      el.classList.add("is-visible");
    });
  }
}

function animateCounter(el, targetValue, formatter = (v) => String(Math.round(v))) {
  if (!el) return;
  const prevRaf = _counterRafs.get(el);
  if (prevRaf) cancelAnimationFrame(prevRaf);
  const target = Number(targetValue);
  if (!Number.isFinite(target) || isReducedMotion()) {
    el.textContent = formatter(Number.isFinite(target) ? target : 0);
    _counterVals.set(el, Number.isFinite(target) ? target : 0);
    return;
  }
  const startVal = _counterVals.has(el) ? Number(_counterVals.get(el)) : 0;
  if (Math.abs(target - startVal) < 0.01) {
    el.textContent = formatter(target);
    _counterVals.set(el, target);
    return;
  }
  const duration = 520;
  const startTs = performance.now();
  const step = (now) => {
    const t = Math.min(1, Math.max(0, (now - startTs) / duration));
    const eased = t === 1 ? 1 : 1 - Math.pow(2, -10 * t);
    const val = startVal + (target - startVal) * eased;
    el.textContent = formatter(val);
    if (t < 1) {
      _counterRafs.set(el, requestAnimationFrame(step));
    } else {
      _counterVals.set(el, target);
      _counterRafs.delete(el);
    }
  };
  _counterRafs.set(el, requestAnimationFrame(step));
}

function updateTabIndicator(activeBtn, opts = {}) {
  const btn = activeBtn || $(".tab-btn.active");
  if (!btn || btn.classList.contains("hidden")) return;
  const nav = btn.closest(".tab-nav");
  if (!nav) return;
  const indicator = nav.querySelector(".tab-indicator");
  if (!indicator) return;
  const navRect = nav.getBoundingClientRect();
  const btnRect = btn.getBoundingClientRect();
  if (!btnRect.width || !navRect.width) return;

  const x = btnRect.left - navRect.left + nav.scrollLeft;
  const width = btnRect.width;
  const firstPaint = !indicator.classList.contains("is-ready");

  if (firstPaint) {
    indicator.style.transition = "none";
    indicator.style.width = `${width}px`;
    indicator.style.transform = `translate3d(${x}px, 0, 0)`;
    void indicator.offsetWidth;
    indicator.style.transition = "";
    indicator.classList.add("is-ready");
  } else {
    indicator.style.width = `${width}px`;
    indicator.style.transform = `translate3d(${x}px, 0, 0)`;
  }
  nav.classList.add("has-indicator");

  if (opts.scrollIntoView && typeof btn.scrollIntoView === "function") {
    try {
      btn.scrollIntoView({
        behavior: isReducedMotion() ? "auto" : "smooth",
        inline: "nearest",
        block: "nearest",
      });
    } catch {}
  }
}

function initMagneticButtons() {
  let pointerFine = false;
  try {
    pointerFine = !!(window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches);
  } catch {
    return;
  }
  if (!pointerFine) return;
  $$(".btn-magnetic").forEach((btn) => {
    if (btn.dataset.magneticBound === "1") return;
    btn.dataset.magneticBound = "1";
    let rafId = 0;
    const onMove = (e) => {
      if (isReducedMotion() || btn.disabled) return;
      const r = btn.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const dx = (e.clientX - (r.left + r.width / 2)) * 0.14;
      const dy = (e.clientY - (r.top + r.height / 2)) * 0.14;
      const cx = Math.max(-5, Math.min(5, dx));
      const cy = Math.max(-4, Math.min(4, dy));
      if (rafId) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(() => {
        btn.style.transform = `translate3d(${cx.toFixed(1)}px, ${cy.toFixed(1)}px, 0)`;
        rafId = 0;
      });
    };
    const onReset = () => {
      if (rafId) cancelAnimationFrame(rafId);
      rafId = 0;
      btn.style.transform = "";
    };
    btn.addEventListener("pointermove", onMove, { passive: true });
    btn.addEventListener("pointerleave", onReset);
    btn.addEventListener("blur", onReset);
  });
}

function initScrollReveals() {
  const els = $$("[data-reveal]:not(.is-visible)");
  if (!els.length) return;
  if (isReducedMotion() || typeof IntersectionObserver !== "function") {
    els.forEach((el) => el.classList.add("is-visible"));
    return;
  }
  if (!_revealObserver) {
    _revealObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting || entry.boundingClientRect.top <= window.innerHeight) {
            entry.target.classList.add("is-visible");
            _revealObserver.unobserve(entry.target);
          }
        }
      },
      { threshold: 0.04, rootMargin: "0px 0px 40px 0px" }
    );
  }
  const vh = window.innerHeight || 800;
  for (const el of els) {
    const r = el.getBoundingClientRect();
    if (r.top < vh + 40 && r.bottom >= -40) {
      el.classList.add("is-visible");
    } else {
      _revealObserver.observe(el);
    }
  }
}

function triggerHaptic(pattern = 8) {
  try {
    if (typeof navigator !== "undefined" && typeof navigator.vibrate === "function" && !isReducedMotion()) {
      navigator.vibrate(pattern);
    }
  } catch {
    // Safe no-op on iOS Safari and unsupported browsers
  }
}

function _getAudioContext() {
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return null;
  if (!_audioState.ctx) {
    try {
      _audioState.ctx = new AudioCtx();
    } catch {
      return null;
    }
  }
  return _audioState.ctx;
}

function _bindAudioUnlock() {
  if (_audioState.unlockBound) return;
  _audioState.unlockBound = true;
  const unlock = () => {
    if (!state.gamification?.preferences?.sound_enabled) return;
    const ctx = _getAudioContext();
    if (!ctx) return;
    if (ctx.state === "suspended") {
      ctx.resume().then(() => {
        if (ctx.state === "running") {
          document.removeEventListener("pointerdown", unlock);
          document.removeEventListener("keydown", unlock);
        }
      }).catch(() => {});
      return;
    }
    if (ctx.state === "running") {
      document.removeEventListener("pointerdown", unlock);
      document.removeEventListener("keydown", unlock);
    }
  };
  document.addEventListener("pointerdown", unlock, { passive: true });
  document.addEventListener("keydown", unlock, { passive: true });
}

function playChime(kind = "xp") {
  if (!state.gamification?.preferences?.sound_enabled) return;
  const ctx = _getAudioContext();
  if (!ctx) return;
  try {
    if (ctx.state === "suspended") {
      ctx.resume().catch(() => {});
    }
    const now = ctx.currentTime;
    const presets = {
      xp: [
        { freq: 587.33, start: 0, dur: 0.16, gain: 0.045 },
        { freq: 880.0, start: 0.055, dur: 0.21, gain: 0.04 },
      ],
      badge: [
        { freq: 523.25, start: 0, dur: 0.16, gain: 0.045 },
        { freq: 659.25, start: 0.06, dur: 0.18, gain: 0.045 },
        { freq: 1046.5, start: 0.12, dur: 0.16, gain: 0.05 },
      ],
      level: [
        { freq: 523.25, start: 0, dur: 0.18, gain: 0.05 },
        { freq: 783.99, start: 0.065, dur: 0.18, gain: 0.05 },
        { freq: 1046.5, start: 0.12, dur: 0.16, gain: 0.055 },
      ],
    };
    const notes = presets[kind] || presets.xp;
    for (const n of notes) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(n.freq, now + n.start);
      const peak = Math.min(0.06, n.gain);
      const end = Math.min(now + 0.28, now + n.start + n.dur);
      gain.gain.setValueAtTime(0.0001, now + n.start);
      gain.gain.exponentialRampToValueAtTime(peak, now + n.start + 0.018);
      gain.gain.exponentialRampToValueAtTime(0.0001, end);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + n.start);
      osc.stop(end + 0.01);
    }
  } catch {
    // Never break user flows if Web Audio is blocked
  }
}

function _ensureFxCanvas() {
  let canvas = $("#fx-canvas");
  if (!canvas) {
    canvas = document.createElement("canvas");
    canvas.id = "fx-canvas";
    canvas.className = "fx-canvas";
    canvas.setAttribute("aria-hidden", "true");
    document.body.appendChild(canvas);
  }
  if (_fxState.canvas !== canvas) {
    _fxState.canvas = canvas;
    _fxState.ctx = canvas.getContext ? canvas.getContext("2d") : null;
  }
  if (!_fxState.ctx) return null;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const w = window.innerWidth || 1;
  const h = window.innerHeight || 1;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;
  }
  _fxState.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  if (!_fxState.resizeBound) {
    _fxState.resizeBound = true;
    window.addEventListener(
      "resize",
      () => {
        if (_fxState.rafId) _ensureFxCanvas();
      },
      { passive: true }
    );
  }
  return _fxState.ctx;
}

function _originCoords(originEl) {
  const vw = window.innerWidth || 390;
  const vh = window.innerHeight || 700;
  if (originEl && typeof originEl.getBoundingClientRect === "function") {
    const r = originEl.getBoundingClientRect();
    if (r.width || r.height) {
      return {
        x: Math.max(24, Math.min(vw - 24, r.left + r.width / 2)),
        y: Math.max(24, Math.min(vh - 24, r.top + r.height / 2)),
      };
    }
  }
  return { x: vw / 2, y: vh * 0.34 };
}

function _tickFx(ts) {
  const ctx = _fxState.ctx;
  if (!ctx) {
    _fxState.rafId = 0;
    return;
  }
  const dt = Math.min(0.05, Math.max(0.001, (ts - (_fxState.lastTs || ts)) / 1000));
  _fxState.lastTs = ts;
  const w = window.innerWidth || 1;
  const h = window.innerHeight || 1;
  ctx.clearRect(0, 0, w, h);

  // Expanding geometric shockwave rings
  for (let i = _fxState.rings.length - 1; i >= 0; i -= 1) {
    const ring = _fxState.rings[i];
    ring.age += dt;
    if (ring.age >= ring.life) {
      _fxState.rings.splice(i, 1);
      continue;
    }
    const p = ring.age / ring.life;
    const eased = 1 - Math.pow(1 - p, 3);
    const radius = ring.r0 + (ring.r1 - ring.r0) * eased;
    ctx.save();
    ctx.globalAlpha = (1 - p) * 0.55;
    ctx.strokeStyle = ring.color;
    ctx.lineWidth = Math.max(1, 3 * (1 - p));
    ctx.beginPath();
    ctx.arc(ring.x, ring.y, radius, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();
  }

  // Geometric particles (shards, squares, dots)
  for (let i = _fxState.particles.length - 1; i >= 0; i -= 1) {
    const pt = _fxState.particles[i];
    pt.age += dt;
    if (pt.age >= pt.life) {
      _fxState.particles.splice(i, 1);
      continue;
    }
    pt.vy += pt.gravity * dt;
    pt.vx *= pt.drag;
    pt.x += pt.vx * dt;
    pt.y += pt.vy * dt;
    pt.rot += pt.vrot * dt;
    const p = pt.age / pt.life;
    const alpha = p > 0.65 ? Math.max(0, 1 - (p - 0.65) / 0.35) : 1;
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.translate(pt.x, pt.y);
    ctx.rotate(pt.rot);
    ctx.fillStyle = pt.color;
    if (pt.shape === "rect") {
      ctx.fillRect(-pt.size, -pt.size * 0.52, pt.size * 2, pt.size * 1.04);
    } else if (pt.shape === "diamond") {
      ctx.beginPath();
      ctx.moveTo(0, -pt.size);
      ctx.lineTo(pt.size * 0.78, 0);
      ctx.lineTo(0, pt.size);
      ctx.lineTo(-pt.size * 0.78, 0);
      ctx.closePath();
      ctx.fill();
    } else {
      ctx.beginPath();
      ctx.arc(0, 0, pt.size * 0.68, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  if (_fxState.particles.length || _fxState.rings.length) {
    _fxState.rafId = requestAnimationFrame(_tickFx);
  } else {
    ctx.clearRect(0, 0, w, h);
    _fxState.rafId = 0;
    _fxState.lastTs = 0;
  }
}

function celebrateBurst(originEl, intensity = "normal") {
  if (isReducedMotion()) return;
  const ctx = _ensureFxCanvas();
  if (!ctx) return;
  const { x, y } = _originCoords(originEl);
  const palette = ["#0E7C66", "#2DD4A8", "#F4C430", "#C98A00", "#F97066"];
  const shapes = ["rect", "diamond", "dot"];
  const targetCount = intensity === "big" ? 42 : intensity === "small" ? 18 : 28;
  const room = Math.max(0, 42 - _fxState.particles.length);
  const count = Math.min(targetCount, room);

  for (let i = 0; i < count; i += 1) {
    const angle = (Math.PI * 2 * i) / Math.max(1, count) + (Math.random() - 0.5) * 0.45;
    const speed = (intensity === "big" ? 160 : 120) + Math.random() * (intensity === "big" ? 190 : 140);
    _fxState.particles.push({
      x,
      y,
      vx: Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed - (intensity === "big" ? 95 : 70),
      gravity: 420 + Math.random() * 160,
      drag: 0.985,
      size: 3.4 + Math.random() * 3.2,
      rot: Math.random() * Math.PI * 2,
      vrot: (Math.random() - 0.5) * 10,
      life: 0.62 + Math.random() * 0.42, // <= 1.04s
      age: 0,
      color: palette[i % palette.length],
      shape: shapes[i % shapes.length],
    });
  }

  _fxState.rings.push({
    x,
    y,
    r0: 10,
    r1: intensity === "big" ? 96 : 64,
    life: 0.48,
    age: 0,
    color: intensity === "big" ? "#F4C430" : "#2DD4A8",
  });

  if (!_fxState.rafId) {
    _fxState.lastTs = performance.now();
    _fxState.rafId = requestAnimationFrame(_tickFx);
  }
}

function floatXp(originEl, text, variant = "gold") {
  if (!text || isReducedMotion()) return;
  const { x, y } = _originCoords(originEl);
  const vw = window.innerWidth || 390;
  const vh = window.innerHeight || 700;
  const pill = document.createElement("div");
  pill.className = variant === "jade" ? "xp-float is-jade" : "xp-float";
  pill.textContent = String(text);
  pill.style.left = `${Math.max(56, Math.min(vw - 56, x))}px`;
  pill.style.top = `${Math.max(36, Math.min(vh - 48, y - 10))}px`;
  document.body.appendChild(pill);
  let removed = false;
  const cleanup = () => {
    if (removed) return;
    removed = true;
    pill.remove();
  };
  pill.addEventListener("animationend", cleanup, { once: true });
  setTimeout(cleanup, 1100);
}

function _pumpBadgeBanner() {
  if (_bannerShowing || !_bannerQueue.length) return;
  _bannerShowing = true;
  const item = _bannerQueue.shift();
  let banner = $("#badge-pop-banner");
  if (!banner) {
    banner = document.createElement("div");
    banner.id = "badge-pop-banner";
    banner.className = "badge-pop-banner hidden";
    banner.setAttribute("role", "status");
    banner.setAttribute("aria-live", "polite");
    document.body.appendChild(banner);
  }
  const medalHtml = item.badgeKey
    ? badgeSvg(item.badgeKey, true)
    : iconSvg(item.isLevelUp ? "trophy" : "spark", "badge-pop-icon");
  banner.innerHTML = `
    <div class="badge-medallion">${medalHtml}</div>
    <div>
      <div class="badge-pop-title">${esc(item.title || "Achievement Unlocked")}</div>
      ${item.subtitle ? `<div class="badge-pop-sub">${esc(item.subtitle)}</div>` : ""}
    </div>
  `;
  banner.classList.remove("hidden");
  // Restart spring animation cleanly when consecutive banners fire
  banner.style.animation = "none";
  void banner.offsetWidth;
  banner.style.animation = "";

  clearTimeout(_bannerTimer);
  _bannerTimer = setTimeout(() => {
    banner.classList.add("hidden");
    _bannerShowing = false;
    if (_bannerQueue.length) {
      setTimeout(_pumpBadgeBanner, 180);
    }
  }, item.isLevelUp ? 3600 : 3000);
}

function showBadgeBanner(item) {
  if (!item) return;
  _bannerQueue.push(item);
  _pumpBadgeBanner();
}

function _syncTopbarXpFromState() {
  const g = state.gamification;
  if (!g || !g.level) return;
  const lvlEl = $("#xp-pill-lvl");
  const xpEl = $("#xp-pill-xp");
  const fillEl = $("#xp-pill-fill");
  const streakEl = $("#xp-pill-streak");
  if (lvlEl) lvlEl.textContent = String(g.level.level || 1);
  if (xpEl) xpEl.textContent = `${Number(g.level.total_xp || 0).toLocaleString("en-IN")} XP`;
  if (fillEl) fillEl.style.width = `${Math.max(0, Math.min(100, Number(g.level.progress_pct || 0)))}%`;
  if (streakEl) streakEl.textContent = `${Number(g.streaks?.checkin ?? g.state?.checkin_streak ?? 0)}d`;
}

function handleGamificationDelta(delta, originEl = null, opts = {}) {
  if (!delta || typeof delta !== "object") return;
  const xpGained = Number(delta.xp_gained || 0);
  const newBadges = Array.isArray(delta.new_badges) ? delta.new_badges : [];
  const levelUp = delta.level_up && typeof delta.level_up === "object" ? delta.level_up : null;
  const questsCompleted = Array.isArray(delta.quests_completed) ? delta.quests_completed : [];
  if (xpGained <= 0 && !newBadges.length && !levelUp && !questsCompleted.length) return;

  // Optimistically nudge cached state so topbar pill updates instantly
  if (!opts.skipOptimisticXp && xpGained > 0 && state.gamification?.level) {
    const nextXp = Math.max(0, Number(state.gamification.level.total_xp || 0) + xpGained);
    const lvl = Math.floor(Math.sqrt(nextXp / 100)) + 1;
    const floor = (lvl - 1) * (lvl - 1) * 100;
    const ceil = lvl * lvl * 100;
    const pct = Math.min(100, Math.max(0, ((nextXp - floor) / Math.max(1, ceil - floor)) * 100));
    state.gamification.level.total_xp = nextXp;
    state.gamification.level.level = lvl;
    state.gamification.level.level_floor_xp = floor;
    state.gamification.level.next_level_xp = ceil;
    state.gamification.level.progress_pct = Math.round(pct * 10) / 10;
    if (levelUp?.title) state.gamification.level.title = levelUp.title;
    _syncTopbarXpFromState();
  }

  const ringWrap = $(".momentum-ring-wrap");
  if (ringWrap && !isReducedMotion()) {
    ringWrap.classList.remove("is-popping");
    void ringWrap.offsetWidth;
    ringWrap.classList.add("is-popping");
  }

  if (xpGained > 0) {
    floatXp(originEl, `+${xpGained} XP`, levelUp || newBadges.length ? "gold" : "jade");
  }

  if (levelUp) {
    celebrateBurst(originEl, "big");
    triggerHaptic([16, 28, 22]);
    playChime("level");
    showBadgeBanner({
      title: `Level ${levelUp.to_level || ""} Reached`,
      subtitle: levelUp.title || "Momentum unlocked",
      isLevelUp: true,
    });
  } else if (newBadges.length) {
    celebrateBurst(originEl, "big");
    triggerHaptic([14, 30, 18]);
    playChime("badge");
  } else if (questsCompleted.length || xpGained > 0) {
    celebrateBurst(originEl, questsCompleted.length ? "normal" : "small");
    triggerHaptic(xpGained >= 20 ? [12, 24, 12] : 8);
    playChime(questsCompleted.length ? "badge" : "xp");
  }

  for (const b of newBadges) {
    showBadgeBanner({
      title: b.title || "Badge Unlocked",
      subtitle: b.description || "",
      badgeKey: b.key || "",
      isLevelUp: false,
    });
  }
}

/* ==========================================================================
   Gamification UI — Pulse Stage, Shared Home Challenges & Trophy Drawer
   ========================================================================== */
const MOMENTUM_RING_CIRC = 2 * Math.PI * 36;
const CHALLENGE_METRIC_LABELS = {
  home_spend_cap: "Home Spend Cap",
  shared_bills_paid: "Shared Bills Paid",
  shared_txn_target: "Shared Transactions",
};
const CHALLENGE_STATUS_META = {
  on_track: { label: "On track", pill: "pill-shared", bar: "" },
  over: { label: "Over cap", pill: "pill-danger", bar: "is-over" },
  in_progress: { label: "In progress", pill: "pill-inv", bar: "" },
  completed: { label: "Completed", pill: "pill-gold", bar: "is-done" },
  missed: { label: "Missed", pill: "pill-private", bar: "is-warn" },
};
let _trophyReturnFocusEl = null;
let _challengeReturnFocusEl = null;
let _loadGamiSeq = 0;

function questIconName(key) {
  const map = {
    daily_pulse: "pulse",
    clear_review: "inbox",
    bill_crusher: "bill",
    balance_check: "wallet",
    budget_guardian: "shield",
    split_settler: "split",
  };
  return map[key] || "spark";
}

function formatGamiEventTime(iso) {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return String(iso).slice(0, 10);
    return dt.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
  } catch {
    return String(iso).slice(0, 10);
  }
}

function setRingOffset(el, progressPct) {
  if (!el) return;
  const pct = Math.max(0, Math.min(100, Number(progressPct || 0)));
  el.setAttribute("stroke-dasharray", MOMENTUM_RING_CIRC.toFixed(2));
  el.setAttribute("stroke-dashoffset", (MOMENTUM_RING_CIRC * (1 - pct / 100)).toFixed(2));
}

function renderQuestRowHtml(q) {
  const isDone = !!q.completed;
  const isOver = q.status === "over";
  const xpText = isDone ? "Done" : `+${Number(q.xp || 0)} XP`;
  const icon = isDone ? iconSvg("check") : iconSvg(questIconName(q.key));
  const actionTab = esc(q.action_tab || "overview");
  const titleText = esc(q.title || "Quest");
  const descText = esc(q.description || "");
  return `<button type="button" class="quest-row${isDone ? " is-done" : ""}" data-quest-tab="${actionTab}" data-quest-key="${esc(q.key || "")}">
    <span class="quest-icon">${icon}</span>
    <span class="quest-body">
      <div class="quest-title">${titleText}</div>
      <div class="quest-meta">${isOver ? `<span style="color:var(--danger);font-weight:700">Alert:</span> ` : ""}${descText}</div>
    </span>
    <span class="quest-xp">${esc(xpText)}</span>
  </button>`;
}

function bindQuestRowClicks(container) {
  if (!container) return;
  $$(".quest-row[data-quest-tab]", container).forEach((btn) => {
    btn.onclick = () => {
      const targetTab = btn.dataset.questTab || "overview";
      if (btn.dataset.questKey === "daily_pulse") {
        const claimBtn = $("#btn-claim-pulse");
        if (claimBtn && !claimBtn.disabled) {
          closeTrophyDrawer();
          if (state.tab !== "overview") {
            loadTab("overview").then(() => {
              const b = $("#btn-claim-pulse");
              if (b && !b.disabled) b.focus();
            });
          } else {
            claimBtn.focus();
          }
          return;
        }
      }
      closeTrophyDrawer();
      if (targetTab !== state.tab) {
        loadTab(targetTab);
      } else if (btn.dataset.questKey === "budget_guardian") {
        const bc = $("#budgets-card");
        if (bc && typeof bc.scrollIntoView === "function") {
          bc.scrollIntoView({ behavior: isReducedMotion() ? "auto" : "smooth", block: "start" });
        }
      }
    };
  });
}

function renderPulseMomentum(data) {
  if (!data || !data.level) return;
  const lvl = data.level;
  const streaks = data.streaks || {};
  const checkinStreak = Number(streaks.checkin ?? data.state?.checkin_streak ?? 0);
  const lastCheckin = String(data.state?.last_checkin_date || "");
  const todayIso = String(data.today || "");
  const claimedToday = !!(todayIso && lastCheckin === todayIso);

  setRingOffset($("#momentum-ring"), lvl.progress_pct);
  const numEl = $("#momentum-level-num");
  const titleEl = $("#momentum-level-title");
  const xpEl = $("#momentum-xp-text");
  const streakChip = $("#momentum-streak-chip");
  if (numEl) numEl.textContent = String(lvl.level || 1);
  if (titleEl) titleEl.textContent = String(lvl.title || "Ledger Rookie");
  if (xpEl) {
    xpEl.textContent = `${Number(lvl.total_xp || 0).toLocaleString("en-IN")} / ${Number(lvl.next_level_xp || 100).toLocaleString("en-IN")} XP`;
  }
  if (streakChip) {
    streakChip.innerHTML = `${iconSvg("flame")}<span>${esc(`${checkinStreak}d streak`)}</span>`;
  }

  const claimBtn = $("#btn-claim-pulse");
  if (claimBtn) {
    if (claimedToday) {
      claimBtn.disabled = true;
      claimBtn.classList.add("is-claimed");
      claimBtn.classList.remove("btn-magnetic");
      claimBtn.style.transform = "";
      claimBtn.innerHTML = `${iconSvg("checkCircle")}<span>Claimed today</span>`;
    } else {
      claimBtn.disabled = false;
      claimBtn.classList.remove("is-claimed");
      claimBtn.classList.add("btn-magnetic");
      claimBtn.innerHTML = `${iconSvg("pulse")}<span>Claim Daily Pulse (+10 XP)</span>`;
    }
  }

  const questBox = $("#momentum-quests");
  if (questBox) {
    const allQuests = Array.isArray(data.quests) ? data.quests : [];
    const activeFirst = [
      ...allQuests.filter((q) => !q.completed),
      ...allQuests.filter((q) => q.completed),
    ].slice(0, 3);
    questBox.innerHTML = activeFirst.length
      ? activeFirst.map(renderQuestRowHtml).join("")
      : `<div class="muted small center" style="padding:8px 0">All caught up for now.</div>`;
    bindQuestRowClicks(questBox);
  }
  initMagneticButtons();
}

function renderHomeChallenges(data) {
  const box = $("#home-challenges-list");
  if (!box) return;
  const challenges = Array.isArray(data?.challenges) ? data.challenges : [];
  if (!challenges.length) {
    box.innerHTML = `<div class="challenge-empty">
      <span>No shared Home challenge for <strong>${esc(formatMonthLabel(state.month))}</strong> yet. Set a co-op spend cap, bills goal, or shared transaction target.</span>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-empty-add-challenge">${iconSvg("plus")}<span>Create Goal</span></button>
    </div>`;
    const emptyBtn = $("#btn-empty-add-challenge");
    if (emptyBtn) emptyBtn.onclick = () => openChallengeModal(null, emptyBtn);
    return;
  }

  box.innerHTML = challenges
    .map((ch) => {
      const metric = String(ch.metric || "home_spend_cap");
      const metricLabel = CHALLENGE_METRIC_LABELS[metric] || metric;
      const stMeta = CHALLENGE_STATUS_META[ch.status] || CHALLENGE_STATUS_META.in_progress;
      const pct = Math.max(0, Math.min(100, Number(ch.progress_pct || 0)));
      const curDisp = metric === "home_spend_cap" ? money(ch.current_value) : String(Math.round(Number(ch.current_value || 0)));
      const tgtDisp = metric === "home_spend_cap" ? money(ch.target_value) : String(Math.round(Number(ch.target_value || 0)));
      const barCls = stMeta.bar || (metric === "home_spend_cap" && pct >= 85 ? "is-warn" : "");
      return `<div class="challenge-item">
        <div class="challenge-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0">
            <span class="challenge-title">${esc(ch.title || "Home Challenge")}</span>
            <span class="pill ${stMeta.pill}">${esc(stMeta.label)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:8px">
            <span class="challenge-metrics">${esc(curDisp)} / ${esc(tgtDisp)}</span>
            <button type="button" class="btn btn-ghost btn-sm" data-edit-challenge="${esc(ch.id)}" aria-label="Edit ${esc(ch.title || "challenge")}">${iconSvg("edit")}<span>Edit</span></button>
          </div>
        </div>
        <div class="challenge-bar">
          <div class="challenge-bar-fill ${barCls}" style="width:${pct.toFixed(1)}%"></div>
        </div>
        <div class="challenge-foot">
          <span>${esc(metricLabel)} · ${esc(ch.month || state.month)}</span>
          <span>+${Number(ch.reward_xp || 75)} XP each</span>
        </div>
      </div>`;
    })
    .join("");

  $$("[data-edit-challenge]", box).forEach((btn) => {
    btn.onclick = () => {
      const found = challenges.find((c) => String(c.id) === String(btn.dataset.editChallenge));
      if (found) openChallengeModal(found, btn);
    };
  });
}

function renderTrophyDrawer(data) {
  if (!data || !data.level) return;
  const lvl = data.level;
  const streaks = data.streaks || {};
  const badges = Array.isArray(data.badges) ? data.badges : [];
  const events = Array.isArray(data.recent_events) ? data.recent_events : [];
  const quests = Array.isArray(data.quests) ? data.quests : [];
  const prefs = data.preferences || { motion_mode: "full", sound_enabled: false };

  setRingOffset($("#trophy-ring"), lvl.progress_pct);
  const tLvl = $("#trophy-level-num");
  const tTitle = $("#trophy-level-title");
  const tXp = $("#trophy-xp-text");
  const tFill = $("#trophy-xp-fill");
  const tNext = $("#trophy-next-level");
  if (tLvl) tLvl.textContent = String(lvl.level || 1);
  if (tTitle) tTitle.textContent = String(lvl.title || "Ledger Rookie");
  if (tXp) {
    tXp.textContent = `${Number(lvl.total_xp || 0).toLocaleString("en-IN")} / ${Number(lvl.next_level_xp || 100).toLocaleString("en-IN")} XP`;
  }
  if (tFill) tFill.style.width = `${Math.max(0, Math.min(100, Number(lvl.progress_pct || 0)))}%`;
  if (tNext) {
    const rem = Math.max(0, Number(lvl.next_level_xp || 100) - Number(lvl.total_xp || 0));
    tNext.textContent = `${rem.toLocaleString("en-IN")} XP to Level ${Number(lvl.level || 1) + 1}`;
  }

  const streakGrid = $("#trophy-streaks-grid");
  if (streakGrid) {
    const cards = [
      { label: "Check-In Streak", val: `${Number(streaks.checkin || 0)}d`, sub: `Best ${Number(streaks.longest_checkin || 0)}d` },
      { label: "Review Zero Streak", val: `${Number(streaks.review_zero || 0)}d`, sub: "Consecutive zero days" },
      { label: "On-Time Bills", val: `${Number(streaks.ontime_bills || 0)}`, sub: `Best ${Number(streaks.longest_bills || 0)}` },
      { label: "Under-Budget Months", val: `${Number(streaks.under_budget || 0)}`, sub: `Best ${Number(streaks.longest_under_budget || 0)}` },
    ];
    streakGrid.innerHTML = cards
      .map(
        (c) => `<div class="trophy-streak-tile">
          <div class="trophy-streak-val">${esc(c.val)}</div>
          <div class="trophy-streak-label">${esc(c.label)}</div>
          <div class="muted" style="font-size:0.68rem;margin-top:2px">${esc(c.sub)}</div>
        </div>`
      )
      .join("");
  }

  const qBox = $("#trophy-quests-list");
  if (qBox) {
    qBox.innerHTML = quests.length
      ? quests.map(renderQuestRowHtml).join("")
      : `<div class="muted small">No active quests right now.</div>`;
    bindQuestRowClicks(qBox);
  }

  const unlockedCount = badges.filter((b) => b.unlocked).length;
  const bCount = $("#trophy-badge-count");
  if (bCount) bCount.textContent = `${unlockedCount} / ${badges.length || 14}`;
  const bGrid = $("#trophy-badge-grid");
  if (bGrid) {
    bGrid.innerHTML = badges
      .map((b) => {
        const unlocked = !!b.unlocked;
        const dateStr = unlocked && b.unlocked_at ? formatGamiEventTime(b.unlocked_at) : "";
        return `<div class="badge-tile ${unlocked ? "is-unlocked" : "is-locked"}">
          <div class="badge-medallion">${badgeSvg(b.key, unlocked)}</div>
          <div class="badge-meta">
            <div class="badge-name">${esc(b.title || b.key)}</div>
            <div class="badge-desc">${esc(b.description || "")}</div>
            ${dateStr ? `<div class="badge-date">Unlocked ${esc(dateStr)}</div>` : ""}
          </div>
        </div>`;
      })
      .join("");
  }

  const evList = $("#trophy-events-list");
  if (evList) {
    evList.innerHTML = events.length
      ? events
          .map(
            (ev) => `<div class="xp-feed-row">
              <div style="min-width:0">
                <div class="xp-feed-label">${esc(ev.label || ev.event_type || "XP Earned")}</div>
                <div class="xp-feed-time">${esc(formatGamiEventTime(ev.created_at))}</div>
              </div>
              <span class="xp-feed-delta">+${Number(ev.xp || 0)} XP</span>
            </div>`
          )
          .join("")
      : `<div class="muted small">Claim your Daily Pulse or pay a bill to earn XP.</div>`;
  }

  const motionMode = prefs.motion_mode === "reduced" ? "reduced" : "full";
  const soundOn = !!prefs.sound_enabled;
  const mFull = $("#pref-motion-full");
  const mRed = $("#pref-motion-reduced");
  const sOff = $("#pref-sound-off");
  const sOn = $("#pref-sound-on");
  if (mFull) mFull.classList.toggle("active", motionMode === "full");
  if (mRed) mRed.classList.toggle("active", motionMode === "reduced");
  if (sOff) sOff.classList.toggle("active", !soundOn);
  if (sOn) sOn.classList.toggle("active", soundOn);
}

function isTrophyDrawerOpen() {
  const drawer = $("#trophy-drawer");
  return !!(drawer && drawer.classList.contains("is-open"));
}

async function openTrophyDrawer(triggerEl = null) {
  const drawer = $("#trophy-drawer");
  const backdrop = $("#trophy-backdrop");
  if (!drawer || !backdrop) return;
  _trophyReturnFocusEl = triggerEl || document.activeElement || $("#btn-xp-pill");
  backdrop.classList.add("is-open");
  backdrop.setAttribute("aria-hidden", "false");
  drawer.classList.add("is-open");
  drawer.setAttribute("aria-hidden", "false");
  const pillBtn = $("#btn-xp-pill");
  if (pillBtn) pillBtn.setAttribute("aria-expanded", "true");
  if (state.gamification) {
    renderTrophyDrawer(state.gamification);
  }
  const closeBtn = $("#btn-close-trophies");
  if (closeBtn) closeBtn.focus();
  await loadGamification(state.month);
}

function closeTrophyDrawer() {
  const drawer = $("#trophy-drawer");
  const backdrop = $("#trophy-backdrop");
  if (!drawer || !backdrop || !drawer.classList.contains("is-open")) return;
  backdrop.classList.remove("is-open");
  backdrop.setAttribute("aria-hidden", "true");
  drawer.classList.remove("is-open");
  drawer.setAttribute("aria-hidden", "true");
  const pillBtn = $("#btn-xp-pill");
  if (pillBtn) pillBtn.setAttribute("aria-expanded", "false");
  const returnEl = _trophyReturnFocusEl;
  _trophyReturnFocusEl = null;
  if (returnEl && typeof returnEl.focus === "function") {
    try {
      returnEl.focus();
    } catch {}
  }
}

async function loadGamification(month = state.month) {
  if (!state.user) return null;
  const seq = ++_loadGamiSeq;
  try {
    const data = await api(`/api/gamification?month=${encodeURIComponent(month || state.month)}`);
    if (seq !== _loadGamiSeq) return data;
    state.gamification = data;
    applyMotionPreference(data.preferences?.motion_mode || "full");
    _syncTopbarXpFromState();
    renderPulseMomentum(data);
    renderHomeChallenges(data);
    if (isTrophyDrawerOpen()) renderTrophyDrawer(data);
    return data;
  } catch {
    return null;
  }
}

async function saveGamificationPreference(patch) {
  try {
    const res = await api("/api/gamification/preferences", {
      method: "POST",
      body: patch,
    });
    const prefs = res.preferences || patch;
    if (!state.gamification) state.gamification = { preferences: {} };
    state.gamification.preferences = { ...(state.gamification.preferences || {}), ...prefs };
    applyMotionPreference(state.gamification.preferences.motion_mode || "full");
    if (isTrophyDrawerOpen()) renderTrophyDrawer(state.gamification);
    if (prefs.sound_enabled) {
      const ctx = _getAudioContext();
      if (ctx && ctx.state === "suspended") ctx.resume().catch(() => {});
      playChime("xp");
    }
    triggerHaptic(8);
    toast(
      "motion_mode" in patch
        ? `Motion set to ${prefs.motion_mode === "reduced" ? "Reduced" : "Full"}`
        : `Celebration sounds ${prefs.sound_enabled ? "enabled" : "muted"}`
    );
  } catch (err) {
    toast(err.message);
  }
}

function openChallengeModal(ch = null, triggerEl = null) {
  const modal = $("#challenge-modal");
  const form = $("#challenge-form");
  const titleEl = $("#challenge-modal-title");
  const delBtn = $("#btn-delete-challenge");
  const errEl = $("#challenge-form-error");
  if (!modal || !form) return;
  _challengeReturnFocusEl = triggerEl || document.activeElement || $("#btn-add-challenge");
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  if (ch && ch.id) {
    titleEl.textContent = "Edit Shared Home Challenge";
    form.elements.id.value = String(ch.id);
    form.elements.month.value = String(ch.month || state.month);
    form.elements.title.value = String(ch.title || "");
    form.elements.metric.value = String(ch.metric || "home_spend_cap");
    form.elements.target_value.value = String(ch.target_value ?? "");
    if (delBtn) delBtn.classList.remove("hidden");
  } else {
    titleEl.textContent = "New Shared Home Challenge";
    form.reset();
    form.elements.id.value = "";
    form.elements.month.value = state.month;
    form.elements.metric.value = "home_spend_cap";
    if (delBtn) delBtn.classList.add("hidden");
  }
  modal.classList.remove("hidden");
  setTimeout(() => {
    try {
      form.elements.title.focus();
    } catch {}
  }, 40);
}

function closeChallengeModal() {
  const modal = $("#challenge-modal");
  if (!modal || modal.classList.contains("hidden")) return;
  modal.classList.add("hidden");
  const errEl = $("#challenge-form-error");
  if (errEl) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }
  const returnEl = _challengeReturnFocusEl;
  _challengeReturnFocusEl = null;
  if (returnEl && typeof returnEl.focus === "function") {
    try {
      returnEl.focus();
    } catch {}
  }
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
  applyMotionPreference(state.gamification?.preferences?.motion_mode || "full");
  _bindAudioUnlock();
  window.addEventListener(
    "resize",
    () => {
      if (_resizeRaf) cancelAnimationFrame(_resizeRaf);
      _resizeRaf = requestAnimationFrame(() => {
        _resizeRaf = 0;
        updateTabIndicator();
      });
    },
    { passive: true }
  );
  window.addEventListener(
    "scroll",
    () => {
      const tb = $(".topbar");
      if (tb) tb.classList.toggle("is-scrolled", window.scrollY > 4);
    },
    { passive: true }
  );
  updateMonthNav();
  wireEvents();
  initMagneticButtons();
  initScrollReveals();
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
    if (state.tab !== "overview") loadGamification(state.month);
    requestAnimationFrame(() => updateTabIndicator());
    refreshBillsBadge();
    return;
  }

  state.gamification = null;
  resetCounters();
  _bannerQueue.length = 0;
  clearTimeout(_bannerTimer);
  _bannerTimer = null;
  _bannerShowing = false;
  const popBanner = $("#badge-pop-banner");
  if (popBanner) popBanner.classList.add("hidden");
  closeTrophyDrawer();
  closeChallengeModal();
  applyMotionPreference("full");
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
  let activeBtn = null;
  $$(".tab-btn").forEach((b) => {
    const isAct = b.dataset.tab === tab;
    b.classList.toggle("active", isAct);
    if (isAct) activeBtn = b;
  });
  let activePanel = null;
  $$(".tab-panel").forEach((p) => {
    const isAct = p.id === `tab-${tab}`;
    p.classList.toggle("active", isAct);
    if (isAct) activePanel = p;
  });
  requestAnimationFrame(() => updateTabIndicator(activeBtn, { scrollIntoView: true }));
  try {
    if (tab === "overview") await renderOverview();
    if (tab === "insights") await renderInsights();
    if (tab === "transactions") await renderTransactions();
    if (tab === "map") await renderMap();
    if (tab === "splits") await renderSplits();
    if (tab === "stories") await renderStories();
    if (tab === "bills") await renderBills();
    if (tab === "accounts") await renderAccounts();
    if (tab === "settings") await renderSettings();
  } catch (err) {
    toast(err.message);
  } finally {
    initScrollReveals();
    initMagneticButtons();
    if (activePanel && tab !== "map") {
      requestAnimationFrame(() => updateTabIndicator(activeBtn));
    }
  }
}

function shortAmt(val) {
  const n = Number(val || 0);
  const abs = Math.abs(n);
  if (abs >= 1e7) return `${(n / 1e7).toFixed(1)}Cr`;
  if (abs >= 1e5) return `${(n / 1e5).toFixed(1)}L`;
  if (abs >= 1e3) return `${(n / 1e3).toFixed(0)}k`;
  return String(Math.round(n));
}

const CHART_PALETTE = ["#0E7C66", "#2563eb", "#d97706", "#dc2626", "#7c3aed", "#0891b2", "#db2777", "#65a30d"];

function buildPortfolioSummaryHtml(pf, trendSeries, depData = null) {
  const holdings = (pf?.holdings || []).slice();
  const deposits = (depData?.deposits || []).slice();
  const depTotal = Number(depData?.total_current || 0);
  const fdTotal = Number(depData?.fd_total_current || 0);
  const rdTotal = Number(depData?.rd_total_current || 0);
  const snapPts = (trendSeries || []).filter((s) => s.net_worth !== null && s.net_worth !== undefined);
  const latestSnap = snapPts.length ? snapPts[snapPts.length - 1] : null;
  const totalCurrent = Number(pf?.total_current || 0);
  const totalInvested = Number(pf?.total_invested || 0);
  const totalPnl = Number(pf?.total_pnl || 0);
  const totalPnlPct = Number(pf?.total_pnl_pct || 0);
  const hasPf = holdings.length > 0;
  const hasDep = deposits.length > 0;

  let nwVal = "—";
  let nwSub = "Add holdings, deposits, or snapshots";
  if (latestSnap || hasPf || hasDep) {
    const parts = [];
    let totalNw = 0;
    if (latestSnap) {
      totalNw += Number(latestSnap.net_worth);
      parts.push(`Cash ${shortAmt(latestSnap.net_worth)} (${esc(latestSnap.month)})`);
    }
    if (hasPf) {
      totalNw += totalCurrent;
      parts.push(`Portfolio ${shortAmt(totalCurrent)}`);
    }
    if (hasDep) {
      totalNw += depTotal;
      parts.push(`FD/RD ${shortAmt(depTotal)}`);
    }
    nwVal = money(totalNw);
    nwSub = parts.join(" + ");
  }

  const pnlCls = !hasPf ? "" : totalPnl >= 0 ? "pos" : "neg";
  const pnlSign = totalPnl >= 0 ? "+" : "−";
  const pnlText = hasPf ? `${pnlSign}${money(Math.abs(totalPnl))}` : "—";
  const pnlSub = hasPf ? `${totalPnlPct >= 0 ? "+" : ""}${totalPnlPct.toFixed(1)}% return overall` : "No cost basis loaded";

  const kpis = `<div class="pf-kpi-grid">
    <div class="pf-kpi primary">
      <div class="cf-label">Net Portfolio Size</div>
      <div class="pf-kpi-val">${hasPf ? money(totalCurrent) : "—"}</div>
      <div class="pf-kpi-sub">${hasPf ? `${holdings.length} active holding${holdings.length === 1 ? "" : "s"}${hasDep ? ` · +FD/RD ${shortAmt(depTotal)}` : ""}` : hasDep ? `FD/RD only: ${money(depTotal)}` : "No holdings imported yet"}</div>
    </div>
    <div class="pf-kpi">
      <div class="cf-label">Net Worth</div>
      <div class="pf-kpi-val">${nwVal}</div>
      <div class="pf-kpi-sub">${nwSub}</div>
    </div>
    <div class="pf-kpi">
      <div class="cf-label">Invested</div>
      <div class="pf-kpi-val">${hasPf ? money(totalInvested) : hasDep ? money(depData.total_invested || 0) : "—"}</div>
      <div class="pf-kpi-sub">${hasPf ? `Equity &amp; MF cost basis${hasDep ? ` (+${shortAmt(depData.total_invested || 0)} FD/RD)` : ""}` : hasDep ? `${deposits.length} deposit${deposits.length === 1 ? "" : "s"}` : "Import via Insights"}</div>
    </div>
    <div class="pf-kpi">
      <div class="cf-label">Unrealized P&amp;L</div>
      <div class="pf-kpi-val ${pnlCls}">${pnlText}</div>
      <div class="pf-kpi-sub">${pnlSub}</div>
    </div>
  </div>`;

  if (!hasPf && !hasDep) {
    return `${kpis}<div class="muted small center" style="padding:14px 8px;border:1px dashed var(--border);border-radius:10px">No portfolio holdings yet. Open <strong>Insights → Paste Portfolio</strong> (or click <strong>Details</strong>) to track your stocks, Mutual Funds &amp; FD/RD.</div>`;
  }

  // Exact allocation computed directly from holdings so mutual funds & crypto are tracked separately
  const buckets = [
    { key: "indstocks", label: "IN Stocks", color: "#0E7C66", val: 0 },
    { key: "indmoney_us", label: "US Stocks", color: "#2563eb", val: 0 },
    { key: "mutual_funds", label: "Mutual Funds", color: "#d97706", val: 0 },
    { key: "crypto", label: "Crypto", color: "#7c3aed", val: 0 },
    { key: "fd", label: "FD", color: "#0891b2", val: fdTotal },
    { key: "rd", label: "RD", color: "#0ea5e9", val: rdTotal },
    { key: "other", label: "Other", color: "#64748b", val: 0 },
  ];
  const bucketMap = Object.fromEntries(buckets.map((b) => [b.key, b]));
  let upCount = 0;
  let downCount = 0;
  let flatCount = 0;
  for (const h of holdings) {
    const val = Number(h.current_value_base ?? h.current_value ?? 0);
    const b = bucketMap[h.source] || bucketMap.other;
    b.val += Math.max(0, val);
    const pct = Number(h.pnl_pct || 0);
    if (pct > 0.05) upCount++;
    else if (pct < -0.05) downCount++;
    else flatCount++;
  }
  const allocSum = Math.max(1, buckets.reduce((s, b) => s + b.val, 0));
  const activeBuckets = buckets.filter((b) => b.val > 0);
  const allocBar = activeBuckets
    .map((b) => {
      const pct = (b.val / allocSum) * 100;
      return `<div style="width:${pct.toFixed(2)}%;background:${b.color}" title="${esc(b.label)}: ${esc(money(b.val))} (${pct.toFixed(1)}%)"></div>`;
    })
    .join("");
  const allocLegend = activeBuckets
    .map((b) => {
      const pct = ((b.val / allocSum) * 100).toFixed(0);
      return `<span><i class="chart-legend-dot" style="background:${b.color}"></i>${esc(b.label)} <strong>${money(b.val)}</strong> (${pct}%)</span>`;
    })
    .join("");

  if (!hasPf) {
    return `${kpis}
      <div>
        <div class="pf-alloc-bar">${allocBar}</div>
        <div class="pf-alloc-legend">${allocLegend}</div>
      </div>`;
  }

  const tagMap = { indstocks: "IN", indmoney_us: "US", mutual_funds: "MF", crypto: "CRYPTO" };
  holdings.sort((a, b) => Number(b.current_value_base ?? b.current_value ?? 0) - Number(a.current_value_base ?? a.current_value ?? 0));
  const shown = holdings.slice(0, 12);
  const extra = holdings.length - shown.length;
  const tickers = shown
    .map((h) => {
      const pct = Number(h.pnl_pct || 0);
      const cls = pct > 0.05 ? "up" : pct < -0.05 ? "down" : "flat";
      const val = Number(h.current_value_base ?? h.current_value ?? 0);
      const src = tagMap[h.source] || "Mix";
      const sym = String(h.symbol || "").slice(0, 12);
      const sign = pct > 0 ? "+" : "";
      const tip = `${h.name || h.symbol} (${src}) · ${money(val)} · P&L ${sign}${pct.toFixed(2)}%`;
      return `<span class="pf-ticker ${cls}" title="${esc(tip)}"><span class="pf-ticker-sym">${esc(sym)}</span><span>${sign}${pct.toFixed(1)}%</span></span>`;
    })
    .join("");
  const extraChip = extra > 0 ? `<span class="pf-ticker flat">+${extra} more</span>` : "";
  const healthCounts = [
    upCount ? `${upCount} up` : "",
    downCount ? `${downCount} down` : "",
    flatCount ? `${flatCount} flat` : "",
  ].filter(Boolean).join(" · ");

  return `${kpis}
    <div>
      <div class="pf-alloc-bar">${allocBar}</div>
      <div class="pf-alloc-legend">${allocLegend}</div>
    </div>
    <div>
      <div class="pf-ticker-head">
        <span>Portfolio Health Ticker</span>
        <span>${esc(healthCounts)}</span>
      </div>
      <div class="pf-ticker-strip">${tickers}${extraChip}</div>
    </div>`;
}

function niceAxisMax(rawMax) {
  if (!Number.isFinite(rawMax) || rawMax <= 0) return 300;
  const roughStep = rawMax / 3;
  const mag = Math.pow(10, Math.floor(Math.log10(roughStep)));
  const norm = roughStep / mag;
  let step;
  if (norm <= 1) step = 1;
  else if (norm <= 2) step = 2;
  else if (norm <= 2.5) step = 2.5;
  else if (norm <= 5) step = 5;
  else step = 10;
  return step * mag * 3;
}

function buildTrendBarSvg(series, startMonth) {
  if (!series || !series.length) {
    return `<p class="muted small center">Trend reports start from <strong>${esc(startMonth || "2027-01")}</strong> (December 2026 data is incomplete, still accessible in Transactions &amp; Overview).</p>`;
  }
  const monthNames = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const fmtMonth = (ym) => {
    const [yr, mo] = String(ym || "").split("-");
    const name = monthNames[Number(mo) - 1] || mo || ym;
    if (series.length <= 3 && yr) return `${name} '${yr.slice(-2)}`;
    if (series.length <= 6) return name;
    return name.slice(0, 1) + (mo === "01" && yr ? `'${yr.slice(-2)}` : "");
  };

  const W = 480, H = 220, padL = 46, padR = 14, padT = 20, padB = 28;
  const chartW = W - padL - padR, chartH = H - padT - padB;
  const rawMax = Math.max(0, ...series.flatMap((s) => [Number(s.income || 0), Number(s.net_spend || 0), Number(s.investments || 0)]));
  const maxV = niceAxisMax(rawMax);
  const groupW = chartW / series.length;
  const barGap = series.length <= 6 ? 6 : 2;
  const groupPad = series.length === 1 ? 180 : series.length <= 3 ? 64 : series.length <= 6 ? 22 : 6;
  const barW = Math.min(34, Math.max(6, (groupW - groupPad - barGap * 2) / 3));
  const y = (v) => padT + chartH - (Math.max(0, Number(v || 0)) / maxV) * chartH;

  let grid = "";
  for (let i = 0; i <= 3; i++) {
    const val = (maxV * i) / 3;
    const gy = y(val);
    const dash = i === 0 ? "" : ` stroke-dasharray="3,3"`;
    grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)"${dash} stroke-width="1"/>`;
    grid += `<text x="${padL - 7}" y="${(gy + 3.5).toFixed(1)}" text-anchor="end" font-size="10.5" fill="var(--muted)">${esc(i === 0 ? "0" : shortAmt(val))}</text>`;
  }

  let bars = "";
  const showVals = series.length <= 3;
  series.forEach((s, idx) => {
    const clusterW = barW * 3 + barGap * 2;
    const gx = padL + idx * groupW + (groupW - clusterW) / 2;
    const items = [
      { v: Number(s.income || 0), c: "#0E7C66", name: "Income" },
      { v: Number(s.net_spend || 0), c: "#dc2626", name: "Net Spend" },
      { v: Number(s.investments || 0), c: "#2563eb", name: "Invest" },
    ];
    items.forEach((it, bi) => {
      const bx = gx + bi * (barW + barGap);
      if (it.v > 0) {
        const h = Math.max(2, (it.v / maxV) * chartH);
        const by = padT + chartH - h;
        bars += `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="3" fill="${it.c}"><title>${esc(s.month)} ${it.name}: ${esc(money(it.v))}</title></rect>`;
        if (showVals) {
          bars += `<text x="${(bx + barW / 2).toFixed(1)}" y="${(by - 5).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="600" fill="var(--text)">${esc(shortAmt(it.v))}</text>`;
        }
      }
    });
    bars += `<text x="${(padL + idx * groupW + groupW / 2).toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="11" fill="var(--muted)">${esc(fmtMonth(s.month))}</text>`;
  });

  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Monthly Income, Net Spend, and Investments">${grid}${bars}</svg>
    <div class="chart-legend">
      <span><i class="chart-legend-dot" style="background:#0E7C66"></i>Income</span>
      <span><i class="chart-legend-dot" style="background:#dc2626"></i>Net Spend</span>
      <span><i class="chart-legend-dot" style="background:#2563eb"></i>Investments</span>
    </div>`;
}

function buildDonutSvg(cats) {
  if (!cats || !cats.length) return "";
  const total = cats.reduce((s, c) => s + Number(c.amount || 0), 0);
  if (total <= 0) return "";
  const top = cats.slice(0, 6);
  const rest = cats.slice(6).reduce((s, c) => s + Number(c.amount || 0), 0);
  const slices = rest > 0 ? [...top, { category: "Other", amount: rest }] : top;
  const cx = 76, cy = 76, r = 50, circ = 2 * Math.PI * r;
  let offset = 0;
  const segs = slices
    .map((sl, idx) => {
      const frac = Number(sl.amount || 0) / total;
      const len = frac * circ;
      const color = CHART_PALETTE[idx % CHART_PALETTE.length];
      const svg = `<circle class="donut-arc" cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="22" stroke-dasharray="${len.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" data-final-offset="${(-offset).toFixed(2)}" data-circ="${circ.toFixed(2)}" transform="rotate(-90 ${cx} ${cy})"><title>${esc(sl.category)}: ${esc(money(sl.amount))} (${(frac * 100).toFixed(1)}%)</title></circle>`;
      offset += len;
      return svg;
    })
    .join("");
  const legend = slices
    .map((sl, idx) => {
      const pct = ((Number(sl.amount || 0) / total) * 100).toFixed(0);
      const color = CHART_PALETTE[idx % CHART_PALETTE.length];
      return `<div class="donut-legend-row">
        <span class="donut-legend-name"><i class="chart-legend-dot" style="background:${color}"></i>${esc(sl.category)}</span>
        <span class="donut-legend-val"><strong>${money(sl.amount)}</strong> <span class="muted">${pct}%</span></span>
      </div>`;
    })
    .join("");
  return `<svg width="152" height="152" viewBox="0 0 152 152" role="img" aria-label="Home spending by category pie chart">
      ${segs}
      <text x="${cx}" y="${cy - 4}" text-anchor="middle" font-size="10" fill="var(--muted)">Total</text>
      <text x="${cx}" y="${cy + 12}" text-anchor="middle" font-size="13" font-weight="700" fill="var(--text)">${esc(shortAmt(total))}</text>
    </svg>
    <div class="donut-legend">${legend}</div>`;
}

function buildNetWorthLineSvg(series) {
  const pts = (series || []).filter((s) => s.net_worth !== null && s.net_worth !== undefined);
  if (!pts.length) {
    return `<p class="muted small center" style="padding:20px 0">Add account balances or a manual snapshot to start your net worth chart.</p>`;
  }
  const W = 520, H = 190, padL = 48, padR = 14, padT = 16, padB = 28;
  const chartW = W - padL - padR, chartH = H - padT - padB;
  const vals = pts.map((p) => Number(p.net_worth));
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = Math.max(1, maxV - minV);
  const x = (i) => (pts.length === 1 ? padL + chartW / 2 : padL + (i / (pts.length - 1)) * chartW);
  const y = (v) => padT + chartH - ((Number(v) - minV) / span) * chartH;
  const linePts = pts.map((p, i) => `${x(i).toFixed(1)},${y(p.net_worth).toFixed(1)}`).join(" ");
  const areaPts = `${x(0).toFixed(1)},${padT + chartH} ${linePts} ${x(pts.length - 1).toFixed(1)},${padT + chartH}`;
  const dots = pts
    .map((p, i) => `<circle cx="${x(i).toFixed(1)}" cy="${y(p.net_worth).toFixed(1)}" r="4" fill="#0E7C66"><title>${esc(p.month)}: ${esc(money(p.net_worth))}</title></circle><text x="${x(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="9.5" fill="var(--muted)">${esc(String(p.month).slice(2))}</text>`)
    .join("");
  const last = pts[pts.length - 1];
  return `<div class="muted small" style="margin-bottom:4px">Latest (${esc(last.month)}): <strong>${money(last.net_worth)}</strong></div>
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Net worth history">
      <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="var(--border)" stroke-dasharray="3,3"/>
      <line x1="${padL}" y1="${padT + chartH}" x2="${W - padR}" y2="${padT + chartH}" stroke="var(--border)"/>
      <text x="${padL - 6}" y="${padT + 4}" text-anchor="end" font-size="9" fill="var(--muted)">${esc(shortAmt(maxV))}</text>
      <text x="${padL - 6}" y="${padT + chartH + 3}" text-anchor="end" font-size="9" fill="var(--muted)">${esc(shortAmt(minV))}</text>
      <polygon points="${areaPts}" fill="#0E7C66" fill-opacity="0.14"/>
      <polyline points="${linePts}" fill="none" stroke="#0E7C66" stroke-width="2.5" stroke-linejoin="round"/>
      ${dots}
    </svg>`;
}

const DEFAULT_BUDGET_CATEGORIES = [
  "Groceries",
  "Dining",
  "Utilities",
  "Transport",
  "Shopping",
  "Healthcare",
  "Rent & Home",
  "Subscriptions",
  "General",
];

function getBudgetCategoryOptions(extraCategories = []) {
  const seen = new Map();
  const add = (raw) => {
    const c = String(raw || "").trim();
    if (!c) return;
    const key = c.toLowerCase();
    if (!seen.has(key)) seen.set(key, c);
  };
  DEFAULT_BUDGET_CATEGORIES.forEach(add);
  (state.budgetCategories || []).forEach(add);
  (Array.isArray(extraCategories) ? extraCategories : [extraCategories]).forEach(add);
  return Array.from(seen.values()).sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
}

function formatBudgetAutoName(cats) {
  if (!cats.length) return "";
  if (cats.length === 1) return cats[0];
  const joined = cats.join(" + ");
  if (joined.length <= 60) return joined;
  const prefix = cats.slice(0, 2).join(" + ");
  return `${prefix} +${cats.length - 2}`;
}

function openBudgetModal(existing = null) {
  const existingCats = existing
    ? (Array.isArray(existing.categories) && existing.categories.length
        ? existing.categories
        : [existing.category])
        .map((c) => String(c || "").trim())
        .filter(Boolean)
    : [];
  const options = getBudgetCategoryOptions(existingCats);
  const selectedKeys = new Map();
  existingCats.forEach((c) => {
    const match = options.find((o) => o.toLowerCase() === c.toLowerCase()) || c;
    selectedKeys.set(match.toLowerCase(), match);
  });
  const isCustomLabel =
    existing &&
    existing.category &&
    existing.category.toLowerCase() !== formatBudgetAutoName(existingCats).toLowerCase() &&
    !(existingCats.length === 1 && existing.category.toLowerCase() === existingCats[0].toLowerCase());

  openModal(
    existing ? `Edit Budget: ${existing.category}` : "Set Monthly Budget",
    `<form id="budget-form" class="form-stack">
       <div class="grid-2">
         <label>Scope
           <select name="scope">
             <option value="home" ${(existing?.scope || "home") === "home" ? "selected" : ""}>Home / Shared</option>
             <option value="personal" ${existing?.scope === "personal" ? "selected" : ""}>My Personal</option>
           </select>
         </label>
         <label>Monthly Limit (${esc(state.currency)})
           <input name="monthly_limit" type="number" step="1" min="1" required value="${esc(existing?.monthly_limit || "")}" placeholder="10000" />
         </label>
       </div>
       <div>
         <div class="small" style="font-weight:600;margin-bottom:4px">
           Categories <span class="muted" style="font-weight:400">(select one or more)</span>
           <span id="budget-cat-count" class="muted" style="margin-left:6px"></span>
         </div>
         <div id="budget-cat-picker" class="budget-cat-picker"></div>
         <div class="budget-custom-row" style="margin-top:6px">
           <input id="budget-custom-category-input" type="text" maxlength="40" placeholder="Add custom category (e.g. Pets)" />
           <button type="button" id="budget-add-custom-cat" class="btn btn-ghost btn-sm">+ Add</button>
         </div>
       </div>
       <label id="budget-name-wrap" class="${selectedKeys.size > 1 || isCustomLabel ? "" : "hidden"}">Budget Name <span class="muted small">(optional)</span>
         <input name="budget_name" id="budget-name-input" maxlength="60" value="${esc(isCustomLabel ? existing.category : "")}" placeholder="${esc(formatBudgetAutoName(Array.from(selectedKeys.values())))}" />
       </label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Save Budget</button>
       </div>
     </form>`
  );

  const picker = $("#budget-cat-picker");
  const countEl = $("#budget-cat-count");
  const nameWrap = $("#budget-name-wrap");
  const nameInput = $("#budget-name-input");
  const customInput = $("#budget-custom-category-input");
  const addCustomBtn = $("#budget-add-custom-cat");

  const renderChips = () => {
    picker.innerHTML = options
      .map((c) => {
        const active = selectedKeys.has(c.toLowerCase());
        return `<button type="button" class="tag-chip budget-cat-chip ${active ? "active" : ""}" aria-pressed="${active ? "true" : "false"}" data-budget-cat="${esc(c)}">${active ? "✓ " : ""}${esc(c)}</button>`;
      })
      .join("");
    $$("[data-budget-cat]", picker).forEach((btn) => {
      btn.onclick = () => {
        const cat = btn.dataset.budgetCat;
        const key = cat.toLowerCase();
        if (selectedKeys.has(key)) selectedKeys.delete(key);
        else selectedKeys.set(key, cat);
        renderChips();
      };
    });
    const selList = Array.from(selectedKeys.values());
    countEl.textContent = selList.length ? `${selList.length} selected` : "none selected";
    const showName = selList.length > 1 || Boolean(nameInput.value.trim());
    nameWrap.classList.toggle("hidden", !showName);
    nameInput.placeholder = formatBudgetAutoName(selList) || "e.g. Food & Dining";
  };

  const addCustomCategory = () => {
    const val = String(customInput.value || "").trim().slice(0, 40);
    if (!val) return;
    const key = val.toLowerCase();
    let canonical = options.find((o) => o.toLowerCase() === key);
    if (!canonical) {
      canonical = val;
      options.push(canonical);
      options.sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
    }
    selectedKeys.set(key, canonical);
    customInput.value = "";
    renderChips();
  };
  addCustomBtn.onclick = addCustomCategory;
  customInput.onkeydown = (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      addCustomCategory();
    }
  };
  renderChips();

  $("#budget-form").onsubmit = async (e) => {
    e.preventDefault();
    if (customInput.value.trim()) addCustomCategory();
    const categories = Array.from(selectedKeys.values());
    if (!categories.length) {
      toast("Select at least one category");
      return;
    }
    const fd = new FormData(e.target);
    const customLabel = String(fd.get("budget_name") || "").trim();
    const payload = {
      scope: fd.get("scope"),
      categories,
      category: customLabel || formatBudgetAutoName(categories),
      monthly_limit: Number(fd.get("monthly_limit")),
    };
    if (existing?.id) payload.id = existing.id;
    try {
      await api("/api/budgets", { method: "POST", body: payload });
      closeModal();
      toast(existing ? "Budget updated" : "Budget saved");
      await renderOverview();
    } catch (err) {
      toast(err.message);
    }
  };
}

function openMerchantRuleModal(existing = null) {
  openModal(
    "Add Merchant Auto-Rule",
    `<form id="mrule-form" class="form-stack">
       <label>Merchant Substring <input name="pattern" required placeholder="e.g. Blinkit" value="${esc(existing?.pattern || "")}" /></label>
       <div class="grid-2">
         <label>Category <input name="category" placeholder="Groceries" value="${esc(existing?.category || "")}" /></label>
         <label>Type (optional)
           <select name="category_type">
             <option value="">Keep current</option>
             ${Object.entries(TXN_TYPE_DEFAULTS).map(([k, v]) => `<option value="${k}">${esc(v.label)}</option>`).join("")}
           </select>
         </label>
       </div>
       <label>Home / Personal
         <select name="is_shared">
           <option value="">Keep current</option>
           <option value="1">Mark as Home (Shared)</option>
           <option value="0">Keep Private</option>
         </select>
       </label>
       <label style="flex-direction:row;align-items:center;gap:8px">
         <input name="apply_existing" type="checkbox" checked style="width:auto" /> Apply retroactively to existing matching transactions
       </label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Save Rule</button>
       </div>
     </form>`
  );
  $("#mrule-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const sh = fd.get("is_shared");
    try {
      const res = await api("/api/merchant-rules", {
        method: "POST",
        body: {
          pattern: fd.get("pattern"),
          category: fd.get("category"),
          category_type: fd.get("category_type"),
          is_shared: sh === "" ? null : sh === "1",
          apply_existing: fd.get("apply_existing") === "on",
        },
      });
      closeModal();
      toast(`Rule saved${res.rule?.applied_count ? ` · updated ${res.rule.applied_count} txn(s)` : ""}`);
      await renderInsights();
    } catch (err) {
      toast(err.message);
    }
  };
}

function openSnapshotModal() {
  const opts = state.accounts.map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("");
  openModal(
    `Save Balance Snapshot (${state.month})`,
    `<form id="snap-form" class="form-stack">
       <label>Account <select name="account_id" required>${opts}</select></label>
       <div class="grid-2">
         <label>Month <input name="month" value="${esc(state.month)}" pattern="\\d{4}-\\d{2}" required /></label>
         <label>Balance <input name="balance" type="number" step="0.01" required /></label>
       </div>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Save Snapshot</button>
       </div>
     </form>`
  );
  $("#snap-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await api("/api/account-snapshots", {
        method: "POST",
        body: {
          account_id: Number(fd.get("account_id")),
          month: String(fd.get("month") || state.month).trim(),
          balance: Number(fd.get("balance")),
        },
      });
      closeModal();
      toast("Balance snapshot saved");
      handleGamificationDelta(res.gamification, $("#btn-open-snapshot"));
      await renderInsights();
      loadGamification(state.month);
    } catch (err) {
      toast(err.message);
    }
  };
}

function openIndmoneySyncModal() {
  openModal(
    "Refresh INDmoney Portfolio",
    `<p class="muted small">Paste your daily access token from <code>indstocks.com/app/api-trading/access-tokens</code>. It is used <strong>once in memory</strong> to pull holdings &amp; live quotes, then discarded immediately — never stored in the DB or logs.</p>
     <form id="indmoney-sync-form" class="form-stack">
       <label>Access Token <input name="access_token" type="password" required autocomplete="off" placeholder="Paste token here..." /></label>
       <div style="display:flex;gap:14px;flex-wrap:wrap">
         <label style="flex-direction:row;align-items:center;gap:6px"><input name="include_in" type="checkbox" checked style="width:auto" /> Indian Stocks (INDstocks)</label>
         <label style="flex-direction:row;align-items:center;gap:6px"><input name="include_us" type="checkbox" checked style="width:auto" /> US / Global Stocks</label>
       </div>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Sync Now</button>
       </div>
     </form>`
  );
  const form = $("#indmoney-sync-form");
  form.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const btn = form.querySelector('button[type="submit"]');
    btn.disabled = true;
    btn.textContent = "Syncing...";
    try {
      const res = await api("/api/indmoney/sync", {
        method: "POST",
        body: {
          access_token: String(fd.get("access_token") || "").trim(),
          include_in: fd.get("include_in") === "on",
          include_us: fd.get("include_us") === "on",
        },
      });
      closeModal();
      const parts = [];
      if (res.in_result?.enabled) parts.push(res.in_result.ok ? `IN: ${res.in_result.count}` : `IN err: ${res.in_result.error}`);
      if (res.us_result?.enabled) parts.push(res.us_result.ok ? `US: ${res.us_result.count}` : `US err: ${res.us_result.error}`);
      toast(`Synced (${parts.join(" · ")})`);
      await loadCoreData();
      await renderInsights();
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
      btn.textContent = "Sync Now";
    }
  };
}

function openMfPasteModal() {
  openModal(
    "Paste Portfolio Text (LLM Extract)",
    `<p class="muted small">Copy &amp; paste your screen or summary from INDmoney or your crypto app (Mutual Funds, Indian Stocks, US Stocks, or Crypto). Your local LLM extracts current value, invested amount, and holdings — updating your Net Worth chart automatically. <em>Buy price is optional (only needed for P&amp;L).</em></p>
     <form id="mf-paste-form" class="form-stack">
       <label>Market / Portfolio
         <select name="source">
           <option value="mutual_funds">Mutual Funds (INR)</option>
           <option value="indstocks">Indian Stocks (INR)</option>
           <option value="indmoney_us">US / Global Stocks (USD)</option>
           <option value="crypto">Crypto (INR / BTC, ETH, SOL...)</option>
         </select>
       </label>
       <label>Portfolio Text <textarea name="text" rows="8" required placeholder="e.g.&#10;Total Invested: ₹4,20,000&#10;Current Value: ₹5,15,300&#10;Parag Parikh Flexi Cap: Invested 2,00,000, Current 2,55,000..."></textarea></label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Extract &amp; Save</button>
       </div>
     </form>`
  );
  const form = $("#mf-paste-form");
  form.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const btn = form.querySelector('button[type="submit"]');
    btn.disabled = true;
    btn.textContent = "Extracting...";
    try {
      const res = await api("/api/indmoney/import-text", {
        method: "POST",
        body: {
          source: String(fd.get("source") || "mutual_funds"),
          text: String(fd.get("text") || ""),
        },
      });
      closeModal();
      const lbl = res.source === "indstocks" ? "IN" : res.source === "indmoney_us" ? "US" : res.source === "crypto" ? "Crypto" : "MF";
      toast(`Saved ${res.count} ${lbl} row(s) · Current ${money(res.total_current, res.currency)}`);
      await loadCoreData();
      await renderInsights();
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
      btn.textContent = "Extract & Save";
    }
  };
}

function openDepositModal(defaultType = "fd", existing = null) {
  const curType = existing?.deposit_type || defaultType;
  const todayIso = new Date().toISOString().slice(0, 10);
  const nextYr = new Date();
  nextYr.setFullYear(nextYr.getFullYear() + 1);
  const nextYrIso = nextYr.toISOString().slice(0, 10);
  const compOpts = [
    ["quarterly", "Quarterly (standard)"],
    ["monthly", "Monthly"],
    ["half_yearly", "Half-yearly"],
    ["yearly", "Yearly"],
    ["simple", "Simple interest"],
  ];
  openModal(
    existing ? `Edit ${curType.toUpperCase()}: ${existing.bank_name}` : `Add ${curType === "rd" ? "Recurring Deposit (RD)" : "Fixed Deposit (FD)"}`,
    `<form id="deposit-form" class="form-stack">
       <div class="grid-2">
         <label>Type
           <select name="deposit_type" id="dep-type-select">
             <option value="fd" ${curType === "fd" ? "selected" : ""}>Fixed Deposit (FD)</option>
             <option value="rd" ${curType === "rd" ? "selected" : ""}>Recurring Deposit (RD)</option>
           </select>
         </label>
         <label>Bank / Institution <input name="bank_name" required placeholder="HDFC Bank" value="${esc(existing?.bank_name || "")}" /></label>
       </div>
       <div class="grid-2">
         <label>Label / Ref (optional) <input name="label" placeholder="Emergency FD ••1234" value="${esc(existing?.label || "")}" /></label>
         <label>Currency <input name="currency" maxlength="6" value="${esc(existing?.currency || state.currency || "INR")}" /></label>
       </div>
       <div class="grid-3">
         <label><span id="dep-principal-label">${curType === "rd" ? "Monthly Installment" : "Principal Amount"}</span>
           <input name="principal" type="number" step="0.01" min="1" required value="${esc(existing?.principal || "")}" placeholder="${curType === "rd" ? "5000" : "100000"}" />
         </label>
         <label>Interest Rate (% p.a.)
           <input name="interest_rate" type="number" step="0.01" min="0" max="50" required value="${esc(existing?.interest_rate ?? "")}" placeholder="7.25" />
         </label>
         <label>Compounding
           <select name="compounding">
             ${compOpts.map(([k, v]) => `<option value="${k}" ${(existing?.compounding || "quarterly") === k ? "selected" : ""}>${esc(v)}</option>`).join("")}
           </select>
         </label>
       </div>
       <div class="grid-2">
         <label>Start Date <input name="start_date" type="date" required value="${esc(existing?.start_date || todayIso)}" /></label>
         <label>Maturity Date <input name="maturity_date" type="date" required value="${esc(existing?.maturity_date || nextYrIso)}" /></label>
       </div>
       <label>Notes (optional) <input name="notes" placeholder="Tax-saver 5Y, nominee, etc." value="${esc(existing?.notes || "")}" /></label>
       <label style="flex-direction:row;align-items:center;gap:8px">
         <input name="auto_renew" type="checkbox" ${existing?.auto_renew ? "checked" : ""} style="width:auto" /> Auto-renew on maturity
       </label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">${existing ? "Save Changes" : "Add Deposit"}</button>
       </div>
     </form>`
  );
  const typeSel = $("#dep-type-select");
  if (typeSel) {
    typeSel.onchange = () => {
      const lbl = $("#dep-principal-label");
      if (lbl) lbl.textContent = typeSel.value === "rd" ? "Monthly Installment" : "Principal Amount";
    };
  }
  $("#deposit-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const payload = {
      deposit_type: fd.get("deposit_type"),
      bank_name: String(fd.get("bank_name") || "").trim(),
      label: String(fd.get("label") || "").trim(),
      principal: Number(fd.get("principal")),
      interest_rate: Number(fd.get("interest_rate")),
      compounding: fd.get("compounding"),
      start_date: fd.get("start_date"),
      maturity_date: fd.get("maturity_date"),
      currency: String(fd.get("currency") || state.currency || "INR").trim().toUpperCase(),
      auto_renew: fd.get("auto_renew") === "on",
      notes: String(fd.get("notes") || "").trim(),
    };
    try {
      if (existing) {
        await api(`/api/deposits/${existing.id}`, { method: "PUT", body: payload });
        toast("Deposit updated");
      } else {
        await api("/api/deposits", { method: "POST", body: payload });
        toast(`${payload.deposit_type.toUpperCase()} added`);
      }
      closeModal();
      await renderInsights();
    } catch (err) {
      toast(err.message);
    }
  };
}

function renderDepositsBox(depRes) {
  const box = $("#deposits-box");
  if (!box) return;
  const items = depRes?.deposits || [];
  if (!items.length) {
    box.innerHTML = `<p class="muted small" style="margin:0">No Fixed or Recurring Deposits saved yet. Click <strong>+ Add FD</strong> or <strong>+ Add RD</strong> to track bank deposits, accrued interest, and maturity dates.</p>`;
    return;
  }
  const compLabel = {
    monthly: "monthly",
    quarterly: "quarterly",
    half_yearly: "half-yearly",
    yearly: "yearly",
    simple: "simple",
  };
  const rows = items
    .map((d) => {
      const isRd = d.deposit_type === "rd";
      const cur = d.currency || state.currency || "INR";
      const typePill = isRd ? `<span class="pill pill-inv">RD</span>` : `<span class="pill pill-tag">FD</span>`;
      const statusPill =
        d.status === "matured"
          ? `<span class="pill pill-warn">Matured</span>`
          : d.status === "upcoming"
          ? `<span class="pill pill-private">Upcoming</span>`
          : "";
      const dueTxt =
        d.status === "matured"
          ? `Matured ${esc(d.maturity_date)}`
          : d.days_to_maturity === 0
          ? "Matures today"
          : `${d.days_to_maturity}d left`;
      const subBits = [
        d.label ? esc(d.label) : "",
        isRd ? `${money(d.principal, cur)}/mo (${d.installments_paid}/${d.installments_total})` : "",
        d.auto_renew ? "Auto-renew" : "",
      ].filter(Boolean).join(" · ");
      return `<tr>
        <td>
          <strong>${esc(d.bank_name)}</strong> ${typePill} ${statusPill}
          ${subBits ? `<div class="muted small">${subBits}</div>` : ""}
        </td>
        <td class="num">${Number(d.interest_rate).toFixed(2)}%<div class="muted small">${esc(compLabel[d.compounding] || d.compounding)}</div></td>
        <td>
          <div class="small">${esc(d.start_date)} → <strong>${esc(d.maturity_date)}</strong></div>
          <div class="dep-prog-bar"><div class="dep-prog-fill ${d.status === "matured" ? "matured" : ""}" style="width:${Math.min(100, Math.max(0, Number(d.progress_pct || 0)))}%"></div></div>
          <div class="muted small">${dueTxt} (${d.progress_pct}%)</div>
        </td>
        <td class="num">${money(d.invested_amount, cur)}</td>
        <td class="num"><strong>${money(d.current_value, cur)}</strong><div class="small credit">+${money(d.accrued_interest, cur)}</div></td>
        <td class="num">${money(d.maturity_value, cur)}<div class="muted small">+${money(d.expected_interest, cur)} total</div></td>
        <td class="num" style="white-space:nowrap">
          <button type="button" class="btn btn-ghost btn-sm" data-edit-dep="${d.id}">Edit</button>
          <button type="button" class="btn btn-danger btn-sm" data-del-dep="${d.id}">Del</button>
        </td>
      </tr>`;
    })
    .join("");
  box.innerHTML = `
    <div class="cashflow-grid" style="margin-bottom:10px">
      <div class="cf-item"><div class="cf-label">Deposited So Far</div><div class="cf-val">${money(depRes.total_invested)}</div></div>
      <div class="cf-item"><div class="cf-label">Current Value</div><div class="cf-val">${money(depRes.total_current)}</div></div>
      <div class="cf-item"><div class="cf-label">Accrued Interest</div><div class="cf-val pos">+${money(Math.max(0, Number(depRes.total_accrued_interest || 0)))}</div></div>
      <div class="cf-item"><div class="cf-label">At Maturity</div><div class="cf-val">${money(depRes.total_maturity_value)}</div></div>
    </div>
    <div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>Bank / Deposit</th><th class="num">Rate</th><th>Tenure</th><th class="num">Deposited</th><th class="num">Current</th><th class="num">Maturity</th><th class="num">Actions</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  const byId = Object.fromEntries(items.map((d) => [String(d.id), d]));
  $$("[data-edit-dep]", box).forEach((btn) => {
    btn.onclick = () => {
      const d = byId[btn.dataset.editDep];
      if (d) openDepositModal(d.deposit_type, d);
    };
  });
  $$("[data-del-dep]", box).forEach((btn) => {
    btn.onclick = async () => {
      if (!confirm("Delete this deposit?")) return;
      await api(`/api/deposits/${btn.dataset.delDep}`, { method: "DELETE" });
      toast("Deposit deleted");
      await renderInsights();
    };
  });
}

function openEditHoldingModal(h) {
  const curSrc = h.source || "indstocks";
  const cur = h.currency || (curSrc === "indmoney_us" ? "USD" : "INR");
  openModal(
    `Edit Holding: ${h.symbol}`,
    `<form id="edit-holding-form" class="form-stack">
       <div class="grid-2">
         <label>Asset Type
           <select name="source">
             <option value="indstocks" ${curSrc === "indstocks" ? "selected" : ""}>Indian Stock (IN)</option>
             <option value="indmoney_us" ${curSrc === "indmoney_us" ? "selected" : ""}>US / Global Stock (US)</option>
             <option value="mutual_funds" ${curSrc === "mutual_funds" ? "selected" : ""}>Mutual Fund (MF)</option>
             <option value="crypto" ${curSrc === "crypto" ? "selected" : ""}>Crypto</option>
           </select>
         </label>
         <label>Currency <input name="currency" maxlength="6" value="${esc(cur)}" required /></label>
       </div>
       <label>Symbol / Scheme Name <input name="symbol" required value="${esc(h.symbol || "")}" /></label>
       <div class="grid-3">
         <label>Quantity <input name="quantity" type="number" step="any" min="0" value="${esc(h.quantity ?? 0)}" /></label>
         <label>Avg Buy Price <input name="avg_price" type="number" step="0.01" min="0" value="${esc(h.avg_price ?? 0)}" /></label>
         <label>LTP / NAV <input name="ltp" type="number" step="0.01" min="0" value="${esc(h.ltp ?? "")}" /></label>
       </div>
       <div class="grid-2">
         <label>Invested Amount <input name="invested_amount" type="number" step="0.01" min="0" value="${esc(h.invested_amount ?? 0)}" /></label>
         <label>Current Value <input name="current_value" type="number" step="0.01" min="0" value="${esc(h.current_value ?? 0)}" /></label>
       </div>
       <p class="muted small" style="margin:-4px 0 0">Switching between Mutual Fund and Stock clears cached scheme codes so the next price refresh resolves the right market feed.</p>
       <div class="row-actions">
         <button type="button" class="btn btn-danger" id="btn-modal-del-holding" style="margin-right:auto">Delete</button>
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Save Changes</button>
       </div>
     </form>`
  );
  const form = $("#edit-holding-form");
  form.source.onchange = () => {
    form.currency.value = form.source.value === "indmoney_us" ? "USD" : (state.currency || "INR");
  };
  const delBtn = $("#btn-modal-del-holding");
  if (delBtn) {
    delBtn.onclick = async () => {
      if (!confirm(`Delete holding "${h.symbol}"?`)) return;
      try {
        await api(`/api/indmoney/holdings/${h.id}`, { method: "DELETE" });
        closeModal();
        toast("Holding deleted");
        await renderInsights();
      } catch (err) {
        toast(err.message);
      }
    };
  }
  form.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const ltpRaw = String(fd.get("ltp") || "").trim();
    try {
      await api(`/api/indmoney/holdings/${h.id}`, {
        method: "PUT",
        body: {
          source: fd.get("source"),
          currency: String(fd.get("currency") || "").trim().toUpperCase(),
          symbol: String(fd.get("symbol") || "").trim(),
          quantity: Number(fd.get("quantity") || 0),
          avg_price: Number(fd.get("avg_price") || 0),
          ltp: ltpRaw === "" ? null : Number(ltpRaw),
          invested_amount: Number(fd.get("invested_amount") || 0),
          current_value: Number(fd.get("current_value") || 0),
        },
      });
      closeModal();
      toast("Holding updated");
      await renderInsights();
    } catch (err) {
      toast(err.message);
    }
  };
}

function buildPortfolioDailyBarSvg(hist, baseCur) {
  const series = (hist?.series || []).slice();
  if (!series.length) {
    return `<p class="muted small center" style="padding:28px 0">No daily portfolio snapshots yet. Click <strong>Refresh Prices</strong> or import holdings to record today's bar.</p>`;
  }
  const W = 720, H = 250, padL = 56, padR = 16, padT = 22, padB = 34;
  const chartW = W - padL - padR, chartH = H - padT - padB;
  const rawMax = Math.max(0, ...series.map((s) => Number(s.total_value || 0)));
  const maxV = niceAxisMax(rawMax);
  const slotW = chartW / series.length;
  const barW = Math.min(48, Math.max(8, slotW * 0.56));
  const y = (v) => padT + chartH - (Math.max(0, Number(v || 0)) / maxV) * chartH;

  let grid = "";
  for (let i = 0; i <= 3; i++) {
    const val = (maxV * i) / 3;
    const gy = y(val);
    const dash = i === 0 ? "" : ` stroke-dasharray="3,3"`;
    grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)"${dash} stroke-width="1"/>`;
    grid += `<text x="${padL - 8}" y="${(gy + 3.5).toFixed(1)}" text-anchor="end" font-size="10.5" fill="var(--muted)">${esc(i === 0 ? "0" : shortAmt(val))}</text>`;
  }

  const labelStep = series.length > 14 ? Math.ceil(series.length / 10) : 1;
  const showVals = series.length <= 10;
  let bars = "";
  series.forEach((s, idx) => {
    const x = padL + idx * slotW + (slotW - barW) / 2;
    const segs = [
      { v: Number(s.in_value || 0), c: "#0E7C66", name: "IN Stocks" },
      { v: Number(s.us_value || 0), c: "#2563eb", name: "US Stocks" },
      { v: Number(s.mf_value || 0), c: "#d97706", name: "Mutual Funds" },
      { v: Number(s.crypto_value || 0), c: "#7c3aed", name: "Crypto" },
    ];
    let curY = padT + chartH;
    const total = Number(s.total_value || 0);
    const pnl = Number(s.total_pnl || 0);
    const tip = `${s.date}\nTotal: ${money(total, baseCur)}\nIN: ${money(s.in_value, baseCur)} · US: ${money(s.us_value, baseCur)} · MF: ${money(s.mf_value, baseCur)} · Crypto: ${money(s.crypto_value || 0, baseCur)}\nP&L: ${pnl >= 0 ? "+" : "−"}${money(Math.abs(pnl), baseCur)}`;
    let g = `<g><title>${esc(tip)}</title>`;
    for (const seg of segs) {
      if (seg.v <= 0) continue;
      const h = Math.max(1.5, (seg.v / maxV) * chartH);
      curY -= h;
      g += `<rect x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" fill="${seg.c}"/>`;
    }
    if (showVals && total > 0) {
      g += `<text x="${(x + barW / 2).toFixed(1)}" y="${(curY - 6).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="600" fill="var(--text)">${esc(shortAmt(total))}</text>`;
    }
    if (idx % labelStep === 0 || idx === series.length - 1) {
      const lbl = String(s.date || "").slice(5); // MM-DD
      g += `<text x="${(x + barW / 2).toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="10.5" fill="var(--muted)">${esc(lbl)}</text>`;
    }
    g += `</g>`;
    bars += g;
  });

  let deltaBadge = "";
  if (series.length >= 2) {
    const prev = Number(series[series.length - 2].total_value || 0);
    const curr = Number(series[series.length - 1].total_value || 0);
    const diff = curr - prev;
    const cls = diff >= 0 ? "pill-shared" : "pill-danger";
    deltaBadge = `<span class="pill ${cls}">${diff >= 0 ? "+" : "−"}${money(Math.abs(diff), baseCur)} vs ${esc(series[series.length - 2].date.slice(5))}</span>`;
  }

  return `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">
      <span class="muted small">Daily closing / synced value in <strong>${esc(baseCur)}</strong> (${series.length} day${series.length === 1 ? "" : "s"})</span>
      ${deltaBadge}
    </div>
    <div class="chart-box"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily portfolio value stacked bar chart">${grid}${bars}</svg></div>
    <div class="chart-legend">
      <span><i class="chart-legend-dot" style="background:#0E7C66"></i>IN Stocks</span>
      <span><i class="chart-legend-dot" style="background:#2563eb"></i>US Stocks</span>
      <span><i class="chart-legend-dot" style="background:#d97706"></i>Mutual Funds</span>
      <span><i class="chart-legend-dot" style="background:#7c3aed"></i>Crypto</span>
    </div>`;
}

function renderIndmoneyBox(pf, hist = null) {
  const box = $("#indmoney-portfolio-box");
  if (!box) return;
  if (pf) state.lastPortfolio = pf;
  if (hist) state.lastPortfolioHistory = hist;
  const activePf = pf || state.lastPortfolio || { holdings: [] };
  const activeHist = hist || state.lastPortfolioHistory || { series: [] };
  const baseCur = activePf.base_currency || state.currency || "INR";

  const tBtn = $("#btn-pf-view-table");
  const gBtn = $("#btn-pf-view-graph");
  if (tBtn) tBtn.classList.toggle("active", state.portfolioView !== "graph");
  if (gBtn) gBtn.classList.toggle("active", state.portfolioView === "graph");

  const holdings = activePf?.holdings || [];
  if (!holdings.length) {
    box.innerHTML = `<p class="muted small" style="margin:0">No holdings saved yet. Click <strong>Paste Portfolio</strong> to extract Mutual Funds, Indian Stocks, or US Stocks with your local LLM (or <strong>API Sync</strong> with an INDstocks token).</p>`;
    return;
  }
  const pnl = Number(activePf.total_pnl || 0);
  const pnlCls = pnl >= 0 ? "pos" : "neg";
  const lastSync = activePf.last_synced_at ? activePf.last_synced_at.slice(0, 16).replace("T", " ") + " UTC" : "—";
  const fxNote = activePf.usd_fx_rate ? ` <span class="muted small">(1 USD = ${Number(activePf.usd_fx_rate).toFixed(2)} ${esc(baseCur)})</span>` : "";

  const kpiStrip = `
    <div class="cashflow-grid" style="margin-bottom:10px">
      <div class="cf-item"><div class="cf-label">Invested (${esc(baseCur)})</div><div class="cf-val">${money(activePf.total_invested, baseCur)}</div></div>
      <div class="cf-item"><div class="cf-label">Current Value (${esc(baseCur)})</div><div class="cf-val">${money(activePf.total_current, baseCur)}</div></div>
      <div class="cf-item"><div class="cf-label">Unrealized P&amp;L (${esc(baseCur)})</div><div class="cf-val ${pnlCls}">${pnl >= 0 ? "+" : "−"}${money(Math.abs(pnl), baseCur)} (${activePf.total_pnl_pct}%)</div></div>
      <div class="cf-item"><div class="cf-label">Last Synced</div><div class="cf-val" style="font-size:0.8rem">${esc(lastSync)}</div>${fxNote}</div>
    </div>`;

  if (state.portfolioView === "graph") {
    box.innerHTML = kpiStrip + buildPortfolioDailyBarSvg(activeHist, baseCur);
    return;
  }

  const rows = holdings
    .map((h) => {
      const isUs = h.source === "indmoney_us";
      const isMf = h.source === "mutual_funds";
      const isCrypto = h.source === "crypto";
      const cur = (h.currency || (isUs ? "USD" : baseCur)).toUpperCase();
      const isForeign = cur !== baseCur.toUpperCase();
      const valBase = Number(h.current_value_base ?? h.current_value ?? 0);
      const pnlBase = Number(h.pnl_base ?? (valBase - Number(h.invested_amount_base ?? h.invested_amount ?? 0)));
      const hPnlNative = Number(h.pnl || 0);
      const badgeCls = isUs ? "pill-inv" : isMf ? "pill-warn" : isCrypto ? "pill-tag" : "pill-shared";
      const badgeTxt = isUs ? "US" : isMf ? "MF" : isCrypto ? "CRYPTO" : "IN";
      const qtyText = isCrypto
        ? Number(h.quantity).toLocaleString("en-US", { useGrouping: false, maximumFractionDigits: 18 })
        : Number(h.quantity).toFixed(isUs ? 4 : isMf ? 2 : 0);
      return `<tr>
        <td><strong>${esc(h.symbol)}</strong> <span class="pill ${badgeCls}">${badgeTxt}</span></td>
        <td class="num">${esc(qtyText)}</td>
        <td class="num">${money(h.avg_price, cur)}</td>
        <td class="num">${h.ltp !== null && h.ltp !== undefined ? money(h.ltp, cur) : "—"}</td>
        <td class="num"><strong>${money(valBase, baseCur)}</strong>${isForeign ? `<div class="muted small">${money(h.current_value, cur)}</div>` : ""}</td>
        <td class="num ${pnlBase >= 0 ? "credit" : ""}" style="${pnlBase < 0 ? "color:var(--danger)" : ""}">${pnlBase >= 0 ? "+" : "−"}${money(Math.abs(pnlBase), baseCur)} (${h.pnl_pct}%)${isForeign ? `<div class="muted small">${hPnlNative >= 0 ? "+" : "−"}${money(Math.abs(hPnlNative), cur)}</div>` : ""}</td>
        <td class="num" style="white-space:nowrap">
          <button type="button" class="btn btn-ghost btn-sm" data-edit-holding="${h.id}">Edit</button>
          <button type="button" class="btn btn-danger btn-sm" data-del-holding="${h.id}">Del</button>
        </td>
      </tr>`;
    })
    .join("");
  box.innerHTML = `${kpiStrip}
    <div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>Symbol</th><th class="num">Qty</th><th class="num">Avg</th><th class="num">LTP</th><th class="num">Value (${esc(baseCur)})</th><th class="num">P&amp;L (${esc(baseCur)})</th><th class="num">Actions</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  const byId = Object.fromEntries(holdings.map((h) => [String(h.id), h]));
  $$("[data-edit-holding]", box).forEach((btn) => {
    btn.onclick = () => {
      const h = byId[btn.dataset.editHolding];
      if (h) openEditHoldingModal(h);
    };
  });
  $$("[data-del-holding]", box).forEach((btn) => {
    btn.onclick = async () => {
      const h = byId[btn.dataset.delHolding];
      if (!h || !confirm(`Delete holding "${h.symbol}"?`)) return;
      try {
        await api(`/api/indmoney/holdings/${h.id}`, { method: "DELETE" });
        toast("Holding deleted");
        await renderInsights();
      } catch (err) {
        toast(err.message);
      }
    };
  });
}

async function renderInsights() {
  const todayD = new Date();
  const defFy = todayD.getMonth() >= 3 ? todayD.getFullYear() : todayD.getFullYear() - 1;
  const fySel = $("#fy-select");
  if (fySel && !fySel.options.length) {
    fySel.innerHTML = [defFy, defFy - 1, defFy - 2]
      .map((y) => `<option value="${y}">FY ${y}-${String(y + 1).slice(-2)}</option>`)
      .join("");
  }
  const activeFy = fySel ? Number(fySel.value || defFy) : defFy;

  const csvAcctSel = $("#csv-account-select");
  if (csvAcctSel) {
    csvAcctSel.innerHTML = state.accounts
      .map((a) => `<option value="${a.id}">${esc(a.name)}${a.identifier ? ` ••${esc(a.identifier)}` : ""}</option>`)
      .join("");
  }

  const [trendsRes, recRes, fyRes, rulesRes, fxRes, pfRes, pfHistRes, depRes] = await Promise.all([
    api(`/api/trends?month=${encodeURIComponent(state.month)}&months=12`),
    api("/api/recurring"),
    api(`/api/fy-summary?fy=${activeFy}`),
    api("/api/merchant-rules"),
    api("/api/fx-rates"),
    api("/api/indmoney/portfolio"),
    api("/api/indmoney/history?days=30"),
    api("/api/deposits"),
  ]);
  renderIndmoneyBox(pfRes, pfHistRes);
  renderDepositsBox(depRes);

  // Portfolio & Net Worth summary card at top of Insights
  const pfPill = $("#ins-pf-health-pill");
  const pfSub = $("#ins-pf-sub");
  const pfBody = $("#ins-pf-summary-body");
  const pfCount = Number(pfRes?.count || 0);
  const depCount = Number(depRes?.count || 0);
  if (pfPill) {
    if (!pfCount && !depCount) {
      pfPill.textContent = "No data";
      pfPill.className = "pill pill-private";
    } else if (!pfCount) {
      pfPill.textContent = "FD/RD Active";
      pfPill.className = "pill pill-shared";
    } else {
      const pp = Number(pfRes.total_pnl_pct || 0);
      pfPill.textContent = pp >= 0 ? `Healthy (+${pp}%)` : pp >= -5 ? `Watch (${pp}%)` : `Down (${pp}%)`;
      pfPill.className = `pill ${pp >= 0 ? "pill-shared" : pp >= -5 ? "pill-warn" : "pill-danger"}`;
    }
  }
  if (pfSub) {
    const syncTxt = pfRes?.last_synced_at ? `Updated ${pfRes.last_synced_at.slice(0, 16).replace("T", " ")} UTC` : "Net portfolio size, net worth & holding health";
    const depTxt = depCount ? ` · ${depCount} deposit${depCount === 1 ? "" : "s"}` : "";
    pfSub.textContent = `${pfCount} holding${pfCount === 1 ? "" : "s"}${depTxt} · ${syncTxt}`;
  }
  if (pfBody) pfBody.innerHTML = buildPortfolioSummaryHtml(pfRes, trendsRes.series || [], depRes);

  const nwBox = $("#networth-chart-box");
  if (nwBox) nwBox.innerHTML = buildNetWorthLineSvg(trendsRes.series || []);

  const fyBox = $("#fy-summary-box");
  if (fyBox) {
    const tagRows = (fyRes.by_tag || []).length
      ? fyRes.by_tag.map((t) => `<div class="kv-row"><span><span class="pill pill-tag">${esc(t.tag)}</span></span><strong>${money(t.total)}</strong></div>`).join("")
      : `<div class="muted small">No tagged transactions in FY ${esc(fyRes.fy)} yet. Add tags like <code>80C</code> or <code>Reimbursable</code> in Edit Transaction.</div>`;
    fyBox.innerHTML = `
      <div class="kv-row"><span>Income</span><strong class="credit">${money(fyRes.income)}</strong></div>
      <div class="kv-row"><span>Net Spend (after refunds)</span><strong>${money(fyRes.net_spend)}</strong></div>
      <div class="kv-row"><span>Investments</span><strong>${money(fyRes.investments)}</strong></div>
      <div style="border-top:1px dashed var(--border);margin-top:6px;padding-top:6px">
        <div class="small muted" style="margin-bottom:4px"><strong>By Tax / Custom Tag</strong></div>
        ${tagRows}
      </div>`;
  }

  const recSum = $("#recurring-summary");
  if (recSum) {
    recSum.textContent = `Spend ~${money(recRes.monthly_recurring_spend)}/mo (${money(recRes.annual_recurring_spend)}/yr) · SIP ~${money(recRes.monthly_recurring_sip)}/mo`;
  }
  const recList = $("#recurring-list");
  if (recList) {
    const rItems = recRes.items || [];
    recList.innerHTML = rItems.length
      ? rItems
          .map(
            (it) => `<div class="kv-row" style="align-items:center">
              <span><strong>${esc(it.merchant)}</strong> <span class="pill ${it.kind === "sip" ? "pill-inv" : "pill-private"}">${esc(it.kind)}</span> ${it.price_hiked ? `<span class="pill pill-danger">+${it.price_change_pct}% hike</span>` : ""} <span class="muted small">· ${it.months_seen} mo · last ${esc(it.last_date)}</span></span>
              <strong>${money(it.avg_amount)}/mo</strong>
            </div>`
          )
          .join("")
      : `<p class="muted small">No recurring merchants detected yet (needs ≥2 months of similar debits).</p>`;
  }

  const mrList = $("#merchant-rules-list");
  if (mrList) {
    const rules = rulesRes.rules || [];
    mrList.innerHTML = rules.length
      ? rules
          .map(
            (r) => `<div class="kv-row" style="align-items:center">
              <span><code>${esc(r.pattern)}</code> → ${r.category ? `<strong>${esc(r.category)}</strong>` : ""}${r.category_type ? ` <span class="pill pill-private">${esc(r.category_type)}</span>` : ""}${r.is_shared === 1 ? ` <span class="pill pill-shared">Home</span>` : r.is_shared === 0 ? ` <span class="pill pill-private">Private</span>` : ""} <span class="muted small">· ${r.hits || 0} hits</span></span>
              <button type="button" class="btn btn-danger btn-sm" data-del-mrule="${r.id}">Del</button>
            </div>`
          )
          .join("")
      : `<p class="muted small">No merchant auto-rules yet.</p>`;
    $$("[data-del-mrule]", mrList).forEach((btn) => {
      btn.onclick = async () => {
        await api(`/api/merchant-rules/${btn.dataset.delMrule}`, { method: "DELETE" });
        toast("Merchant rule deleted");
        await renderInsights();
      };
    });
  }

  const fxBadge = $("#fx-base-badge");
  if (fxBadge) fxBadge.textContent = `Base: ${fxRes.base_currency}`;
  const fxList = $("#fx-rates-list");
  if (fxList) {
    fxList.innerHTML = Object.entries(fxRes.rates || {})
      .sort()
      .map(([c, r]) => `<div class="kv-row"><span><strong>1 ${esc(c)}</strong></span><span>${Number(r).toFixed(4)} ${esc(fxRes.base_currency)}</span></div>`)
      .join("");
  }
  const fxForm = $("#fx-rate-form");
  if (fxForm) fxForm.classList.toggle("hidden", (state.user?.role || "member") !== "admin");
}

async function renderOverview() {
  const gamiPromise = loadGamification(state.month);
  const [data, trendData, budgetData, pfData, depData] = await Promise.all([
    api(`/api/dashboard?month=${encodeURIComponent(state.month)}`),
    api(`/api/trends?month=${encodeURIComponent(state.month)}&months=${state.trendMonths || 6}&scope=${encodeURIComponent(state.trendScope || "all")}`),
    api(`/api/budgets?month=${encodeURIComponent(state.month)}`),
    api("/api/indmoney/portfolio").catch(() => ({ holdings: [] })),
    api("/api/deposits").catch(() => ({ deposits: [] })),
  ]);

  // Top Net Portfolio stat box (clicks through to Insights)
  const pfCount = Number(pfData?.count || 0);
  const depCount = Number(depData?.count || 0);
  const pfTotal = Number(pfData?.total_current || 0);
  const depTotal = Number(depData?.total_current || 0);
  const pfStatEl = $("#stat-net-portfolio");
  const pfStatSubEl = $("#stat-net-portfolio-sub");
  if (pfStatEl) animateCounter(pfStatEl, pfCount || depCount ? pfTotal + depTotal : 0, (v) => money(v));
  if (pfStatSubEl) {
    if (!pfCount && !depCount) {
      pfStatSubEl.textContent = "Tap to add in Insights";
    } else if (pfCount) {
      const pp = Number(pfData?.total_pnl_pct || 0);
      pfStatSubEl.textContent = `${pp >= 0 ? "+" : ""}${pp}% P&L · ${pfCount} holding${pfCount === 1 ? "" : "s"}${depCount ? ` + ${depCount} FD/RD` : ""}`;
    } else {
      pfStatSubEl.textContent = `${depCount} FD/RD deposit${depCount === 1 ? "" : "s"}`;
    }
  }
  const pfStatBtn = $("#stat-portfolio-btn");
  if (pfStatBtn) pfStatBtn.onclick = () => loadTab("insights");
  const homeNet = Number(data.home.net_expenses ?? data.home.total_expenses);
  const homeRef = Number(data.home.refunds || 0);
  animateCounter($("#stat-home-total"), homeNet, (v) => money(v));
  $("#stat-home-sub").textContent = `Joint ${money(data.home.joint_spend)} + personal ${money(data.home.personal_covered)}${homeRef > 0 ? ` − ref ${money(homeRef)}` : ""}`;
  const deltaEl = $("#stat-home-delta");
  if (deltaEl) {
    const prevKey = shiftMonth(state.month, -1);
    const prevPoint = (trendData.series || []).find((pt) => pt.month === prevKey);
    const prevHome = Number(prevPoint?.home_net_spend || 0);
    if (prevPoint && prevHome > 0) {
      const diffPct = ((homeNet - prevHome) / prevHome) * 100;
      const sign = diffPct > 0 ? "+" : "";
      deltaEl.textContent = `${sign}${diffPct.toFixed(0)}% vs ${formatMonthLabel(prevKey).split(" ")[0]}`;
      deltaEl.className = `pulse-delta-chip ${diffPct > 0 ? "is-up" : "is-down"}`;
    } else {
      deltaEl.className = "pulse-delta-chip hidden";
      deltaEl.textContent = "";
    }
  }
  const pNet = Number(data.personal.net_spend ?? data.personal.spends);
  const pRef = Number(data.personal.refunds || 0);
  animateCounter($("#stat-personal-spend"), pNet, (v) => money(v));
  $("#stat-personal-shared").textContent = `${money(data.personal.shared_to_home)} Home${pRef > 0 ? ` · −${money(pRef)} ref` : ""}`;
  const totalInv = Number(data.personal.investments || 0) + Number(data.home.joint_investments || 0);
  animateCounter($("#stat-investments"), totalInv, (v) => money(v));
  $("#stat-inv-sub").textContent = `Mine ${money(data.personal.investments)} · Joint ${money(data.home.joint_investments)}`;
  const billsRem = Number(data.bills.total_remaining || 0);
  animateCounter($("#stat-bills-due"), billsRem, (v) => money(v));
  $("#stat-bills-sub").textContent = `${data.bills.pending_count} pending · ${data.bills.my_active_reminders} assigned to me`;
  const billsTile = $("#stat-bills-tile");
  if (billsTile) billsTile.classList.toggle("is-danger", billsRem > 0);

  // Cashflow & Savings summary card
  const pInc = Number(data.personal.income || 0);
  const pInv = Number(data.personal.investments || 0);
  const pSav = Number(data.personal.savings || 0);
  const pRate = Number(data.personal.savings_rate_pct || 0);
  const srBadge = $("#stat-savings-rate");
  if (srBadge) {
    srBadge.textContent = pInc > 0 ? `${pRate}% saved` : "No income";
    srBadge.className = `pill ${pSav < 0 ? "pill-danger" : "pill-shared"}`;
  }
  const cfGrid = $("#cashflow-grid");
  if (cfGrid) {
    const win = data.income_window;
    const winHint = win ? ` title="Income window: ${esc(win.start)} to ${esc(win.end)}"` : "";
    cfGrid.innerHTML = `
      <div class="cf-item"${winHint}><div class="cf-label">Income</div><div class="cf-val pos">${money(pInc)}</div></div>
      <div class="cf-item"><div class="cf-label">Net Spend</div><div class="cf-val">${money(pNet)}</div></div>
      <div class="cf-item"><div class="cf-label">Refunds</div><div class="cf-val pos">${money(pRef)}</div></div>
      <div class="cf-item"><div class="cf-label">Investments</div><div class="cf-val">${money(pInv)}</div></div>
      <div class="cf-item"><div class="cf-label">Net Savings</div><div class="cf-val ${pSav < 0 ? "neg" : "pos"}">${pSav < 0 ? "−" : ""}${money(Math.abs(pSav))}</div></div>`;
  }
  const cfBar = $("#cashflow-bar");
  if (cfBar) {
    cfBar.classList.add("liquid-bar");
    const base = Math.max(1, pInc, pNet + pInv);
    const spW = (pNet / base) * 100;
    const invW = (pInv / base) * 100;
    const savW = Math.max(0, (pSav / base) * 100);
    cfBar.innerHTML = `<div class="cf-seg-spend liquid-seg-spend" style="width:${spW.toFixed(1)}%" title="Net Spend"></div><div class="cf-seg-inv liquid-seg-inv" style="width:${invW.toFixed(1)}%" title="Investments"></div><div class="cf-seg-save liquid-seg-save" style="width:${savW.toFixed(1)}%" title="Savings"></div>`;
  }

  // Monthly trend SVG chart
  const trendBox = $("#trend-chart-box");
  if (trendBox) trendBox.innerHTML = buildTrendBarSvg(trendData.series || [], trendData.start_month);

  // Budgets card
  state.budgetCategories = budgetData.available_categories || [];
  const budgetsList = $("#budgets-list");
  if (budgetsList) {
    const budgets = budgetData.budgets || [];
    budgetsList.innerHTML = budgets.length
      ? budgets
          .map((b) => {
            const bCats = Array.isArray(b.categories) && b.categories.length ? b.categories : [b.category];
            const isMulti = bCats.length > 1;
            const catTagsHtml = isMulti
              ? `<div class="budget-cat-tags">${bCats.map((c) => `<span class="budget-cat-tag">${esc(c)}</span>`).join("")}</div>`
              : "";
            const txns = b.transactions || [];
            const txnHtml = txns.length
              ? txns
                  .map(
                    (t) => `<div class="kv-row budget-txn-row">
                      <span><strong>${esc(t.merchant)}</strong>${isMulti && t.category ? ` <span class="budget-cat-tag">${esc(t.category)}</span>` : ""} <span class="muted small">· ${esc(t.txn_date)}${t.txn_time ? ` ${esc(t.txn_time)}` : ""} · ${esc(t.account_name)}${t.account_identifier ? ` ••${esc(t.account_identifier)}` : ""}</span></span>
                      <strong>${money(t.counted_amount, b.currency)}${Math.abs(Number(t.amount) - Number(t.counted_amount)) > 0.01 && t.currency === b.currency ? ` <span class="muted small">(of ${money(t.amount, t.currency)})</span>` : ""}</strong>
                    </div>`
                  )
                  .join("")
              : `<div class="muted small" style="padding:4px 0">No matching expenses this month.</div>`;
            return `<details class="budget-row">
              <summary class="budget-summary">
                <div class="budget-head">
                  <span><strong>${esc(b.category)}</strong> <span class="pill ${b.scope === "home" ? "pill-shared" : "pill-private"}">${esc(b.scope)}</span> <span class="muted small">· ${txns.length} txn${txns.length === 1 ? "" : "s"}</span></span>
                  <span style="display:flex;align-items:center;gap:6px">
                    <span class="small ${b.status === "over" ? "danger-txt" : ""}"><strong>${money(b.spent)}</strong> / ${money(b.monthly_limit)} (${b.pct}%)</span>
                    <button type="button" class="btn btn-ghost btn-sm" style="padding:2px 6px;font-size:0.7rem" title="Edit budget" data-edit-budget="${b.id}">Edit</button>
                    <button type="button" class="btn btn-danger btn-sm" style="padding:2px 6px;font-size:0.7rem" title="Delete budget" data-del-budget="${b.id}">✕</button>
                  </span>
                </div>
                ${catTagsHtml}
                <div class="bar-track" style="margin-top:4px"><div class="budget-fill ${Number(b.pct || 0) >= 80 ? "heat-high" : Number(b.pct || 0) >= 60 ? "heat-mid" : "heat-low"}" style="width:${Math.min(100, Math.max(2, b.pct))}%"></div></div>
              </summary>
              <div class="budget-txns">${txnHtml}</div>
            </details>`;
          })
          .join("")
      : `<p class="muted small" style="margin:0">No budgets set yet. Click <strong>+ Set Budget</strong> to track category caps.</p>`;
    $$("[data-edit-budget]", budgetsList).forEach((btn) => {
      btn.onclick = (e) => {
        e.preventDefault();
        e.stopPropagation();
        const found = budgets.find((x) => String(x.id) === String(btn.dataset.editBudget));
        if (found) openBudgetModal(found);
      };
    });
    $$("[data-del-budget]", budgetsList).forEach((btn) => {
      btn.onclick = async (e) => {
        e.preventDefault();
        e.stopPropagation();
        await api(`/api/budgets/${btn.dataset.delBudget}`, { method: "DELETE" });
        toast("Budget removed");
        await renderOverview();
      };
    });
  }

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

  // Labeled category pie/donut chart only (bars removed)
  const cats = data.home.by_category || [];
  const donutBox = $("#category-donut-box");
  if (donutBox) {
    if (!cats.length) {
      donutBox.innerHTML = `<p class="muted small center" style="margin:0">No shared home expenses recorded for ${esc(state.month)}.</p>`;
    } else {
      donutBox.innerHTML = buildDonutSvg(cats);
      if (!isReducedMotion()) {
        const arcs = $$(".donut-arc", donutBox);
        arcs.forEach((arc) => {
          const circ = arc.dataset.circ || "314";
          arc.style.transition = "none";
          arc.setAttribute("stroke-dashoffset", circ);
        });
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            arcs.forEach((arc, i) => {
              arc.style.transition = `stroke-dashoffset 560ms var(--ease-expo) ${i * 45}ms`;
              arc.setAttribute("stroke-dashoffset", arc.dataset.finalOffset || "0");
            });
          });
        });
      }
    }
  }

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
  await gamiPromise;
  initScrollReveals();
  initMagneticButtons();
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
        color: ratio >= 0.65 && spend > 0 ? "#b45309" : "#0E7C66",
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
  if (state.txnTag) qs.set("tag", state.txnTag);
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

  const nowLocal = new Date();
  const localTodayIso = `${nowLocal.getFullYear()}-${String(nowLocal.getMonth() + 1).padStart(2, "0")}-${String(nowLocal.getDate()).padStart(2, "0")}`;
  const forceOpenDays = Boolean(state.txnQuery || isReviewFilter);
  const dayGroups = [];
  for (const t of items) {
    const dk = t.txn_date || "";
    let grp = dayGroups.length && dayGroups[dayGroups.length - 1].date === dk ? dayGroups[dayGroups.length - 1] : null;
    if (!grp) {
      grp = { date: dk, items: [] };
      dayGroups.push(grp);
    }
    grp.items.push(t);
  }

  const renderTxnRow = (t) => {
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
      const tagPills = String(t.tags || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
        .map((tg) => `<span class="pill pill-tag">${esc(tg)}</span>`)
        .join(" ");
      const anomalyPills = (t.anomalies || [])
        .map((an) =>
          an.type === "duplicate"
            ? `<span class="pill pill-dup" title="Same account, date, and amount appears ${an.count} times">${esc(an.label)}</span>`
            : `<span class="pill pill-gap" title="Expected balance ${money(an.expected, t.currency)} vs actual ${money(an.actual, t.currency)}">${esc(an.label)}</span>`
        )
        .join(" ");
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
      const delBtn = canModify
        ? `<button class="btn btn-danger btn-sm" data-del-txn="${t.id}">Delete</button>`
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
      const balAfterHtml =
        t.balance_after !== null && t.balance_after !== undefined
          ? `<div class="txn-bal" title="${t.balance_after_source === "email" ? "Reported in email alert" : "Computed from account balance"}">${t.account_type === "credit_card" ? "Avail" : "Bal"} ${money(t.balance_after, t.currency)}</div>`
          : "";
      return `<div class="txn-item">
        <div class="txn-top">
          <div class="txn-main">
            <div class="txn-title">${esc(t.merchant)} ${scopePill} ${typePill} ${reviewPill} ${anomalyPills} ${tagPills} ${splitPill} ${storyPills} ${locPill}</div>
            <div class="txn-meta">${timeLabel ? `<strong class="txn-time">${esc(timeLabel)}</strong> · ` : ""}${cardLabel} · ${esc(t.category)}${t.description && t.description !== t.merchant ? ` · ${esc(t.description)}` : ""}</div>
            ${noteLine}
          </div>
          <div class="txn-right">
            <div class="txn-amt-wrap">
              <div class="txn-amt ${amtClass}">${sign}${money(t.amount, t.currency)}</div>
              ${balAfterHtml}
            </div>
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
          ${delBtn}
        </div>
      </div>`;
  };

  box.innerHTML = dayGroups
    .map((grp) => {
      const st = dayStats.get(grp.date) || { count: grp.items.length, spent: 0 };
      const spendStr = st.spent > 0 ? ` · ${money(st.spent)}` : "";
      const savedOpen = state.expandedTxnDays ? state.expandedTxnDays[grp.date] : undefined;
      const isOpen = forceOpenDays || (savedOpen !== undefined ? Boolean(savedOpen) : grp.date === localTodayIso);
      return `<details class="txn-day-group" data-txn-day="${esc(grp.date)}" ${isOpen ? "open" : ""}>
        <summary class="txn-date-divider">
          <span class="txn-day-label"><span class="txn-day-chevron" aria-hidden="true">▸</span> ${esc(formatDateDivider(grp.date))}</span>
          <span class="muted small">${st.count} txn${st.count === 1 ? "" : "s"}${spendStr}</span>
        </summary>
        <div class="txn-day-items">${grp.items.map(renderTxnRow).join("")}</div>
      </details>`;
    })
    .join("");

  if (!forceOpenDays) {
    $$("[data-txn-day]", box).forEach((det) => {
      det.addEventListener("toggle", () => {
        if (!state.expandedTxnDays) state.expandedTxnDays = {};
        state.expandedTxnDays[det.dataset.txnDay] = det.open;
      });
    });
  }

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

  $$("[data-del-txn]", box).forEach((btn) => {
    btn.onclick = async () => {
      const txn = items.find((x) => Number(x.id) === Number(btn.dataset.delTxn));
      if (txn) await confirmDeleteTransaction(txn);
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

  const realYm = currentRealMonth();
  const buildSplitRow = (sp) => {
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
  };

  // Group splits by month; past months collapse by default with a monthly summary header
  const groups = new Map();
  for (const sp of splits) {
    const ym = (sp.txn_date || "").slice(0, 7) || "unknown";
    if (!groups.has(ym)) groups.set(ym, []);
    groups.get(ym).push(sp);
  }
  const sortedMonths = Array.from(groups.keys()).sort((a, b) => b.localeCompare(a));

  list.innerHTML = sortedMonths
    .map((ym) => {
      const mSplits = groups.get(ym);
      const isPast = ym !== "unknown" && ym < realYm;
      const openCnt = mSplits.filter((s) => !s.is_settled).length;
      const vol = mSplits.reduce((acc, s) => acc + Number(s.total_amount || 0), 0);
      const myNet = mSplits.reduce((acc, s) => {
        if (s.is_settled) return acc;
        const imp = Number(s.impact_amount || 0);
        if (imp <= 0.01) return acc;
        const iOwe = Number(s.impact_from_user_id) === Number(state.user?.id);
        return acc + (iOwe ? -imp : imp);
      }, 0);
      const statusPill = openCnt === 0
        ? `<span class="pill pill-shared">All Settled</span>`
        : `<span class="pill pill-warn">${openCnt} open</span>`;
      const netHtml = Math.abs(myNet) > 0.01
        ? `<span class="split-row-delta ${myNet < 0 ? "owe" : "owed"}">${myNet < 0 ? "−" : "+"}${money(Math.abs(myNet))}</span>`
        : `<span class="split-row-delta muted">Even</span>`;
      const label = ym === "unknown" ? "Other" : formatMonthLabel(ym);
      return `
      <details class="card card-collapse split-month-group"${isPast ? "" : " open"}>
        <summary class="collapse-head split-month-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <h3 style="margin:0">${esc(label)}</h3>
            ${statusPill}
            <span class="muted small">${mSplits.length} split${mSplits.length === 1 ? "" : "s"}</span>
          </div>
          <div class="split-row-right">
            ${netHtml}
            <span class="split-row-total">${money(vol)}</span>
          </div>
        </summary>
        <div class="collapse-body splits-month-body">
          ${mSplits.map(buildSplitRow).join("")}
        </div>
      </details>`;
    })
    .join("");

  $$("[data-settle-split-row]", list).forEach((btn) => {
    btn.onclick = async () => {
      const nextSettled = btn.dataset.nextSettled === "1";
      const res = await api(`/api/transactions/${btn.dataset.settleSplitRow}/split/settle`, {
        method: "POST",
        body: { is_settled: nextSettled },
      });
      toast(nextSettled ? "Marked split settled" : "Reopened split");
      if (nextSettled) handleGamificationDelta(res.gamification, btn);
      await renderSplits();
      loadGamification(state.month);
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
  const realYm = currentRealMonth();
  const buildStoryCard = (s) => {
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
  };

  // Group stories by latest transaction month (fallback to updated/created month)
  const storyMonth = (s) => {
    const dates = (s.transactions || []).map((t) => String(t.txn_date || "").slice(0, 7)).filter(Boolean).sort();
    if (dates.length) return dates[dates.length - 1];
    return String(s.updated_at || s.created_at || "").slice(0, 7) || "unknown";
  };
  const groups = new Map();
  for (const s of stories) {
    const ym = storyMonth(s);
    if (!groups.has(ym)) groups.set(ym, []);
    groups.get(ym).push(s);
  }
  const sortedMonths = Array.from(groups.keys()).sort((a, b) => b.localeCompare(a));

  box.innerHTML = sortedMonths
    .map((ym) => {
      const mStories = groups.get(ym);
      const isPast = ym !== "unknown" && ym < realYm;
      const openCnt = mStories.filter((s) => s.status !== "settled").length;
      const totalOut = mStories.reduce((acc, s) => acc + Number(s.total_debit || 0), 0);
      const totalNet = mStories.reduce((acc, s) => acc + Number(s.net || 0), 0);
      const statusPill = openCnt === 0
        ? `<span class="pill pill-shared">All Settled</span>`
        : `<span class="pill pill-warn">${openCnt} open</span>`;
      const netHtml = Math.abs(totalNet) > 0.01
        ? `<span class="split-row-delta ${totalNet < 0 ? "owe" : "owed"}">${totalNet < 0 ? "−" : "+"}${money(Math.abs(totalNet))}</span>`
        : `<span class="split-row-delta muted">Even</span>`;
      const label = ym === "unknown" ? "Other" : formatMonthLabel(ym);
      return `
      <details class="card card-collapse split-month-group"${isPast ? "" : " open"}>
        <summary class="collapse-head split-month-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <h3 style="margin:0">${esc(label)}</h3>
            ${statusPill}
            <span class="muted small">${mStories.length} stor${mStories.length === 1 ? "y" : "ies"}</span>
          </div>
          <div class="split-row-right">
            ${netHtml}
            <span class="split-row-total">${money(totalOut)} out</span>
          </div>
        </summary>
        <div class="collapse-body splits-month-body">
          ${mStories.map(buildStoryCard).join("")}
        </div>
      </details>`;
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
  const apParam = state.showScheduledAutopay ? "&include_autopay=1" : "";
  const [billsRes, alertsRes] = await Promise.all([
    api(`/api/bills?status=${encodeURIComponent(state.billStatus)}${apParam}`),
    api("/api/alerts"),
  ]);
  const bills = billsRes.bills || [];
  const hiddenAutopay = Number(billsRes.hidden_autopay_count || 0);
  const apBtn = $("#btn-toggle-autopay");
  if (apBtn) {
    if (state.billStatus === "active" && (hiddenAutopay > 0 || state.showScheduledAutopay)) {
      apBtn.classList.remove("hidden");
      apBtn.textContent = state.showScheduledAutopay
        ? "Hide scheduled autopay"
        : `Scheduled autopay (${hiddenAutopay})`;
      apBtn.classList.toggle("active", state.showScheduledAutopay);
    } else {
      apBtn.classList.add("hidden");
    }
  }
  const box = $("#bill-list");
  if (!bills.length) {
    box.innerHTML = `<div class="card center muted">${
      hiddenAutopay > 0
        ? `No actionable bills. ${hiddenAutopay} scheduled autopay bill(s) are hidden until balance is low or 1 day past autopay date.`
        : "No bills in this view."
    }</div>`;
  } else {
    box.innerHTML = bills
      .map((b) => {
        const isOverdue = b.status !== "paid" && b.days_until_due !== null && b.days_until_due < 0;
        const statusCls = b.status === "paid" ? "paid" : isOverdue ? "overdue" : b.status === "partial" ? "partial" : "";
        let duePill = "";
        if (b.status === "paid") {
          duePill = `<span class="pill pill-shared">Paid in Full</span>`;
        } else if (b.autopay_state === "low_balance") {
          duePill = `<span class="pill pill-danger">Low Balance for Autopay</span>`;
        } else if (b.autopay_state === "autopay_overdue") {
          duePill = `<span class="pill pill-danger">Autopay Overdue</span>`;
        } else if (isOverdue) {
          duePill = `<span class="pill pill-danger">Overdue ${Math.abs(b.days_until_due)}d</span>`;
        } else if (b.days_until_due === 0) {
          duePill = `<span class="pill pill-danger">Due Today</span>`;
        } else if (b.days_until_due !== null) {
          duePill = `<span class="pill pill-warn">Due in ${b.days_until_due}d</span>`;
        }
        const apPill =
          b.is_autopay && b.autopay_date && b.status !== "paid"
            ? `<span class="pill pill-private">Autopay ${esc(b.autopay_date)}</span>`
            : "";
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
        const apNote = b.is_autopay && b.autopay_reason ? ` · ${esc(b.autopay_reason)}` : "";
        const pct = Math.min(100, Math.round((Number(b.paid_amount) / Math.max(Number(b.total_amount_due), 1)) * 100));
        const actions =
          b.status !== "paid"
            ? `<div class="bill-actions">
                <button class="btn btn-primary btn-sm" data-bill-pay="${b.id}">Mark Total Paid</button>
                <button class="btn btn-ghost btn-sm" data-bill-autopay="${b.id}" data-ap-date="${esc(b.autopay_date || "")}">${b.autopay_date ? "Edit Autopay" : "Set Autopay"}</button>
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
            <div class="bill-title">${esc(b.biller_name)} ${duePill} ${apPill} ${partialPill} ${silPill}</div>
            <div class="bill-meta">
              Due ${esc(b.due_date)} · Assigned to <strong>${esc(b.assigned_name || "Unassigned")}</strong> · ${b.is_shared ? "Shared" : "Private"}${apNote}${minNote}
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

    $$("[data-bill-autopay]", box).forEach((btn) => {
      btn.onclick = () => {
        const curDate = btn.dataset.apDate || "";
        openModal(
          "Set Autopay Execution Date",
          `<form id="autopay-form" class="form-stack">
             <label>Autopay Date (hidden until 1 day past, or if account balance is low)
               <input name="autopay_date" type="date" value="${esc(curDate)}" />
             </label>
             <div class="row-actions">
               ${curDate ? `<button type="button" class="btn btn-ghost" id="btn-clear-autopay">Clear Autopay</button>` : ""}
               <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
               <button type="submit" class="btn btn-primary">Save</button>
             </div>
           </form>`
        );
        const clr = $("#btn-clear-autopay");
        if (clr) {
          clr.onclick = async () => {
            await api(`/api/bills/${btn.dataset.billAutopay}/autopay`, { method: "POST", body: { autopay_date: "" } });
            closeModal();
            toast("Autopay date cleared");
            await renderBills();
          };
        }
        $("#autopay-form").onsubmit = async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          await api(`/api/bills/${btn.dataset.billAutopay}/autopay`, {
            method: "POST",
            body: { autopay_date: fd.get("autopay_date") || "" },
          });
          closeModal();
          toast("Autopay date saved");
          await renderBills();
        };
      };
    });
    $$("[data-bill-pay]", box).forEach((btn) => {
      btn.onclick = async () => {
        const res = await api(`/api/bills/${btn.dataset.billPay}/mark-paid`, { method: "POST", body: {} });
        toast("Bill marked paid in full — daily alerts stopped");
        handleGamificationDelta(res.gamification, btn);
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
  const [data, aliasRes] = await Promise.all([
    api(`/api/dashboard?month=${encodeURIComponent(state.month)}`),
    api("/api/card-aliases").catch(() => ({ card_aliases: [] })),
  ]);
  state.accounts = data.accounts || [];
  const aliases = aliasRes.card_aliases || [];
  const userMap = Object.fromEntries(state.users.map((u) => [u.id, u.display_name || u.username]));

  const renderCard = (a) => {
    const ownerLabel = a.owner_type === "joint" ? "Joint" : (userMap[a.owner_user_id] || "Personal");
    const isCard = a.account_type === "credit_card";
    const isInv = a.account_type === "investment";
    const healthCls =
      a.payment_health === "green"
        ? "payment-green"
        : a.payment_health === "red"
        ? "payment-red"
        : a.payment_health === "amber"
        ? "payment-amber"
        : "";
    const payRow = isCard
      ? a.last_payment_date
        ? `<div class="kv-row"><span>Last payment</span><span class="pill ${a.payment_health === "green" ? "pill-shared" : a.payment_health === "red" ? "pill-danger" : "pill-warn"}">${esc(a.last_payment_date)} (${a.days_since_payment === 0 ? "today" : `${a.days_since_payment}d ago`})</span></div>`
        : a.payment_health && a.payment_health !== "none"
        ? `<div class="kv-row"><span>Last payment</span><span class="pill ${a.payment_health === "red" ? "pill-danger" : "pill-warn"}">No payment recorded (${a.days_since_payment}d since spend)</span></div>`
        : `<div class="kv-row"><span>Last payment</span><span class="muted small">No payment recorded</span></div>`
      : "";
    const balRow = isCard
      ? `${a.credit_limit !== null && a.credit_limit !== undefined ? `<div class="kv-row"><span>Credit limit</span><strong>${money(a.credit_limit, a.currency)}</strong></div>` : ""}${a.current_balance !== null && a.current_balance !== undefined ? `<div class="kv-row"><span>Available limit / bal</span><strong>${money(a.current_balance, a.currency)}</strong></div>` : ""}`
      : a.current_balance !== null && a.current_balance !== undefined
      ? `<div class="kv-row"><span>Current balance</span><strong>${money(a.current_balance, a.currency)}${a.balance_updated_at ? ` <span class="muted small">(${esc(String(a.balance_updated_at).slice(0, 10))})</span>` : ""}</strong></div>`
      : `<div class="kv-row"><span>Current balance</span><span class="muted small">Not set</span></div>`;

    const metricsHtml = isCard
      ? `<div class="kv-row"><span>Spends (${esc(state.month)})</span><strong>${money(a.spends, a.currency)}</strong></div>
         ${balRow}
         ${payRow}`
      : isInv
      ? `<div class="kv-row"><span>Investments (${esc(state.month)})</span><strong>${money(a.investments, a.currency)}</strong></div>
         ${Number(a.spends || 0) > 0 ? `<div class="kv-row"><span>Spends</span><strong>${money(a.spends, a.currency)}</strong></div>` : ""}
         ${Number(a.income || 0) > 0 ? `<div class="kv-row"><span>Income / Dividends</span><strong>${money(a.income, a.currency)}</strong></div>` : ""}
         ${balRow}`
      : `<div class="kv-row"><span>Spends (${esc(state.month)})</span><strong>${money(a.spends, a.currency)}</strong></div>
         <div class="kv-row"><span>Income</span><strong>${money(a.income, a.currency)}</strong></div>
         ${Number(a.investments || 0) > 0 ? `<div class="kv-row"><span>Investments</span><strong>${money(a.investments, a.currency)}</strong></div>` : ""}
         ${balRow}`;

    return `
      <div class="acct-card ${healthCls}">
        <div class="card-head" style="margin-bottom:6px">
          <h4>${esc(a.name)}</h4>
          <span class="pill ${a.owner_type === "joint" ? "pill-shared" : "pill-private"}">${esc(ownerLabel)}</span>
        </div>
        <div class="muted small">${esc(a.institution || a.account_type)}${a.identifier ? ` · <strong>••${esc(a.identifier)}</strong>` : " · no last-4 set"}</div>
        <div style="margin-top:10px">${metricsHtml}</div>
        <div style="margin-top:10px;display:flex;justify-content:flex-end;gap:6px;flex-wrap:wrap">
          ${isCard ? `<button class="btn btn-primary btn-sm" data-mark-acct-paid="${a.id}">Mark Paid</button>` : ""}
          <button class="btn btn-ghost btn-sm" data-edit-acct="${a.id}">Edit / Balance</button>
        </div>
      </div>`;
  };

  const banks = state.accounts.filter((a) => a.account_type === "bank");
  const cards = state.accounts.filter((a) => a.account_type === "credit_card");
  const invs = state.accounts.filter((a) => a.account_type === "investment");
  const others = state.accounts.filter((a) => !["bank", "credit_card", "investment"].includes(a.account_type));

  const sumBy = (list, fn) => list.reduce((s, a) => s + Number(fn(a) || 0), 0);
  const singleCur = (list) => {
    const cs = new Set(list.map((a) => (a.currency || state.currency || "INR").toUpperCase()));
    return cs.size === 1 ? [...cs][0] : "";
  };
  const fmtTotal = (list, fn, label) => {
    const cur = singleCur(list);
    if (!cur || !list.length) return "";
    return `${label} <strong>${money(sumBy(list, fn), cur)}</strong>`;
  };

  const cardOverdue = cards.filter((c) => c.payment_health === "red").length;
  const cardAmber = cards.filter((c) => c.payment_health === "amber").length;
  const cardMeta = [
    fmtTotal(cards, (a) => a.spends, `${esc(state.month)} Spend:`),
    cardOverdue ? `<span class="pill pill-danger">${cardOverdue} due</span>` : "",
    cardAmber ? `<span class="pill pill-warn">${cardAmber} watch</span>` : "",
  ].filter(Boolean).join(" · ");

  const bankTracked = banks.filter((a) => a.current_balance !== null && a.current_balance !== undefined);
  const bankMeta = [
    fmtTotal(bankTracked, (a) => a.current_balance, "Balance:"),
    fmtTotal(banks, (a) => a.spends, `${esc(state.month)} Spend:`),
  ].filter(Boolean).join(" · ");

  const invMeta = [
    fmtTotal(invs, (a) => a.investments, `${esc(state.month)} Invested:`),
  ].filter(Boolean).join(" · ");

  const sections = [
    { title: "Bank Accounts", items: banks, meta: bankMeta, empty: "No bank accounts yet." },
    { title: "Credit Cards", items: cards, meta: cardMeta, empty: "No credit cards yet." },
    { title: "Investment Accounts", items: invs, meta: invMeta, empty: "No investment accounts yet." },
  ];
  if (others.length) {
    sections.push({
      title: "Wallets & Other",
      items: others,
      meta: fmtTotal(others, (a) => a.spends, `${esc(state.month)} Spend:`),
      empty: "",
    });
  }

  $("#accounts-grid").innerHTML = sections
    .map(
      (sec) => `
      <div class="acct-section">
        <div class="acct-section-head">
          <h4 class="acct-section-title">${esc(sec.title)} <span class="pill pill-private">${sec.items.length}</span></h4>
          ${sec.meta ? `<div class="acct-section-meta">${sec.meta}</div>` : ""}
        </div>
        ${
          sec.items.length
            ? `<div class="accounts-grid">${sec.items.map(renderCard).join("")}</div>`
            : `<div class="acct-empty">${esc(sec.empty)}</div>`
        }
      </div>`
    )
    .join("");

  $$("[data-mark-acct-paid]").forEach((btn) => {
    btn.onclick = () => openMarkCardPaidModal(Number(btn.dataset.markAcctPaid));
  });
  $$("[data-edit-acct]").forEach((btn) => {
    btn.onclick = () => openEditAccountModal(Number(btn.dataset.editAcct));
  });

  // Detected unseen / linked card aliases
  const aliasCard = $("#card-aliases-card");
  if (aliasCard) {
    const unlinked = aliases.filter((x) => !x.account_id);
    const linked = aliases.filter((x) => x.account_id);
    if (!aliases.length) {
      aliasCard.classList.add("hidden");
    } else {
      aliasCard.classList.remove("hidden");
      const badge = $("#unlinked-cards-badge");
      if (badge) {
        badge.textContent = String(unlinked.length);
        badge.classList.toggle("hidden", unlinked.length === 0);
      }
      const acctOpts = (selectedId) =>
        `<option value="">— Select account —</option>` +
        state.accounts
          .map(
            (a) =>
              `<option value="${a.id}" ${Number(selectedId) === Number(a.id) ? "selected" : ""}>${esc(a.name)}${a.identifier ? ` (${esc(a.identifier)})` : ""} · ${esc(a.account_type)}</option>`
          )
          .join("");
      const rowHtml = (ca) => `
        <div class="kv-row" style="gap:8px;align-items:center;flex-wrap:wrap;padding:6px 0;border-bottom:1px solid var(--border)">
          <div style="flex:1;min-width:180px">
            <strong>Card XX${esc(ca.identifier)}</strong>
            <span class="muted small">${[ca.institution, ca.sample_merchant].filter(Boolean).map(esc).join(" · ") || "Detected from email"}</span>
          </div>
          <select data-alias-select="${ca.id}" style="max-width:240px">${acctOpts(ca.account_id)}</select>
          <button class="btn btn-primary btn-sm" data-alias-save="${ca.id}">${ca.account_id ? "Update" : "Link"}</button>
        </div>`;
      $("#unlinked-cards-list").innerHTML = unlinked.length
        ? unlinked.map(rowHtml).join("")
        : `<div class="muted small">All detected cards are linked.</div>`;
      const linkedDet = $("#linked-cards-details");
      if (linkedDet) {
        linkedDet.classList.toggle("hidden", linked.length === 0);
        const linkedSum = $("#linked-cards-summary");
        if (linkedSum) linkedSum.textContent = `Linked cards (${linked.length})`;
        $("#linked-cards-list").innerHTML = linked.map(rowHtml).join("");
      }
      $$("[data-alias-save]", aliasCard).forEach((btn) => {
        btn.onclick = async () => {
          const aid = btn.dataset.aliasSave;
          const sel = $(`[data-alias-select="${aid}"]`, aliasCard);
          const acctId = sel && sel.value ? Number(sel.value) : null;
          const res = await api(`/api/card-aliases/${aid}/link`, {
            method: "POST",
            body: { account_id: acctId, reassign_existing: true },
          });
          toast(
            acctId
              ? `Card linked${res.reassigned_bills ? ` (${res.reassigned_bills} bill(s) updated)` : ""}`
              : "Card unlinked"
          );
          await renderAccounts();
        };
      });
    }
  }

  // Per-account totals table (moved from Overview)
  const summaryBody = $("#accounts-summary-body");
  if (summaryBody) {
    summaryBody.innerHTML = state.accounts
      .map((a) => {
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
      })
      .join("");
  }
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
      const res = await api(`/api/accounts/${acctId}/mark-paid`, {
        method: "POST",
        body: { paid_date: paidDate, amount },
      });
      closeModal();
      toast(`${a.name} marked paid (${money(amount, a.currency || state.currency)})`);
      handleGamificationDelta(res.gamification, $(`[data-mark-acct-paid="${acctId}"]`) || $("#accounts-grid"));
      await renderAccounts();
      loadGamification(state.month);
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
        : "#0E7C66";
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

async function confirmDeleteTransaction(txn, closeEditModal = false) {
  const label = `${txn.merchant || "Transaction"} (${money(txn.amount, txn.currency)} on ${(txn.txn_date || "").slice(0, 10)})`;
  if (!confirm(`Delete ${label}?\nThis cannot be undone.`)) return false;
  try {
    await api(`/api/transactions/${txn.id}`, { method: "DELETE" });
    if (closeEditModal) closeModal();
    toast("Transaction deleted");
    await renderTransactions();
    return true;
  } catch (err) {
    toast(err.message);
    return false;
  }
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
       <div class="grid-3">
         <label>Amount <input name="amount" type="number" step="0.01" min="0.01" value="${esc(txn.amount)}" required /></label>
         <label>Date <input name="txn_date" type="date" value="${esc((txn.txn_date || "").slice(0, 10))}" required /></label>
         <label>Time <input name="txn_time" type="time" value="${esc((txn.txn_time || "").slice(0, 5))}" /></label>
       </div>
       <div class="grid-2">
         <label>Merchant / Counterparty <input name="merchant" value="${esc(txn.merchant || "")}" required /></label>
         <label>Category <input name="category" value="${esc(txn.category || "General")}" /></label>
       </div>
       <label>Description <input name="description" value="${esc(txn.description || "")}" /></label>
       <label>Note (optional) <input name="notes" value="${esc(txn.notes || "")}" placeholder="Personal note..." /></label>
       <label>Tags (comma-separated) <input name="tags" value="${esc(txn.tags || "")}" placeholder="80C, Reimbursable, Work..." />
         <div class="tag-chip-row">
           ${["80C", "80D", "Work", "Reimbursable", "Warranty", "Tax"].map((tg) => `<button type="button" class="tag-chip" data-add-tag="${tg}">+${tg}</button>`).join("")}
         </div>
       </label>
       <label style="flex-direction:row;align-items:center;gap:8px">
         <input name="create_merchant_rule" type="checkbox" style="width:auto" /> Remember merchant rule (auto-categorize future &amp; existing)
       </label>
       ${saveExRow}
       <div class="row-actions">
         <button type="button" class="btn btn-danger" id="btn-modal-del-txn" style="margin-right:auto">Delete</button>
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">${txn.needs_review ? "Mark Reviewed & Save" : "Save Changes"}</button>
       </div>
     </form>`
  );
  const form = $("#edit-txn-form");
  const modalDelBtn = $("#btn-modal-del-txn");
  if (modalDelBtn) modalDelBtn.onclick = () => confirmDeleteTransaction(txn, true);
  $$("[data-add-tag]", form).forEach((chip) => {
    chip.onclick = () => {
      const cur = String(form.tags.value || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const tg = chip.dataset.addTag;
      if (!cur.some((x) => x.toLowerCase() === tg.toLowerCase())) cur.push(tg);
      form.tags.value = cur.join(", ");
    };
  });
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
          txn_time: String(fd.get("txn_time") || "").trim(),
          merchant: String(fd.get("merchant") || "").trim(),
          category: String(fd.get("category") || "").trim(),
          description: String(fd.get("description") || "").trim(),
          notes: String(fd.get("notes") || "").trim(),
          tags: String(fd.get("tags") || "").trim(),
          create_merchant_rule: fd.get("create_merchant_rule") === "on",
          apply_rule_existing: fd.get("create_merchant_rule") === "on",
          clear_review: true,
          save_as_example: fd.get("save_as_example") === "on",
        },
      });
      closeModal();
      toast(
        res.saved_example
          ? "Saved transaction & sender example!"
          : res.saved_rule
          ? `Saved + auto-rule (${res.saved_rule.applied_count || 0} updated)`
          : "Transaction updated"
      );
      if (res.gamification) {
        handleGamificationDelta(res.gamification, $(`.filter-pill[data-scope="review"]`) || $("#txn-list"));
        loadGamification(state.month);
      }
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

async function renderEmailLogs() {
  const tbody = $("#email-logs-body");
  if (!tbody) return;
  const q = ($("#email-logs-search")?.value || "").trim();
  const userEmail = ($("#email-logs-user-email")?.value || "").trim();
  const status = $("#email-logs-status")?.value || "";
  const method = $("#email-logs-method")?.value || "";
  const hasFilter = Boolean(q || userEmail || status || method);
  const qs = new URLSearchParams({ limit: hasFilter ? "150" : "80" });
  if (q) qs.set("q", q);
  if (userEmail) qs.set("user_email", userEmail);
  if (status) qs.set("status", status);
  if (method) qs.set("parse_method", method);
  let logsRes;
  try {
    logsRes = await api(`/api/email-logs?${qs.toString()}`);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted small center">Failed to load email logs: ${esc(err.message)}</td></tr>`;
    return;
  }
  const st = logsRes.stats || {};
  $("#log-stats").textContent = `${st.total || 0} emails · ${st.learned_hits || 0} learned-regex · ${st.llm_calls || 0} LLM (${st.llm_tokens || 0} tokens)`;
  const logRows = logsRes.logs || [];
  const matchEl = $("#email-logs-match-count");
  if (matchEl) {
    const totalMatched = logsRes.total_matched ?? logRows.length;
    matchEl.textContent = hasFilter
      ? `${logRows.length}${totalMatched > logRows.length ? ` of ${totalMatched}` : ""} matching`
      : `Showing latest ${logRows.length}`;
  }
  tbody.innerHTML = logRows.length
    ? logRows
        .map((l) => {
          const parserText = l.matched_rule_id ? `${l.parse_method} #${l.matched_rule_id}` : (l.parse_method || "—");
          const exText = l.example_matched_id ? `<div class="muted small">ex #${l.example_matched_id}</div>` : "";
          const mbInfo = l.mailbox_label
            ? `${esc(l.mailbox_label)}${l.mailbox_user ? ` (${esc(l.mailbox_user)})` : ""}`
            : (l.mailbox_user ? esc(l.mailbox_user) : "");
          const detailBlock = `
          <details style="margin-top:4px">
            <summary class="small" style="cursor:pointer;color:var(--accent)">View email</summary>
            <div style="margin-top:6px">
              <div class="muted small">${mbInfo ? `<strong>Mailbox:</strong> ${mbInfo} · ` : ""}<strong>From:</strong> ${esc(l.sender || "—")} · <strong>Date:</strong> ${esc(l.received_at || l.created_at)}</div>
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
        })
        .join("")
    : `<tr><td colspan="4" class="muted small center">${hasFilter ? "No emails match your filter." : "No processed emails yet."}</td></tr>`;
  $$("[data-reprocess-log]", tbody).forEach((btn) => {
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
}

async function renderSettings() {
  const [mbRes, usersRes, rulesRes, tlRes, exRes] = await Promise.all([
    api("/api/mailboxes"),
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
    ? `LLM extractor: <strong>Enabled</strong> · active model <code>${esc(state.openrouterModel)}</code> (LLM-first by default; falls back to regex if unavailable)`
    : `LLM extractor: <strong>Not configured</strong> (add <code>OPENROUTER_API_KEY</code> via <code>secrets.env</code> / <code>pass</code>; active model <code>${esc(state.openrouterModel)}</code>).`;
  const lf = $("#llm-form");
  if (lf) {
    lf.openrouter_model.value = state.openrouterModel || "";
    try {
      const llmCfg = await api("/api/settings/llm");
      if (lf.llm_default_extractor) lf.llm_default_extractor.checked = llmCfg.llm_default_extractor !== false;
    } catch (_) {}
  }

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

  const emailUserSel = $("#email-logs-user-email");
  if (emailUserSel) {
    const prevVal = emailUserSel.value;
    const seen = new Map();
    const userById = Object.fromEntries(state.users.map((u) => [u.id, u]));
    (mbRes.mailboxes || []).forEach((m) => {
      const addr = String(m.imap_user || "").trim();
      if (!addr) return;
      const key = addr.toLowerCase();
      if (!seen.has(key)) {
        const owner = m.owner_user_id ? userById[m.owner_user_id] : null;
        const prefix = owner ? (owner.display_name || owner.username) : (m.owner_type === "joint" ? "Joint" : "");
        seen.set(key, { value: addr, label: prefix ? `${prefix} · ${addr}` : addr });
      }
    });
    state.users.forEach((u) => {
      const addr = String(u.email || "").trim();
      if (!addr) return;
      const key = addr.toLowerCase();
      if (!seen.has(key)) {
        seen.set(key, { value: addr, label: `${u.display_name || u.username} · ${addr}` });
      }
    });
    const opts = Array.from(seen.values()).sort((a, b) => a.label.toLowerCase().localeCompare(b.label.toLowerCase()));
    emailUserSel.innerHTML =
      `<option value="">All User Emails</option>` +
      opts.map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("");
    if (prevVal && Array.from(emailUserSel.options).some((op) => op.value === prevVal)) {
      emailUserSel.value = prevVal;
    }
  }
  await renderEmailLogs();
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
    if (e.key !== "Escape") return;
    const chModal = $("#challenge-modal");
    if (chModal && !chModal.classList.contains("hidden")) {
      closeChallengeModal();
      return;
    }
    const genModal = $("#modal-backdrop");
    if (genModal && !genModal.classList.contains("hidden")) {
      closeModal();
      return;
    }
    if (isTrophyDrawerOpen()) {
      closeTrophyDrawer();
      return;
    }
    const monthPop = $("#month-popover");
    if (monthPop && !monthPop.classList.contains("hidden")) {
      closeMonthPopover();
    }
  });
  const btnXpPill = $("#btn-xp-pill");
  if (btnXpPill) btnXpPill.onclick = () => openTrophyDrawer(btnXpPill);
  const btnOpenTrophies = $("#btn-open-trophies");
  if (btnOpenTrophies) btnOpenTrophies.onclick = () => openTrophyDrawer(btnOpenTrophies);
  const btnCloseTrophies = $("#btn-close-trophies");
  if (btnCloseTrophies) btnCloseTrophies.onclick = () => closeTrophyDrawer();
  const trophyBackdrop = $("#trophy-backdrop");
  if (trophyBackdrop) trophyBackdrop.onclick = () => closeTrophyDrawer();

  const btnClaimPulse = $("#btn-claim-pulse");
  if (btnClaimPulse) {
    btnClaimPulse.onclick = async () => {
      if (btnClaimPulse.disabled) return;
      btnClaimPulse.disabled = true;
      try {
        const res = await api("/api/gamification/checkin", { method: "POST", body: {} });
        const viewingOtherMonth = !!(
          res.gamification &&
          state.month &&
          res.gamification.month &&
          res.gamification.month !== state.month
        );
        if (res.gamification) {
          const prev = state.gamification;
          state.gamification = viewingOtherMonth
            ? {
                ...res.gamification,
                month: state.month,
                challenges: prev && prev.month === state.month ? prev.challenges || [] : [],
              }
            : res.gamification;
          applyMotionPreference(state.gamification.preferences?.motion_mode || "full");
          _syncTopbarXpFromState();
          renderPulseMomentum(state.gamification);
          if (!viewingOtherMonth) renderHomeChallenges(state.gamification);
          if (isTrophyDrawerOpen()) renderTrophyDrawer(state.gamification);
        }
        if (res.already_checked_in) {
          toast("Daily pulse already claimed today");
        } else {
          handleGamificationDelta(res.delta, btnClaimPulse, { skipOptimisticXp: true });
          toast(`Daily pulse claimed (+${Number(res.delta?.xp_gained || 10)} XP)`);
        }
        if (viewingOtherMonth) await loadGamification(state.month);
      } catch (err) {
        btnClaimPulse.disabled = false;
        toast(err.message);
      }
    };
  }

  const btnAddChallenge = $("#btn-add-challenge");
  if (btnAddChallenge) btnAddChallenge.onclick = () => openChallengeModal(null, btnAddChallenge);
  const btnChallengeClose = $("#challenge-modal-close");
  if (btnChallengeClose) btnChallengeClose.onclick = () => closeChallengeModal();
  const btnChallengeCancel = $("#btn-cancel-challenge");
  if (btnChallengeCancel) btnChallengeCancel.onclick = () => closeChallengeModal();
  const challengeModal = $("#challenge-modal");
  if (challengeModal) {
    challengeModal.onclick = (e) => {
      if (e.target.id === "challenge-modal") closeChallengeModal();
    };
  }
  const challengeForm = $("#challenge-form");
  if (challengeForm) {
    challengeForm.onsubmit = async (e) => {
      e.preventDefault();
      const errEl = $("#challenge-form-error");
      if (errEl) {
        errEl.textContent = "";
        errEl.classList.add("hidden");
      }
      const fd = new FormData(challengeForm);
      const idRaw = String(fd.get("id") || "").trim();
      const payload = {
        month: String(fd.get("month") || "").trim(),
        title: String(fd.get("title") || "").trim(),
        metric: String(fd.get("metric") || "home_spend_cap").trim(),
        target_value: Number(fd.get("target_value")),
      };
      if (idRaw) payload.id = Number(idRaw);
      try {
        await api("/api/gamification/challenges", { method: "POST", body: payload });
        closeChallengeModal();
        toast(idRaw ? "Challenge updated" : "Shared Home challenge created");
        await loadGamification(state.month);
      } catch (err) {
        if (errEl) {
          errEl.textContent = err.message || "Could not save challenge";
          errEl.classList.remove("hidden");
        }
        toast(err.message || "Could not save challenge");
      }
    };
  }
  const btnDeleteChallenge = $("#btn-delete-challenge");
  if (btnDeleteChallenge) {
    btnDeleteChallenge.onclick = async () => {
      const idRaw = $("#challenge-form")?.elements?.id?.value;
      if (!idRaw) return;
      try {
        await api(`/api/gamification/challenges/${encodeURIComponent(idRaw)}`, { method: "DELETE" });
        closeChallengeModal();
        toast("Challenge deleted");
        await loadGamification(state.month);
      } catch (err) {
        toast(err.message);
      }
    };
  }

  const prefMotionFull = $("#pref-motion-full");
  const prefMotionRed = $("#pref-motion-reduced");
  if (prefMotionFull) prefMotionFull.onclick = () => saveGamificationPreference({ motion_mode: "full" });
  if (prefMotionRed) prefMotionRed.onclick = () => saveGamificationPreference({ motion_mode: "reduced" });
  const prefSoundOff = $("#pref-sound-off");
  const prefSoundOn = $("#pref-sound-on");
  if (prefSoundOff) prefSoundOff.onclick = () => saveGamificationPreference({ sound_enabled: false });
  if (prefSoundOn) prefSoundOn.onclick = () => saveGamificationPreference({ sound_enabled: true });
  $("#btn-logout").onclick = async () => {
    await api("/api/auth/logout", { method: "POST" });
    state.user = null;
    await checkAuth();
  };
  $$("[data-breakdown]").forEach((btn) => {
    btn.onclick = () => openDashboardBreakdownModal(btn.dataset.breakdown);
  });
  async function triggerPullAll(btn, onDone) {
    const labelEl = btn.querySelector(".btn-label");
    const hasIcon = !!btn.querySelector(".sync-icon");
    const orig = labelEl ? labelEl.textContent : hasIcon ? "" : btn.textContent;
    btn.disabled = true;
    btn.classList.add("is-syncing");
    if (labelEl) labelEl.textContent = "Pulling...";
    else if (!hasIcon) btn.textContent = "Pulling...";
    try {
      const res = await api("/api/sync", { method: "POST", body: {} });
      toast(formatSyncToast(res.results));
      await onDone();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.classList.remove("is-syncing");
      if (labelEl) labelEl.textContent = orig;
      else if (!hasIcon) btn.textContent = orig;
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
  const tagSel = $("#txn-tag-filter");
  if (tagSel) {
    tagSel.onchange = (e) => {
      state.txnTag = e.target.value || "";
      renderTransactions();
    };
  }
  const btnExportCsv = $("#btn-export-csv");
  if (btnExportCsv) {
    btnExportCsv.onclick = () => {
      const qs = new URLSearchParams({
        scope: state.txnScope === "review" ? "all" : state.txnScope,
        month: state.month,
      });
      if (state.txnAccountId) qs.set("account_id", state.txnAccountId);
      if (state.txnTag) qs.set("tag", state.txnTag);
      if (state.txnQuery) qs.set("q", state.txnQuery);
      window.location.href = `/api/export/transactions.csv?${qs.toString()}`;
    };
  }
  const trendScopeSel = $("#trend-scope-select");
  if (trendScopeSel) {
    trendScopeSel.value = state.trendScope || "all";
    trendScopeSel.onchange = async (e) => {
      state.trendScope = e.target.value || "all";
      await renderOverview();
    };
  }
  const trendSel = $("#trend-months-select");
  if (trendSel) {
    trendSel.onchange = (e) => {
      state.trendMonths = Number(e.target.value || 6);
      renderOverview();
    };
  }
  const btnAddBudget = $("#btn-open-add-budget");
  if (btnAddBudget) btnAddBudget.onclick = () => openBudgetModal();
  const btnAddMrule = $("#btn-open-add-mrule");
  if (btnAddMrule) btnAddMrule.onclick = () => openMerchantRuleModal();
  const btnSnap = $("#btn-open-snapshot");
  if (btnSnap) btnSnap.onclick = () => openSnapshotModal();
  const btnIndSync = $("#btn-open-indmoney-sync");
  if (btnIndSync) btnIndSync.onclick = () => openIndmoneySyncModal();
  const btnMfPaste = $("#btn-open-mf-paste");
  if (btnMfPaste) btnMfPaste.onclick = () => openMfPasteModal();
  const btnAddFd = $("#btn-add-fd");
  if (btnAddFd) btnAddFd.onclick = () => openDepositModal("fd");
  const btnAddRd = $("#btn-add-rd");
  if (btnAddRd) btnAddRd.onclick = () => openDepositModal("rd");
  const btnPfTable = $("#btn-pf-view-table");
  if (btnPfTable) {
    btnPfTable.onclick = () => {
      state.portfolioView = "table";
      renderIndmoneyBox();
    };
  }
  const btnPfGraph = $("#btn-pf-view-graph");
  if (btnPfGraph) {
    btnPfGraph.onclick = () => {
      state.portfolioView = "graph";
      renderIndmoneyBox();
    };
  }
  const btnRefPrices = $("#btn-refresh-market-prices");
  if (btnRefPrices) {
    btnRefPrices.onclick = async () => {
      const orig = btnRefPrices.textContent;
      btnRefPrices.disabled = true;
      btnRefPrices.textContent = "Updating...";
      try {
        const res = await api("/api/indmoney/refresh-prices", { method: "POST", body: {} });
        toast(`Prices updated: ${res.updated} refreshed${res.failed ? `, ${res.failed} unmatched` : ""}`);
        handleGamificationDelta(res.gamification, btnRefPrices);
        await renderInsights();
        loadGamification(state.month);
      } catch (err) {
        toast(err.message);
      } finally {
        btnRefPrices.disabled = false;
        btnRefPrices.textContent = orig;
      }
    };
  }
  const fySel = $("#fy-select");
  if (fySel) fySel.onchange = () => renderInsights();
  const btnExportFy = $("#btn-export-fy-csv");
  if (btnExportFy) {
    btnExportFy.onclick = () => {
      const fy = $("#fy-select")?.value || "";
      if (fy) window.location.href = `/api/export/transactions.csv?fy=${encodeURIComponent(fy)}`;
    };
  }
  const fxForm = $("#fx-rate-form");
  if (fxForm) {
    fxForm.onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(fxForm);
      try {
        await api("/api/fx-rates", {
          method: "POST",
          body: { currency: fd.get("currency"), rate_to_base: Number(fd.get("rate_to_base")) },
        });
        fxForm.reset();
        toast("FX rate updated");
        await renderInsights();
      } catch (err) {
        toast(err.message);
      }
    };
  }
  const bindRefreshFx = (btn, onDone) => {
    if (!btn) return;
    btn.onclick = async () => {
      const orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Updating...";
      try {
        const res = await api("/api/fx-rates/refresh", { method: "POST", body: {} });
        toast(`Updated ${res.updated_count} FX rate(s) (${res.source || "live"})`);
        handleGamificationDelta(res.gamification, btn);
        if (onDone) await onDone();
        loadGamification(state.month);
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = orig;
      }
    };
  };
  bindRefreshFx($("#btn-refresh-fx"), () => renderInsights());
  bindRefreshFx($("#btn-txn-refresh-fx"), () => renderTransactions());
  const csvForm = $("#csv-preview-form");
  if (csvForm) {
    csvForm.onsubmit = async (e) => {
      e.preventDefault();
      const file = $("#csv-file-input")?.files?.[0];
      if (!file) return toast("Select a CSV file first");
      const acctId = Number($("#csv-account-select").value);
      const csvText = await file.text();
      const box = $("#csv-preview-box");
      try {
        const res = await api("/api/statement/preview", {
          method: "POST",
          body: { account_id: acctId, csv_text: csvText },
        });
        const missing = (res.rows || []).filter((r) => r.status === "missing");
        box.innerHTML = `<div class="muted small" style="margin-bottom:8px">Parsed <strong>${res.total_rows}</strong> row(s): <strong>${res.matched_count}</strong> already matched, <strong>${missing.length}</strong> missing.</div>` +
          (missing.length
            ? `<div class="stack-sm" style="max-height:220px;overflow:auto;margin-bottom:8px">${missing
                .map(
                  (m, idx) => `<label class="kv-row" style="align-items:center;cursor:pointer">
                    <span><input type="checkbox" data-csv-idx="${idx}" checked style="width:auto;margin-right:6px" /><strong>${esc(m.txn_date)}</strong> · ${esc(m.merchant.slice(0, 42))}</span>
                    <strong class="${m.direction === "credit" ? "credit" : ""}">${m.direction === "credit" ? "+" : "−"}${money(m.amount)}</strong>
                  </label>`
                )
                .join("")}</div>
              <button type="button" id="btn-commit-csv" class="btn btn-primary btn-sm">Import Selected Missing Rows</button>`
            : `<p class="muted small">Everything is already reconciled!</p>`);
        const commitBtn = $("#btn-commit-csv");
        if (commitBtn) {
          commitBtn.onclick = async () => {
            const chosen = missing.filter((_, idx) => $(`[data-csv-idx="${idx}"]`, box)?.checked);
            if (!chosen.length) return toast("No rows selected");
            const out = await api("/api/statement/commit", {
              method: "POST",
              body: { account_id: acctId, rows: chosen },
            });
            toast(`Imported ${out.inserted} row(s), skipped ${out.skipped}`);
            box.innerHTML = "";
            $("#csv-file-input").value = "";
            await renderInsights();
          };
        }
      } catch (err) {
        box.innerHTML = `<p class="small" style="color:var(--danger)">${esc(err.message)}</p>`;
      }
    };
  }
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
    const nowD = new Date();
    const localDate = `${nowD.getFullYear()}-${String(nowD.getMonth() + 1).padStart(2, "0")}-${String(nowD.getDate()).padStart(2, "0")}`;
    const localTime = `${String(nowD.getHours()).padStart(2, "0")}:${String(nowD.getMinutes()).padStart(2, "0")}`;
    openModal(
      "New Entry",
      `<form id="add-txn-form" class="form-stack">
         <label>Account <select name="account_id" required>${opts}</select></label>
         <div class="grid-3">
           <label>Amount <input name="amount" type="number" step="0.01" required /></label>
           <label>Date <input name="txn_date" type="date" value="${localDate}" required /></label>
           <label>Time <input name="txn_time" type="time" value="${localTime}" /></label>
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
          txn_time: String(fd.get("txn_time") || "").trim(),
          category_type: fd.get("category_type"),
          direction: fd.get("direction"),
          merchant: fd.get("merchant"),
          category: fd.get("category"),
          is_shared: fd.get("is_shared") === "on",
        },
      });
      closeModal();
      toast("Entry saved");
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
  const toggleApBtn = $("#btn-toggle-autopay");
  if (toggleApBtn) {
    toggleApBtn.onclick = () => {
      state.showScheduledAutopay = !state.showScheduledAutopay;
      renderBills();
    };
  }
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
           <label>Autopay Date (optional) <input name="autopay_date" type="date" /></label>
         </div>
         <div class="grid-2">
           <label>Account Last-4 / ID <input name="account_identifier" placeholder="4321" /></label>
           <label>Assigned Payer (gets daily alerts) <select name="assigned_to_user_id">${uOpts}</select></label>
         </div>
         <label>Visibility
           <select name="is_shared"><option value="1">Shared (Joint Bill)</option><option value="0">Private (Only me)</option></select>
         </label>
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
          autopay_date: fd.get("autopay_date") || "",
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
  const emailLogsSearch = $("#email-logs-search");
  const emailLogsUserEmail = $("#email-logs-user-email");
  const emailLogsStatus = $("#email-logs-status");
  const emailLogsMethod = $("#email-logs-method");
  const btnClearEmailLogs = $("#btn-clear-email-logs-filter");
  if (emailLogsSearch) {
    let emailLogTimer = null;
    emailLogsSearch.oninput = () => {
      clearTimeout(emailLogTimer);
      emailLogTimer = setTimeout(() => renderEmailLogs(), 200);
    };
  }
  if (emailLogsUserEmail) emailLogsUserEmail.onchange = () => renderEmailLogs();
  if (emailLogsStatus) emailLogsStatus.onchange = () => renderEmailLogs();
  if (emailLogsMethod) emailLogsMethod.onchange = () => renderEmailLogs();
  if (btnClearEmailLogs) {
    btnClearEmailLogs.onclick = () => {
      if (emailLogsSearch) emailLogsSearch.value = "";
      if (emailLogsUserEmail) emailLogsUserEmail.value = "";
      if (emailLogsStatus) emailLogsStatus.value = "";
      if (emailLogsMethod) emailLogsMethod.value = "";
      renderEmailLogs();
    };
  }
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
    const useDefault = fd.get("llm_default_extractor") === "on";
    const res = await api("/api/settings/llm", {
      method: "POST",
      body: {
        openrouter_model: String(fd.get("openrouter_model") || "").trim(),
        llm_default_extractor: useDefault,
      },
    });
    state.openrouterModel = res.openrouter_model;
    toast(`Model saved: ${res.openrouter_model} (${res.llm_default_extractor ? "LLM-first" : "regex-first"})`);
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
