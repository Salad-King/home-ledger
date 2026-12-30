/* HearthLedger SPA — zero-framework mobile-first PWA client */
const state = {
  user: null,
  users: [],
  accounts: [],
  currency: "INR",
  month: new Date().toISOString().slice(0, 7),
  txnScope: "all",
  txnAccountId: "",
  txnQuery: "",
  billStatus: "active",
  tab: "overview",
  openrouterConfigured: false,
  openrouterModel: "",
};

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

async function boot() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  $("#month-picker").value = state.month;
  wireEvents();
  await checkAuth();
}

async function checkAuth() {
  const st = await api("/api/auth/status");
  state.currency = st.default_currency || "INR";
  state.openrouterConfigured = !!st.openrouter_configured;
  state.openrouterModel = st.openrouter_model || "";

  if (st.authenticated && st.user) {
    state.user = st.user;
    $("#auth-view").classList.add("hidden");
    $("#app-shell").classList.remove("hidden");
    $("#user-pill").textContent = st.user.display_name || st.user.username;
    await loadCoreData();
    await loadTab(state.tab);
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

async function loadTab(tab) {
  state.tab = tab;
  $$(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  try {
    if (tab === "overview") await renderOverview();
    if (tab === "transactions") await renderTransactions();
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

  // Month-end reconciliation
  const contribHtml = (data.home.contributions || [])
    .map(
      (c) => `<div class="kv-row"><span>${esc(c.display_name)} covered from personal</span><strong>${money(c.paid_from_personal)}</strong></div>`
    )
    .join("");
  const jointRow = `<div class="kv-row"><span>Paid from Joint account</span><strong>${money(data.home.joint_spend)}</strong></div>`;
  let settleHtml = `<div class="settlement-highlight">All even on personal-covered home expenses.</div>`;
  if ((data.home.settlement || []).length > 0) {
    const s = data.home.settlement[0];
    settleHtml = `<div class="settlement-highlight">${esc(s.summary)} ${money(s.amount)} to balance personal-covered home spends.</div>`;
  }
  $("#settlement-box").innerHTML = jointRow + contribHtml + settleHtml;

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
      (a) => `
      <tr>
        <td><strong>${esc(a.name)}</strong><br><span class="muted small">${esc(a.institution || a.account_type)}${a.identifier ? ` · ••${esc(a.identifier)}` : ""}</span></td>
        <td><span class="pill ${a.owner_type === "joint" ? "pill-shared" : "pill-private"}">${a.owner_type === "joint" ? "Joint" : "Personal"}</span></td>
        <td class="num">${money(a.spends, a.currency)}</td>
        <td class="num">${money(a.investments, a.currency)}</td>
        <td class="num">${money(a.income, a.currency)}</td>
        <td class="num">${money(a.shared_home_spend, a.currency)}</td>
      </tr>`
    )
    .join("");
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
  const qs = new URLSearchParams({ scope: state.txnScope, month: state.month });
  if (state.txnAccountId) qs.set("account_id", state.txnAccountId);
  if (state.txnQuery) qs.set("q", state.txnQuery);
  const res = await api(`/api/transactions?${qs.toString()}`);
  const items = res.transactions || [];
  const box = $("#txn-list");
  if (!items.length) {
    box.innerHTML = `<div class="card center muted">No transactions found for this filter.</div>`;
    return;
  }
  box.innerHTML = items
    .map((t) => {
      const isJoint = t.account_owner_type === "joint";
      const scopePill = isJoint
        ? `<span class="pill pill-shared">Joint · Shared</span>`
        : t.is_shared
        ? `<span class="pill pill-shared">Home (${Number(t.home_share_pct)}%)</span>`
        : `<span class="pill pill-private">Private</span>`;
      const cardLabel = `${esc(t.account_name)}${t.account_identifier ? ` ••${esc(t.account_identifier)}` : ""}`;
      const cardPill = `<span class="pill pill-private">${t.account_type === "credit_card" ? "Card" : "Acct"}: ${cardLabel}</span>`;
      const typePill =
        t.category_type === "investment"
          ? `<span class="pill pill-inv">Investment</span>`
          : t.category_type === "self_transfer"
          ? `<span class="pill pill-private">Transfer</span>`
          : "";
      const amtClass = t.direction === "credit" ? "credit" : t.category_type === "investment" ? "investment" : "";
      const sign = t.direction === "credit" ? "+" : "−";
      const shareBtn = t.can_toggle_share
        ? t.is_shared
          ? `<button class="btn btn-ghost btn-sm" data-unshare="${t.id}">Make Private</button>`
          : `<button class="btn btn-primary btn-sm" data-share="${t.id}">Mark as Home</button>`
        : "";
      return `
      <div class="txn-item">
        <div class="txn-main">
          <div class="txn-title">${esc(t.merchant)} ${scopePill} ${cardPill} ${typePill}</div>
          <div class="txn-meta">${esc(t.txn_date)} · ${cardLabel} · ${esc(t.category)}${t.description && t.description !== t.merchant ? ` · ${esc(t.description)}` : ""}</div>
        </div>
        <div class="txn-right">
          <div class="txn-amt ${amtClass}">${sign}${money(t.amount, t.currency)}</div>
          ${shareBtn}
        </div>
      </div>`;
    })
    .join("");

  $$("[data-share]", box).forEach((btn) => {
    btn.onclick = () => openShareModal(Number(btn.dataset.share));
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

function openShareModal(txnId) {
  const defMode = state.user?.default_split_mode || "joint_covered";
  openModal(
    "Mark as Home Expense",
    `<p class="muted small">Makes this personal expense visible to your partner and includes it in the month-end home reconciliation.</p>
     <form id="share-form" class="form-stack">
       <label>Split Mode
         <select name="split_mode">
           <option value="joint_covered" ${defMode === "joint_covered" ? "selected" : ""}>100% Home Expense (joint covers it)</option>
           <option value="split_50_50" ${defMode === "split_50_50" ? "selected" : ""}>50/50 Split</option>
           <option value="custom" ${defMode === "custom" ? "selected" : ""}>Custom Home Share %</option>
         </select>
       </label>
       <label>Home Share % (100 = full amount counts as home)
         <input name="home_share_pct" type="number" min="1" max="100" value="100" />
       </label>
       <div class="row-actions">
         <button type="button" class="btn btn-ghost" onclick="closeModal()">Cancel</button>
         <button type="submit" class="btn btn-primary">Share to Home</button>
       </div>
     </form>`
  );
  $("#share-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api(`/api/transactions/${txnId}/share`, {
      method: "POST",
      body: {
        is_shared: true,
        split_mode: fd.get("split_mode"),
        home_share_pct: Number(fd.get("home_share_pct") || 100),
      },
    });
    closeModal();
    toast("Marked as Home Expense");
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
  $("#alerts-list").innerHTML = alerts.length
    ? alerts
        .map(
          (a) => `
          <div class="alert-item ${a.is_read ? "" : "unread"}">
            <div>
              <div class="txn-title">${esc(a.title)} <span class="pill pill-private">${esc(a.delivery_status)}</span></div>
              <div class="txn-meta">${esc(a.message)}</div>
              <div class="txn-meta">${esc(a.alert_date)} · ${esc(a.created_at)}</div>
            </div>
          </div>`
        )
        .join("")
    : `<p class="muted small">No alerts for you yet.</p>`;
}

async function renderAccounts() {
  const data = await api(`/api/dashboard?month=${encodeURIComponent(state.month)}`);
  state.accounts = data.accounts || [];
  const userMap = Object.fromEntries(state.users.map((u) => [u.id, u.display_name || u.username]));
  $("#accounts-grid").innerHTML = state.accounts
    .map(
      (a) => {
        const ownerLabel = a.owner_type === "joint" ? "Joint" : (userMap[a.owner_user_id] || "Personal");
        return `
      <div class="acct-card">
        <div class="card-head" style="margin-bottom:6px">
          <h4>${esc(a.name)}</h4>
          <span class="pill ${a.owner_type === "joint" ? "pill-shared" : "pill-private"}">${esc(ownerLabel)}</span>
        </div>
        <div class="muted small">${esc(a.institution || a.account_type)} · ${esc(a.account_type)}${a.identifier ? ` · <strong>••${esc(a.identifier)}</strong>` : " · no last-4 set"}</div>
        <div style="margin-top:10px">
          <div class="kv-row"><span>Spends (${esc(state.month)})</span><strong>${money(a.spends, a.currency)}</strong></div>
          <div class="kv-row"><span>Investments</span><strong>${money(a.investments, a.currency)}</strong></div>
          <div class="kv-row"><span>Income</span><strong>${money(a.income, a.currency)}</strong></div>
        </div>
        <div style="margin-top:10px;display:flex;justify-content:flex-end">
          <button class="btn btn-ghost btn-sm" data-edit-acct="${a.id}">Edit Name / Owner / Last-4</button>
        </div>
      </div>`;
      }
    )
    .join("");
  $$("[data-edit-acct]").forEach((btn) => {
    btn.onclick = () => openEditAccountModal(Number(btn.dataset.editAcct));
  });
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
        apply_to_existing: fd.get("apply_to_existing") === "on",
      },
    });
    closeModal();
    toast("Account updated");
    await loadCoreData();
    await renderAccounts();
  };
}

async function renderSettings() {
  const [mbRes, logsRes, usersRes, rulesRes] = await Promise.all([
    api("/api/mailboxes"),
    api("/api/email-logs"),
    api("/api/users"),
    api("/api/regex-rules"),
  ]);
  state.users = usersRes.users || [];

  const me = state.users.find((u) => u.id === state.user?.id) || state.user;
  if (me) {
    const nf = $("#notif-form");
    nf.ntfy_topic.value = me.ntfy_topic || "";
    nf.telegram_chat_id.value = me.telegram_chat_id || "";
    nf.webhook_url.value = me.webhook_url || "";
    nf.default_split_mode.value = me.default_split_mode || "joint_covered";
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
              <div class="txn-title">${esc(m.label)} <span class="pill ${m.owner_type === "joint" ? "pill-shared" : "pill-private"}">${esc(m.owner_type)}</span></div>
              <div class="txn-meta">${esc(m.imap_user)} @ ${esc(m.imap_host)} · folder <code>${esc(m.folder)}</code> · last UID ${m.last_uid}${m.last_synced_at ? ` · synced ${esc(m.last_synced_at)}` : ""}</div>
              <div class="txn-meta">Filters: ${filtersDesc || '<span style="color:var(--warn)">none set — click Edit Filters</span>'}</div>
              ${m.last_error ? `<div class="small" style="color:var(--danger)">${esc(m.last_error)}</div>` : ""}
            </div>
            <div style="display:flex;gap:6px">
              <button class="btn btn-ghost btn-sm" data-edit-mb="${m.id}">Edit Filters</button>
              <button class="btn btn-danger btn-sm" data-del-mb="${m.id}">Remove</button>
            </div>
          </div>`;
          }
        )
        .join("")
    : `<p class="muted small">No IMAP mailboxes connected yet. Connect one below (Subject and/or Body filter required).</p>`;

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
           <p class="muted small" style="margin:0">Provide <strong>at least one</strong> of Subject filter or Body filter.</p>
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
        if (!sf && !bf) {
          toast("Enter at least one of Subject filter or Body filter");
          return;
        }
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

  $$("[data-del-mb]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/mailboxes/${btn.dataset.delMb}`, { method: "DELETE" });
      toast("Mailbox removed");
      await renderSettings();
    };
  });

  // Judge status & learned regex rules
  const judge = logsRes.judge || {};
  const badge = $("#judge-phase-badge");
  if (badge) {
    if (!judge.enabled) {
      badge.textContent = "Judge Disabled";
      badge.className = "pill pill-private";
    } else if (judge.phase === "week1_all") {
      badge.textContent = `Week 1: 100% Judging · Day ${judge.day_number}/7`;
      badge.className = "pill pill-warn";
    } else {
      badge.textContent = `Sampling: ${judge.judged_today}/${judge.daily_sample_limit} today`;
      badge.className = "pill pill-shared";
    }
  }
  const jsum = $("#judge-summary");
  if (jsum) {
    const acc = judge.accuracy_pct !== null && judge.accuracy_pct !== undefined ? `${judge.accuracy_pct}% accuracy` : "No judged emails yet";
    jsum.innerHTML =
      `Started <code>${esc(judge.started_at || "—")}</code> · ${acc} (${judge.pass_count || 0} pass / ${judge.fail_count || 0} fail) · ` +
      `${judge.active_rules_count || 0} active learned regex rule(s) · ${judge.judge_tokens || 0} judge tokens used. ` +
      `First 7 days audit every request; after Week 1, stops full judging and randomly audits up to <strong>${judge.daily_sample_limit ?? 10}/day</strong> using seed <code>${esc(judge.random_seed || "")}</code>.`;
  }
  const jf = $("#judge-form");
  if (jf) {
    jf.enabled.checked = judge.enabled !== false;
    jf.daily_sample_limit.value = judge.daily_sample_limit ?? 10;
    jf.random_seed.value = judge.random_seed || "";
  }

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
            <td>${r.judge_pass || 0} / ${r.judge_fail || 0}</td>
            <td><span class="pill ${r.enabled ? "pill-shared" : "pill-danger"}">${r.enabled ? "Active" : "Disabled"}</span></td>
            <td style="white-space:nowrap">
              <button class="btn btn-ghost btn-sm" data-toggle-rule="${r.id}">${r.enabled ? "Disable" : "Enable"}</button>
              <button class="btn btn-danger btn-sm" data-del-rule="${r.id}">Del</button>
            </td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="muted small center">No learned regex rules yet. When regex misses a finance email and OpenRouter parses it, a verified regex rule is saved here automatically.</td></tr>`;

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

  const st = logsRes.stats || {};
  $("#log-stats").textContent = `${st.total || 0} emails · ${st.learned_hits || 0} learned-regex hits · ${st.llm_calls || 0} LLM fallbacks (${st.llm_tokens || 0} + ${st.judge_tokens || 0} judge tokens)`;
  $("#email-logs-body").innerHTML = (logsRes.logs || [])
    .map(
      (l) => {
        const jCls = l.judge_verdict === "pass" ? "pill-shared" : l.judge_verdict === "fail" ? "pill-danger" : "pill-private";
        const parserText = l.matched_rule_id ? `${l.parse_method} #${l.matched_rule_id}` : (l.parse_method || "—");
        const detailBlock = `
          <details style="margin-top:4px">
            <summary class="small" style="cursor:pointer;color:var(--accent)">View email</summary>
            <div style="margin-top:6px">
              <div class="muted small"><strong>From:</strong> ${esc(l.sender || "—")} · <strong>Date:</strong> ${esc(l.received_at || l.created_at)}</div>
              ${l.judge_reason ? `<div class="muted small"><strong>Judge:</strong> ${esc(l.judge_reason)}</div>` : ""}
              ${l.detail ? `<div class="muted small"><strong>Detail:</strong> ${esc(l.detail)}</div>` : ""}
              <pre class="code-box" style="margin:6px 0 0;white-space:pre-wrap;max-height:220px;overflow:auto">${esc(l.body_preview || "(No body captured)")}</pre>
              ${l.parsed_json ? `<pre class="code-box" style="margin:6px 0 0;font-size:0.74rem">${esc(l.parsed_json)}</pre>` : ""}
            </div>
          </details>`;
        return `
      <tr>
        <td><strong>${esc(l.subject || "(no subject)")}</strong>${detailBlock}</td>
        <td><span class="pill ${l.status === "failed" ? "pill-danger" : l.status.startsWith("parsed") ? "pill-shared" : "pill-private"}">${esc(l.status)}</span></td>
        <td>${esc(parserText)}</td>
        <td><span class="pill ${jCls}">${esc(l.judge_verdict || "—")}</span></td>
        <td>${(l.llm_tokens || 0) + (l.judge_tokens || 0)}</td>
      </tr>`;
      }
    )
    .join("");

  $("#users-list").innerHTML = state.users
    .map(
      (u) => `<div class="kv-row"><span><strong>${esc(u.display_name)}</strong> (<code>${esc(u.username)}</code>)</span><span class="muted small">${esc(u.email || u.role)}</span></div>`
    )
    .join("");
}

function wireEvents() {
  $$(".tab-btn").forEach((b) => {
    b.onclick = () => loadTab(b.dataset.tab);
  });
  $("#month-picker").onchange = (e) => {
    state.month = e.target.value || state.month;
    loadTab(state.tab);
  };
  $("#btn-logout").onclick = async () => {
    await api("/api/auth/logout", { method: "POST" });
    state.user = null;
    await checkAuth();
  };
  $("#btn-sync-top").onclick = async () => {
    const res = await api("/api/sync", { method: "POST", body: {} });
    toast(`Synced ${(res.results || []).length} mailbox(es)`);
    loadTab(state.tab);
  };
  $("#btn-sync-now").onclick = async () => {
    const res = await api("/api/sync", { method: "POST", body: {} });
    toast(`Synced ${(res.results || []).length} mailbox(es)`);
    await renderSettings();
  };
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
  let searchTimer = null;
  $("#txn-account-filter").onchange = (e) => {
    state.txnAccountId = e.target.value || "";
    renderTransactions();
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
               <option value="investment">Investment / SIP</option>
               <option value="income">Income</option>
               <option value="self_transfer">Self Transfer</option>
               <option value="bill_payment">Bill Payment</option>
             </select>
           </label>
           <label>Direction
             <select name="direction"><option value="debit">Debit</option><option value="credit">Credit</option></select>
           </label>
         </div>
         <div class="grid-2">
           <label>Merchant <input name="merchant" required placeholder="Blinkit" /></label>
           <label>Category <input name="category" value="Groceries" /></label>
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
    $("#add-txn-form").onsubmit = async (e) => {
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
  $$(".bill-filter").forEach((b) => {
    b.onclick = () => {
      state.billStatus = b.dataset.billStatus;
      $$(".bill-filter").forEach((x) => x.classList.toggle("active", x === b));
      renderBills();
    };
  });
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
    if (!String(payload.subject_filter || "").trim() && !String(payload.body_filter || "").trim()) {
      toast("Provide at least one of Subject filter or Body filter");
      return;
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
  $("#judge-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api("/api/judge/settings", {
      method: "POST",
      body: {
        enabled: fd.get("enabled") === "on",
        daily_sample_limit: Number(fd.get("daily_sample_limit") ?? 10),
        random_seed: String(fd.get("random_seed") || "").trim(),
      },
    });
    toast("Judge settings saved");
    await renderSettings();
  };
  $("#btn-reset-judge-week1").onclick = async () => {
    await api("/api/judge/settings", { method: "POST", body: { reset_start_date: true } });
    toast("Week 1 restarted (100% judging for next 7 days)");
    await renderSettings();
  };
  $("#batch-preview-form").onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const sf = String(fd.get("subject_filter") || "").trim();
    const bf = String(fd.get("body_filter") || "").trim();
    if (!sf && !bf) {
      toast("Provide at least one of Subject filter or Body filter");
      return;
    }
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
          run_judge: fd.get("run_judge") === "on",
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
            const jBadge = p.judge
              ? `<span class="pill ${p.judge.verdict === "pass" ? "pill-shared" : p.judge.verdict === "fail" ? "pill-danger" : "pill-private"}">Judge: ${esc(p.judge.verdict)}</span>`
              : "";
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
                  ${jBadge}
                  <button type="button" class="btn btn-primary btn-sm" data-ingest-preview="${idx}">Ingest This</button>
                </div>
              </div>
              <details open>
                <summary class="small" style="cursor:pointer;color:var(--accent)">Email contents being parsed</summary>
                <pre class="code-box" style="margin:6px 0;white-space:pre-wrap;max-height:200px;overflow:auto">${esc(it.body_preview || "(empty)")}</pre>
              </details>
              <pre class="code-box" style="margin:6px 0 0;font-size:0.76rem">${esc(JSON.stringify({ kind: p.kind, parse_method: p.parse_method, transaction: p.transaction, bill: p.bill, judge: p.judge, reason: p.reason }, null, 2))}</pre>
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
    await api("/api/profile/notifications", { method: "POST", body: Object.fromEntries(fd.entries()) });
    toast("Alert settings saved");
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
          run_judge: fd.get("run_judge") === "on" ? true : undefined,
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
