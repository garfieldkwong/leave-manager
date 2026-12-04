// Personal Leave Manager Web App Frontend

const state = {
  currentTab: "dashboard",
  year: new Date().getFullYear(),
  settings: {},
  templateDefaults: {
    email_subject_template: "{employee_name} {leave_type_code}",
    email_body_template: "{leave_dates_lines}",
  },
  dashboard: null,
  leaves: [],
  selectedLeaveIds: new Set(),
  holidays: [],
  lastCalc: null,
  lastSyncPlan: null,
  previewEditedManually: false,
};

const LEAVE_META = {
  annual: { code: "AL", label: "年假", icon: "🏖️", badgeClass: "badge-annual", hasQuota: true },
  sick: { code: "SL", label: "病假", icon: "🩺", badgeClass: "badge-sick", hasQuota: true },
  special: { code: "SPL", label: "特別假", icon: "✨", badgeClass: "badge-special", hasQuota: false },
};

const SESSION_TEXT = {
  full: "全日",
  am: "上午 AM",
  pm: "下午 PM",
};

// ---------------- API Helper ----------------

async function api(url, options = {}) {
  const opts = {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  };
  if (opts.body && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatNum(n) {
  const v = Number(n || 0);
  return Number.isInteger(v) ? String(v) : v.toFixed(1).replace(/\.0$/, "");
}

function formatDateRange(lv) {
  if (lv.start_date === lv.end_date) {
    return `${lv.start_date} (${SESSION_TEXT[lv.start_session] || lv.start_session})`;
  }
  return `${lv.start_date} (${SESSION_TEXT[lv.start_session] || "全日"}) → ${lv.end_date} (${SESSION_TEXT[lv.end_session] || "全日"})`;
}

function toast(message, type = "info", duration = 3600) {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, duration);
}

// ---------------- Tabs & Year ----------------

function initYearSelectors() {
  const current = new Date().getFullYear();
  const years = [current - 1, current, current + 1, current + 2];
  const globalSel = document.getElementById("globalYear");
  const filterSel = document.getElementById("filterYear");

  globalSel.innerHTML = years
    .map((y) => `<option value="${y}" ${y === state.year ? "selected" : ""}>${y}</option>`)
    .join("");

  filterSel.innerHTML =
    `<option value="">全部年份</option>` +
    years.map((y) => `<option value="${y}" ${y === state.year ? "selected" : ""}>${y} 年</option>`).join("");

  globalSel.addEventListener("change", async () => {
    state.year = Number(globalSel.value);
    filterSel.value = String(state.year);
    await refreshAllForYear();
  });
}

function switchTab(tabName) {
  state.currentTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
  if (tabName === "dashboard") loadDashboard();
  if (tabName === "apply") recalculateApply();
  if (tabName === "records") loadRecords();
  if (tabName === "sync") {
    const raw = document.getElementById("syncQueryText")?.value || "";
    if (raw.trim()) previewQuerySync();
  }
  if (tabName === "settings") loadSettingsTab();
}
window.switchTab = switchTab;

function quickApply(leaveType) {
  switchTab("apply");
  selectLeaveType(leaveType);
}
window.quickApply = quickApply;

function viewRecordsByType(leaveType) {
  document.getElementById("filterYear").value = String(state.year);
  document.getElementById("filterType").value = leaveType;
  switchTab("records");
}
window.viewRecordsByType = viewRecordsByType;

// ---------------- Dashboard ----------------

async function loadDashboard() {
  document.getElementById("dashYearTitle").textContent = state.year;
  const data = await api(`/api/dashboard?year=${state.year}`);
  state.dashboard = data;
  renderTopbarAnnualBalance(data);
  renderBalanceCards(data.balances, data);
  renderUpcoming(data.upcoming);
  renderOutlookStatus();
}

function renderTopbarAnnualBalance(dashboard) {
  const pill = document.getElementById("topbarAnnualBalance");
  if (!pill || !dashboard?.balances?.annual) return;
  const al = dashboard.balances.annual;
  pill.classList.remove("low", "negative");
  if (al.remaining < 0) {
    pill.classList.add("negative");
  } else if (al.remaining <= 2) {
    pill.classList.add("low");
  }
  pill.innerHTML = `🏖️ ${dashboard.year} 年假餘額：<strong>${formatNum(al.remaining)} / ${formatNum(al.total_quota)} 天</strong>`;
}

function renderBalanceCards(balances, dashboard = null) {
  const container = document.getElementById("balanceCards");
  const order = ["annual", "sick", "special"];
  const cycleStart = dashboard?.cycle_start || `${state.year}-01-01`;
  const cycleEnd = dashboard?.cycle_end || `${state.year}-12-31`;

  container.innerHTML = order
    .map((key) => {
      const b = balances[key];
      const meta = LEAVE_META[key];

      if (!b.has_quota) {
        return `
          <div class="balance-card type-${key}">
            <div class="balance-top">
              <div>
                <div class="balance-title">${meta.icon} ${escapeHtml(b.label)} (${meta.code})</div>
                <div class="balance-en">${escapeHtml(b.en)}</div>
              </div>
              <div class="balance-actions">
                <button class="btn btn-ghost btn-sm" onclick="viewRecordsByType('${key}')">查看記錄</button>
                <button class="btn btn-secondary btn-sm" onclick="quickApply('${key}')">申請</button>
              </div>
            </div>
            <div class="balance-big">
              <span class="num">${formatNum(b.used_total)}</span>
              <span class="unit">天已記錄</span>
            </div>
            <div class="balance-cycle-note">
              <span>純記錄制（無額度 / Balance 上限）</span>
            </div>
            <div class="balance-metrics two-col">
              <div>
                <span>${state.year} 年已請天數</span>
                <strong>${formatNum(b.used_total)} 天</strong>
              </div>
              <div>
                <span>記錄筆數</span>
                <strong>${b.active_requests} 筆</strong>
              </div>
            </div>
          </div>
        `;
      }

      const total = Math.max(b.total_quota, 0);
      const usedPct = total > 0 ? Math.min(100, (b.used_total / total) * 100) : 0;
      const numClass = b.remaining < 0 ? "negative" : b.remaining <= 2 ? "low" : "";
      const carryBadge =
        b.carry_over !== 0
          ? `<span>基本 ${formatNum(b.entitlement)} ${b.carry_over > 0 ? "+" : ""}${formatNum(b.carry_over)} 調整</span>`
          : "";
      const cycleLine =
        key === "annual"
          ? `<div class="balance-cycle-note"><span>週期：${cycleStart} ～ ${cycleEnd}（每年 1/1 重置）</span>${carryBadge}</div>`
          : carryBadge
          ? `<div class="balance-cycle-note">${carryBadge}</div>`
          : "";

      return `
        <div class="balance-card type-${key}">
          <div class="balance-top">
            <div>
              <div class="balance-title">${meta.icon} ${escapeHtml(b.label)} (${meta.code})</div>
              <div class="balance-en">${escapeHtml(b.en)}</div>
            </div>
            <div class="balance-actions">
              <button class="btn btn-ghost btn-sm" onclick="openAdjustQuotaModal('${key}')" title="調整 ${state.year} 年度${escapeHtml(b.label)}額度">調整</button>
              <button class="btn btn-secondary btn-sm" onclick="quickApply('${key}')">申請</button>
            </div>
          </div>
          <div class="balance-big">
            <span class="num ${numClass}">${formatNum(b.remaining)}</span>
            <span class="unit">天剩餘可用</span>
          </div>
          ${cycleLine}
          <div class="progress-track" title="已使用 ${formatNum(b.used_total)} 天 / 總額度 ${formatNum(b.total_quota)} 天">
            <div class="progress-approved" style="width:${usedPct}%"></div>
          </div>
          <div class="balance-metrics">
            <div>
              <span>年度總額</span>
              <strong>${formatNum(b.total_quota)} 天</strong>
            </div>
            <div>
              <span>已使用</span>
              <strong>${formatNum(b.used_total)} 天</strong>
            </div>
            <div>
              <span>申請筆數</span>
              <strong>${b.active_requests} 筆</strong>
            </div>
          </div>
        </div>
      `;
    })
    .join("");
}

function openAdjustQuotaModal(leaveType) {
  const b = state.dashboard?.balances?.[leaveType];
  if (!b) return;
  const meta = LEAVE_META[leaveType] || { code: leaveType, label: leaveType, icon: "" };
  const isAnnual = leaveType === "annual";
  const defaultAnnual = state.dashboard?.default_annual_entitlement ?? 20;

  const bodyHtml = `
    <div class="form-stack">
      ${
        isAnnual
          ? `<div class="banner banner-info" style="margin-bottom:0">年假重置週期為每年 <strong>1 月 1 日</strong>（${state.year}-01-01 ～ ${state.year}-12-31），目前新年度預設為 <strong>${formatNum(defaultAnnual)} 天</strong>。</div>`
          : ""
      }
      <div class="form-row-2">
        <div class="form-group">
          <label for="adjQuotaEntitlement">${state.year} 年度額度 (天)</label>
          <input type="number" step="0.5" min="0" id="adjQuotaEntitlement" value="${b.entitlement}" />
        </div>
        <div class="form-group">
          <label for="adjQuotaCarryOver">結轉 / 增減調整 (天)</label>
          <input type="number" step="0.5" id="adjQuotaCarryOver" value="${b.carry_over}" />
        </div>
      </div>
      <div class="form-group">
        <label for="adjQuotaNote">備註（選填）</label>
        <input type="text" id="adjQuotaNote" value="${escapeHtml(b.note || "")}" placeholder="例如：去年結轉 / 年資加假" />
      </div>
      ${
        isAnnual
          ? `<label class="sync-mode-option" style="margin-top:4px">
               <input type="checkbox" id="adjUpdateAnnualDefault" style="width:auto;margin-top:3px" />
               <div>
                 <strong>同時更新每年 1/1 重置的預設年假天數</strong>
                 <p class="form-hint">勾選後，未來尚未建立的新年度（如 ${state.year + 1} 年）會自動以上方「年度額度」作為預設年假天數。</p>
               </div>
             </label>`
          : ""
      }
    </div>
  `;
  const footerHtml = `
    <button class="btn btn-secondary" onclick="closeModal()">取消</button>
    <button class="btn btn-primary" onclick="saveQuickQuota('${leaveType}')">儲存調整</button>
  `;
  openModal(`調整 ${state.year} 年 ${meta.icon} ${meta.label} (${meta.code}) 額度`, bodyHtml, footerHtml);
}
window.openAdjustQuotaModal = openAdjustQuotaModal;

async function saveQuickQuota(leaveType) {
  const entitlement = Number(document.getElementById("adjQuotaEntitlement").value || 0);
  const carry_over = Number(document.getElementById("adjQuotaCarryOver").value || 0);
  const note = document.getElementById("adjQuotaNote").value.trim();
  const updateDefaultEl = document.getElementById("adjUpdateAnnualDefault");
  const updateDefault = Boolean(updateDefaultEl && updateDefaultEl.checked);

  const payload = {
    year: state.year,
    quotas: {
      [leaveType]: { entitlement, carry_over, note },
    },
  };
  if (leaveType === "annual" && updateDefault) {
    payload.default_annual_entitlement = entitlement;
  }

  try {
    await api("/api/quotas", { method: "PUT", body: payload });
    toast(`✅ 已更新 ${state.year} 年假期額度！`, "success");
    closeModal();
    await Promise.all([loadDashboard(), loadQuotas(), loadSettings()]);
    if (state.currentTab === "apply") {
      await recalculateApply();
    }
  } catch (err) {
    toast(`儲存失敗：${err.message}`, "error");
  }
}
window.saveQuickQuota = saveQuickQuota;

function renderUpcoming(list) {
  const el = document.getElementById("upcomingList");
  if (!list || list.length === 0) {
    el.innerHTML = `<div class="empty-state">目前沒有即將到來的已排定假期。</div>`;
    return;
  }
  el.innerHTML = list
    .map((lv) => {
      const meta = LEAVE_META[lv.leave_type] || { code: lv.leave_type, label: lv.leave_type, badgeClass: "" };
      const subtype = lv.leave_type === "special" && lv.special_subtype ? ` (${escapeHtml(lv.special_subtype)})` : "";
      return `
        <div class="upcoming-item">
          <div>
            <div>
              <span class="badge ${meta.badgeClass}">${meta.label} (${meta.code})${subtype}</span>
              <strong>${formatNum(lv.days)} 天</strong>
            </div>
            <div class="muted" style="margin-top:4px">${escapeHtml(formatDateRange(lv))}</div>
            ${lv.reason ? `<div class="muted" style="font-size:0.82rem">${escapeHtml(lv.reason)}</div>` : ""}
          </div>
          <button class="btn btn-danger btn-sm" onclick="deleteLeave(${lv.id})" title="取消並刪除此請假">刪除</button>
        </div>
      `;
    })
    .join("");
}

function renderOutlookStatus() {
  const s = state.settings;
  const hasCompany = Boolean((s.company_email || "").trim());
  const hasSmtp = Boolean((s.smtp_host || "").trim() && (s.smtp_username || "").trim() && s.smtp_password_set);
  const banner = document.getElementById("setupBanner");
  document.getElementById("bannerHrEmail").textContent = s.hr_holiday_email || "holiday@company.com";
  banner.classList.toggle("hidden", hasCompany && hasSmtp);

  const box = document.getElementById("outlookStatusBox");
  box.innerHTML = `
    <div class="flow-step">
      <div class="flow-badge">1</div>
      <div>
        <strong>本機 Web App SMTP 寄件</strong><br />
        <span class="muted">${hasSmtp ? `已設定 (${escapeHtml(s.smtp_username)} @ ${escapeHtml(s.smtp_host)})` : "尚未完成 SMTP 帳號/密碼設定"}</span>
      </div>
    </div>
    <div class="flow-step">
      <div class="flow-badge">2</div>
      <div>
        <strong>發送觸發郵件至你的公司信箱</strong><br />
        <span class="muted">${hasCompany ? escapeHtml(s.company_email) : "尚未設定公司 Email"}${s.trigger_tag ? ` · 關鍵字 <code>${escapeHtml(s.trigger_tag)}</code>` : ""}</span>
      </div>
    </div>
    <div class="flow-step">
      <div class="flow-badge">3</div>
      <div>
        <strong>Outlook 規則 / Power Automate 自動轉發</strong><br />
        <span class="muted">收到關鍵字郵件後自動轉寄給 <code>${escapeHtml(s.hr_holiday_email || "holiday@company.com")}</code></span>
      </div>
    </div>
  `;
}

// ---------------- Apply Leave ----------------

function initApplyForm() {
  const today = new Date().toISOString().slice(0, 10);
  document.getElementById("applyStartDate").value = today;
  document.getElementById("applyEndDate").value = today;

  document.querySelectorAll("#leaveTypePills .pill").forEach((btn) => {
    btn.addEventListener("click", () => selectLeaveType(btn.dataset.type));
  });

  const startInput = document.getElementById("applyStartDate");
  const endInput = document.getElementById("applyEndDate");

  startInput.addEventListener("change", () => {
    if (endInput.value < startInput.value) {
      endInput.value = startInput.value;
    }
    toggleSessionControls();
    recalculateApply();
  });

  endInput.addEventListener("change", () => {
    toggleSessionControls();
    recalculateApply();
  });

  [
    "applySameDaySession",
    "applyStartSession",
    "applyEndSession",
    "applySpecialSubtype",
    "applyReason",
  ].forEach((id) => {
    document.getElementById(id).addEventListener("input", recalculateApply);
    document.getElementById(id).addEventListener("change", recalculateApply);
  });

  ["previewSubject", "previewBody"].forEach((id) => {
    document.getElementById(id).addEventListener("input", () => {
      state.previewEditedManually = true;
    });
  });

  document.getElementById("btnResetPreview").addEventListener("click", () => {
    state.previewEditedManually = false;
    recalculateApply();
  });

  document.getElementById("btnCopyEmail").addEventListener("click", async () => {
    const subj = document.getElementById("previewSubject").value;
    const body = document.getElementById("previewBody").value;
    try {
      await navigator.clipboard.writeText(`Subject: ${subj}\n\n${body}`);
      toast("已複製郵件主旨與內文到剪貼簿", "success");
    } catch {
      toast("無法自動複製，請手動選取內容", "warn");
    }
  });

  document.getElementById("btnSubmitAndSend").addEventListener("click", () => submitLeave(true));
  document.getElementById("btnSubmitOnly").addEventListener("click", () => submitLeave(false));
}

function selectLeaveType(type) {
  document.getElementById("applyLeaveType").value = type;
  document.querySelectorAll("#leaveTypePills .pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.type === type);
  });
  document.getElementById("specialSubtypeWrap").classList.toggle("hidden", type !== "special");
  state.previewEditedManually = false;
  recalculateApply();
}

function toggleSessionControls() {
  const s = document.getElementById("applyStartDate").value;
  const e = document.getElementById("applyEndDate").value;
  const sameDay = s && e && s === e;
  document.getElementById("sameDaySessionWrap").classList.toggle("hidden", !sameDay);
  document.getElementById("multiDaySessionWrap").classList.toggle("hidden", sameDay);
}

function getApplyPayload() {
  const start_date = document.getElementById("applyStartDate").value;
  const end_date = document.getElementById("applyEndDate").value;
  const sameDay = start_date === end_date;
  const start_session = sameDay
    ? document.getElementById("applySameDaySession").value
    : document.getElementById("applyStartSession").value;
  const end_session = sameDay
    ? start_session
    : document.getElementById("applyEndSession").value;

  return {
    leave_type: document.getElementById("applyLeaveType").value,
    special_subtype: document.getElementById("applySpecialSubtype").value.trim(),
    start_date,
    end_date,
    start_session,
    end_session,
    reason: document.getElementById("applyReason").value.trim(),
    status: "approved",
  };
}

async function recalculateApply() {
  const payload = getApplyPayload();
  if (!payload.start_date || !payload.end_date) return;

  try {
    const calc = await api("/api/calculate", { method: "POST", body: payload });
    state.lastCalc = calc;

    document.getElementById("calcDaysValue").textContent = `${formatNum(calc.days)} 天`;

    const balRow = document.getElementById("calcBalanceRow");
    if (calc.has_quota === false) {
      balRow.className = "calc-sub";
      balRow.textContent = `純記錄制（無額度限制）：今年已記錄 ${formatNum(calc.current_used)} 天 → 本次申請後累計 ${formatNum(calc.used_after)} 天`;
    } else if (calc.current_remaining !== undefined) {
      const warn = calc.remaining_after < 0;
      balRow.className = `calc-sub ${warn ? "warn" : ""}`;
      balRow.textContent = warn
        ? `⚠️ 餘額不足！目前剩餘 ${formatNum(calc.current_remaining)} 天，申請後將為 ${formatNum(calc.remaining_after)} 天`
        : `目前剩餘 ${formatNum(calc.current_remaining)} 天 → 申請後預估剩餘 ${formatNum(calc.remaining_after)} 天`;
    } else {
      balRow.textContent = "";
    }

    const excl = document.getElementById("calcExcludedRow");
    const chips = [];
    if (calc.weekend_dates.length > 0) {
      chips.push(`<span class="tag-chip">自動排除週末 ${calc.weekend_dates.length} 天</span>`);
    }
    calc.holiday_dates.forEach((h) => {
      chips.push(`<span class="tag-chip holiday">排除公眾假期：${escapeHtml(h.date)} ${escapeHtml(h.name)}</span>`);
    });
    if (calc.days === 0) {
      chips.push(`<span class="tag-chip" style="background:#fee2e2;color:#991b1b">所選日期全為非工作日，無法提交</span>`);
    }
    excl.innerHTML = chips.join("");

    if (calc.email_preview) {
      document.getElementById("previewTo").textContent = calc.email_preview.to || "（尚未設定公司信箱）";
      document.getElementById("previewHrTarget").textContent = calc.email_preview.hr_target || "holiday@company.com";
      document.getElementById("previewTriggerTag").textContent = calc.email_preview.trigger_tag || "（未設定）";
      if (!state.previewEditedManually) {
        document.getElementById("previewSubject").value = calc.email_preview.subject;
        document.getElementById("previewBody").value = calc.email_preview.body;
      }
    }
  } catch (err) {
    document.getElementById("calcDaysValue").textContent = "—";
    const balRow = document.getElementById("calcBalanceRow");
    balRow.className = "calc-sub warn";
    balRow.textContent = err.message;
  }
}

async function submitLeave(sendEmail) {
  const payload = getApplyPayload();
  if (!state.lastCalc || state.lastCalc.days <= 0) {
    toast("請選擇至少包含 0.5 個工作日的請假日期", "error");
    return;
  }

  payload.send_email = sendEmail;
  payload.custom_subject = document.getElementById("previewSubject").value.trim();
  payload.custom_body = document.getElementById("previewBody").value;

  const btnSend = document.getElementById("btnSubmitAndSend");
  const btnOnly = document.getElementById("btnSubmitOnly");
  btnSend.disabled = true;
  btnOnly.disabled = true;

  try {
    await api("/api/leaves", { method: "POST", body: payload });
    if (sendEmail) {
      toast("✅ 郵件已寄出，請假申請已成功記錄並更新餘額！", "success", 4500);
    } else {
      toast("✅ 請假記錄已儲存！", "success");
    }

    // Reset form reason & manual preview flag
    document.getElementById("applyReason").value = "";
    document.getElementById("applySpecialSubtype").value = "";
    state.previewEditedManually = false;

    const reqYear = Number(payload.start_date.slice(0, 4));
    if (reqYear && reqYear !== state.year) {
      state.year = reqYear;
      document.getElementById("globalYear").value = String(reqYear);
    }
    await loadDashboard();
    switchTab("records");
  } catch (err) {
    toast(`提交失敗：${err.message}`, "error");
  } finally {
    btnSend.disabled = false;
    btnOnly.disabled = false;
  }
}

// ---------------- Records ----------------

function initRecordsTab() {
  ["filterYear", "filterType"].forEach((id) => {
    document.getElementById(id).addEventListener("change", loadRecords);
  });
  let timer;
  document.getElementById("filterSearch").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(loadRecords, 220);
  });

  document.getElementById("selectAllRecords").addEventListener("change", (e) => {
    const checked = e.target.checked;
    state.selectedLeaveIds.clear();
    if (checked) {
      state.leaves.forEach((lv) => state.selectedLeaveIds.add(lv.id));
    }
    document.querySelectorAll(".record-row-check").forEach((cb) => {
      cb.checked = checked;
    });
    updateBatchDeleteButton();
  });

  document.getElementById("btnBatchDelete").addEventListener("click", batchDeleteSelectedLeaves);

  document.getElementById("btnExportCsv").addEventListener("click", () => {
    const y = document.getElementById("filterYear").value;
    window.location.href = y ? `/api/export/csv?year=${encodeURIComponent(y)}` : "/api/export/csv";
  });
  document.getElementById("btnExportBackup").addEventListener("click", () => {
    window.location.href = "/api/export/backup";
  });
}

function updateBatchDeleteButton() {
  const btn = document.getElementById("btnBatchDelete");
  const cnt = state.selectedLeaveIds.size;
  document.getElementById("selectedCount").textContent = String(cnt);
  btn.classList.toggle("hidden", cnt === 0);

  const selectAll = document.getElementById("selectAllRecords");
  if (selectAll) {
    selectAll.checked = state.leaves.length > 0 && cnt === state.leaves.length;
    selectAll.indeterminate = cnt > 0 && cnt < state.leaves.length;
  }
}

function toggleRecordSelection(id, checked) {
  if (checked) {
    state.selectedLeaveIds.add(id);
  } else {
    state.selectedLeaveIds.delete(id);
  }
  updateBatchDeleteButton();
}
window.toggleRecordSelection = toggleRecordSelection;

async function batchDeleteSelectedLeaves() {
  const ids = [...state.selectedLeaveIds];
  if (!ids.length) return;
  if (!confirm(`確定要刪除已勾選的 ${ids.length} 筆請假記錄嗎？刪除後對應天數將自動回復到餘額。`)) return;
  try {
    const res = await api("/api/leaves/batch-delete", { method: "POST", body: { ids } });
    state.selectedLeaveIds.clear();
    toast(`✅ 已刪除 ${res.deleted} 筆請假記錄`, "success");
    await Promise.all([loadRecords(), loadDashboard()]);
  } catch (err) {
    toast(`批次刪除失敗：${err.message}`, "error");
  }
}

async function loadRecords() {
  const params = new URLSearchParams();
  const y = document.getElementById("filterYear").value;
  const lt = document.getElementById("filterType").value;
  const q = document.getElementById("filterSearch").value.trim();

  if (y) params.set("year", y);
  if (lt) params.set("leave_type", lt);
  if (q) params.set("search", q);

  const data = await api(`/api/leaves?${params.toString()}`);
  state.leaves = data.leaves || [];
  const validIds = new Set(state.leaves.map((lv) => lv.id));
  state.selectedLeaveIds.forEach((id) => {
    if (!validIds.has(id)) state.selectedLeaveIds.delete(id);
  });
  renderRecordsTable(state.leaves);
  updateBatchDeleteButton();
}

function renderRecordsTable(leaves) {
  const tbody = document.getElementById("recordsTbody");
  const empty = document.getElementById("recordsEmpty");

  if (!leaves.length) {
    tbody.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  tbody.innerHTML = leaves
    .map((lv) => {
      const meta = LEAVE_META[lv.leave_type] || { code: lv.leave_type, label: lv.leave_type, badgeClass: "" };
      const subtype = lv.leave_type === "special" && lv.special_subtype ? `<div class="muted" style="font-size:0.78rem">${escapeHtml(lv.special_subtype)}</div>` : "";
      let emailBadge = `<span class="badge badge-unsent">手動／匯入</span>`;
      if (lv.email_sent) {
        emailBadge = `<span class="badge badge-sent" title="寄出時間：${escapeHtml(lv.email_sent_at || "")}">已寄出郵件</span>`;
      } else if (lv.email_error) {
        emailBadge = `<span class="badge badge-error" title="${escapeHtml(lv.email_error)}">寄送失敗</span>`;
      }
      const checked = state.selectedLeaveIds.has(lv.id) ? "checked" : "";

      return `
        <tr>
          <td class="col-check">
            <input type="checkbox" class="record-row-check" ${checked} onchange="toggleRecordSelection(${lv.id}, this.checked)" aria-label="選取記錄 #${lv.id}" />
          </td>
          <td>
            <strong>${escapeHtml(lv.start_date)}</strong>${lv.end_date !== lv.start_date ? ` → <strong>${escapeHtml(lv.end_date)}</strong>` : ""}
            <div class="muted" style="font-size:0.78rem">${escapeHtml(formatDateRange(lv))}</div>
          </td>
          <td>
            <span class="badge ${meta.badgeClass}">${meta.label} (${meta.code})</span>
            ${subtype}
          </td>
          <td><strong>${formatNum(lv.days)}</strong> 天</td>
          <td style="max-width:240px">${escapeHtml(lv.reason || "—")}</td>
          <td>${emailBadge}</td>
          <td class="text-right">
            <div class="row-actions">
              <button class="btn btn-secondary btn-sm" onclick="openEmailModal(${lv.id})" title="查看或重寄郵件">✉️</button>
              <a class="btn btn-secondary btn-sm" href="/api/leaves/${lv.id}/eml" title="下載 .eml 檔（可直接用 Outlook 開啟）">.eml</a>
              <button class="btn btn-secondary btn-sm" onclick="openEditModal(${lv.id})" title="編輯">編輯</button>
              <button class="btn btn-danger btn-sm" onclick="deleteLeave(${lv.id})" title="刪除">刪除</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

async function deleteLeave(id) {
  if (!confirm("確定要刪除這筆請假記錄嗎？刪除後對應天數將回復到餘額。")) return;
  try {
    await api(`/api/leaves/${id}`, { method: "DELETE" });
    state.selectedLeaveIds.delete(id);
    closeModal();
    toast("已刪除請假記錄", "success");
    await Promise.all([loadRecords(), loadDashboard()]);
  } catch (err) {
    toast(`刪除失敗：${err.message}`, "error");
  }
}
window.deleteLeave = deleteLeave;

// ---------------- Modals ----------------

function openModal(title, bodyHtml, footerHtml) {
  document.getElementById("modalTitle").textContent = title;
  document.getElementById("modalBody").innerHTML = bodyHtml;
  document.getElementById("modalFooter").innerHTML = footerHtml;
  document.getElementById("modalBackdrop").classList.remove("hidden");
}

function closeModal() {
  document.getElementById("modalBackdrop").classList.add("hidden");
}
window.closeModal = closeModal;

function openEmailModal(leaveId) {
  const lv = state.leaves.find((x) => x.id === leaveId);
  if (!lv) return;

  const statusLine = lv.email_sent
    ? `<div class="banner banner-info" style="margin-bottom:12px">已於 ${escapeHtml(lv.email_sent_at || "")} 寄出觸發信至 <strong>${escapeHtml(state.settings.company_email || "公司信箱")}</strong>。</div>`
    : lv.email_error
    ? `<div class="banner" style="background:#fef2f2;border:1px solid #fecaca;color:#991b1b;margin-bottom:12px">上次寄送失敗：${escapeHtml(lv.email_error)}</div>`
    : `<div class="banner banner-info" style="margin-bottom:12px">此筆記錄尚未透過 SMTP 寄出觸發郵件。</div>`;

  const bodyHtml = `
    ${statusLine}
    <div class="form-stack">
      <div class="form-group">
        <label for="modalEmailSubject">郵件主旨</label>
        <input type="text" id="modalEmailSubject" value="${escapeHtml(lv.email_subject || "")}" />
      </div>
      <div class="form-group">
        <label for="modalEmailBody">郵件內文</label>
        <textarea id="modalEmailBody" rows="11" class="mono-textarea">${escapeHtml(lv.email_body || "")}</textarea>
      </div>
    </div>
  `;
  const footerHtml = `
    <a class="btn btn-secondary" href="/api/leaves/${lv.id}/eml">⬇️ 下載 .eml</a>
    <button class="btn btn-secondary" onclick="closeModal()">關閉</button>
    <button class="btn btn-primary" id="btnResendNow" onclick="resendLeaveEmail(${lv.id})">✉️ 立即寄出觸發郵件</button>
  `;
  openModal(`請假郵件內容 (#${lv.id})`, bodyHtml, footerHtml);
}
window.openEmailModal = openEmailModal;

async function resendLeaveEmail(leaveId) {
  const btn = document.getElementById("btnResendNow");
  btn.disabled = true;
  try {
    await api(`/api/leaves/${leaveId}/send-email`, {
      method: "POST",
      body: {
        subject: document.getElementById("modalEmailSubject").value.trim(),
        body: document.getElementById("modalEmailBody").value,
      },
    });
    toast("✅ 觸發郵件已寄出！", "success");
    closeModal();
    await loadRecords();
  } catch (err) {
    toast(`寄信失敗：${err.message}`, "error", 5000);
    await loadRecords();
  } finally {
    btn.disabled = false;
  }
}
window.resendLeaveEmail = resendLeaveEmail;

function openEditModal(leaveId) {
  const lv = state.leaves.find((x) => x.id === leaveId);
  if (!lv) return;

  const bodyHtml = `
    <div class="form-stack">
      <div class="form-row-2">
        <div class="form-group">
          <label for="editLeaveType">假別</label>
          <select id="editLeaveType">
            <option value="annual" ${lv.leave_type === "annual" ? "selected" : ""}>年假</option>
            <option value="sick" ${lv.leave_type === "sick" ? "selected" : ""}>病假</option>
            <option value="special" ${lv.leave_type === "special" ? "selected" : ""}>特別假</option>
          </select>
        </div>
        <div class="form-group">
          <label for="editSpecialSubtype">特別假類型</label>
          <input type="text" id="editSpecialSubtype" value="${escapeHtml(lv.special_subtype || "")}" />
        </div>
      </div>
      <div class="form-row-2">
        <div class="form-group">
          <label for="editStartDate">開始日期</label>
          <input type="date" id="editStartDate" value="${escapeHtml(lv.start_date)}" />
        </div>
        <div class="form-group">
          <label for="editEndDate">結束日期</label>
          <input type="date" id="editEndDate" value="${escapeHtml(lv.end_date)}" />
        </div>
      </div>
      <div class="form-row-2">
        <div class="form-group">
          <label for="editStartSession">開始時段</label>
          <select id="editStartSession">
            <option value="full" ${lv.start_session === "full" ? "selected" : ""}>全日</option>
            <option value="am" ${lv.start_session === "am" ? "selected" : ""}>上午 AM</option>
            <option value="pm" ${lv.start_session === "pm" ? "selected" : ""}>下午 PM</option>
          </select>
        </div>
        <div class="form-group">
          <label for="editEndSession">結束時段</label>
          <select id="editEndSession">
            <option value="full" ${lv.end_session === "full" ? "selected" : ""}>全日</option>
            <option value="am" ${lv.end_session === "am" ? "selected" : ""}>上午 AM</option>
            <option value="pm" ${lv.end_session === "pm" ? "selected" : ""}>下午 PM</option>
          </select>
        </div>
      </div>
      <div class="form-group">
        <label for="editReason">原因 / 備註</label>
        <textarea id="editReason" rows="3">${escapeHtml(lv.reason || "")}</textarea>
      </div>
    </div>
  `;
  const footerHtml = `
    <button class="btn btn-danger footer-spacer" onclick="deleteLeave(${lv.id})">🗑️ 刪除記錄</button>
    <button class="btn btn-secondary" onclick="closeModal()">取消</button>
    <button class="btn btn-primary" onclick="saveEditLeave(${lv.id})">儲存變更</button>
  `;
  openModal(`編輯請假記錄 (#${lv.id})`, bodyHtml, footerHtml);
}
window.openEditModal = openEditModal;

async function saveEditLeave(leaveId) {
  try {
    await api(`/api/leaves/${leaveId}`, {
      method: "PUT",
      body: {
        leave_type: document.getElementById("editLeaveType").value,
        special_subtype: document.getElementById("editSpecialSubtype").value.trim(),
        start_date: document.getElementById("editStartDate").value,
        end_date: document.getElementById("editEndDate").value,
        start_session: document.getElementById("editStartSession").value,
        end_session: document.getElementById("editEndSession").value,
        reason: document.getElementById("editReason").value.trim(),
      },
    });
    toast("記錄已更新，天數與餘額已自動重算", "success");
    closeModal();
    await Promise.all([loadRecords(), loadDashboard()]);
  } catch (err) {
    toast(`更新失敗：${err.message}`, "error");
  }
}
window.saveEditLeave = saveEditLeave;

// ---------------- Sync From Company Query ----------------

function initSyncTab() {
  const textarea = document.getElementById("syncQueryText");
  let debounceTimer;

  textarea.addEventListener("input", () => {
    clearTimeout(debounceTimer);
    if (!textarea.value.trim()) {
      resetSyncPreview();
      return;
    }
    debounceTimer = setTimeout(previewQuerySync, 300);
  });

  document.querySelectorAll('input[name="syncMode"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      if (textarea.value.trim()) {
        previewQuerySync();
      }
    });
  });

  document.getElementById("btnSyncPreview").addEventListener("click", previewQuerySync);
  document.getElementById("btnSyncApply").addEventListener("click", applyQuerySyncAction);

  document.getElementById("btnSyncClear").addEventListener("click", () => {
    textarea.value = "";
    resetSyncPreview();
  });

  document.getElementById("btnSyncSample").addEventListener("click", () => {
    const user = (state.settings.employee_name || "").trim() || "Alex";
    const y = state.year;
    textarea.value = [
      `User: ${user}`,
      "",
      `Month: ${y}-01 to ${y}-12`,
      "",
      "AL Quantity: 2.5 Day(s)",
      "SL Quantity: 1 Day(s)",
      "SPL Quantity: 0 Day(s)",
      "",
      "Leave Details:",
      `${y}-01-02 ${user} AL`,
      `${y}-02-09 ${user} AL`,
      `${y}-02-13 ${user} AL AM`,
      `${y}-03-10 ${user} SL`,
    ].join("\n");
    previewQuerySync();
  });
}

function getSelectedSyncMode() {
  const checked = document.querySelector('input[name="syncMode"]:checked');
  return checked ? checked.value : "merge";
}

function resetSyncPreview() {
  state.lastSyncPlan = null;
  document.getElementById("syncPreviewEmpty").classList.remove("hidden");
  document.getElementById("syncPreviewError").classList.add("hidden");
  document.getElementById("syncPreviewContent").classList.add("hidden");
  document.getElementById("btnSyncApply").disabled = true;
  const badge = document.getElementById("syncStatusBadge");
  badge.className = "badge badge-unsent";
  badge.textContent = "等待貼上內容";
}

async function previewQuerySync() {
  const text = document.getElementById("syncQueryText").value;
  const mode = getSelectedSyncMode();
  if (!text.trim()) {
    resetSyncPreview();
    return;
  }

  const badge = document.getElementById("syncStatusBadge");
  badge.className = "badge badge-unsent";
  badge.textContent = "解析中...";

  try {
    const plan = await api("/api/import/query/preview", {
      method: "POST",
      body: { text, mode },
    });
    state.lastSyncPlan = plan;
    renderSyncPreview(plan);
  } catch (err) {
    state.lastSyncPlan = null;
    document.getElementById("syncPreviewEmpty").classList.add("hidden");
    document.getElementById("syncPreviewContent").classList.add("hidden");
    const errBox = document.getElementById("syncPreviewError");
    errBox.textContent = `解析失敗：${err.message}`;
    errBox.classList.remove("hidden");
    document.getElementById("btnSyncApply").disabled = true;
    badge.className = "badge badge-error";
    badge.textContent = "格式錯誤";
  }
}

function renderSyncPreview(plan) {
  document.getElementById("syncPreviewEmpty").classList.add("hidden");
  document.getElementById("syncPreviewError").classList.add("hidden");
  document.getElementById("syncPreviewContent").classList.remove("hidden");

  const s = plan.summary;
  const hasChanges = s.to_insert > 0 || (plan.mode === "replace_range" && s.to_remove > 0);

  const badge = document.getElementById("syncStatusBadge");
  if (hasChanges) {
    badge.className = "badge badge-insert";
    badge.textContent = `解析 ${s.total_parsed} 筆 · 待套用變更`;
  } else {
    badge.className = "badge badge-sent";
    badge.textContent = `解析 ${s.total_parsed} 筆 · 已同步`;
  }

  document.getElementById("btnSyncApply").disabled = !hasChanges;

  const rangeText = plan.month_from
    ? `${plan.month_from} 至 ${plan.month_to}（${plan.range_start} ~ ${plan.range_end}）`
    : plan.range_start
    ? `${plan.range_start} ~ ${plan.range_end}（由明細推算）`
    : "（未指定範圍）";

  document.getElementById("syncMetaBar").innerHTML = `
    <div><span class="meta-label">使用者：</span><strong>${escapeHtml(plan.user || "（未標註）")}</strong></div>
    <div><span class="meta-label">查詢範圍：</span><span>${escapeHtml(rangeText)}</span></div>
  `;

  const qtyOrder = ["annual", "sick", "special"];
  document.getElementById("syncQtyGrid").innerHTML = qtyOrder
    .map((lt) => {
      const qc = plan.quantity_checks[lt];
      const meta = LEAVE_META[lt];
      const repText = qc.reported !== null && qc.reported !== undefined ? `${formatNum(qc.reported)} 天` : "—";
      const calcText = `${formatNum(qc.calculated)} 天`;
      const statusHtml =
        qc.reported === null || qc.reported === undefined
          ? `<span class="badge badge-unsent">未列摘要</span>`
          : qc.matches
          ? `<span class="badge badge-sent">✓ 一致</span>`
          : `<span class="badge badge-warn">⚠️ 差異</span>`;

      return `
        <div class="sync-qty-card ${qc.matches ? "" : "mismatch"}">
          <div class="sync-qty-head">
            <span>${meta.icon} ${qc.code} ${escapeHtml(qc.label)}</span>
            ${statusHtml}
          </div>
          <div class="sync-qty-vals">
            摘要：<strong>${repText}</strong><br />
            明細：<strong>${calcText}</strong>
          </div>
        </div>
      `;
    })
    .join("");

  const chips = [
    `<span class="badge badge-insert">＋ 新增 ${s.to_insert} 筆</span>`,
    `<span class="badge badge-unsent">＝ 已存在 ${s.unchanged} 筆</span>`,
  ];
  if (plan.mode === "replace_range") {
    chips.push(`<span class="badge ${s.to_remove > 0 ? "badge-error" : "badge-unsent"}">✕ 將移除 ${s.to_remove} 筆</span>`);
  } else if (s.local_only > 0) {
    chips.push(`<span class="badge badge-warn">本機額外記錄 ${s.local_only} 筆（保留）</span>`);
  }
  if (s.conflicts > 0) {
    chips.push(`<span class="badge badge-warn">⚠️ 重疊/時段不符 ${s.conflicts} 筆</span>`);
  }
  document.getElementById("syncDiffSummary").innerHTML = chips.join("");

  const warnBox = document.getElementById("syncWarningsBox");
  const warningItems = [...(plan.warnings || [])];
  if (plan.unparsed_lines && plan.unparsed_lines.length > 0) {
    plan.unparsed_lines.forEach((u) => {
      warningItems.push(`第 ${u.line} 行（${u.reason}）：${u.text}`);
    });
  }
  if (warningItems.length > 0) {
    warnBox.innerHTML = `
      <strong>注意事項：</strong>
      <ul>${warningItems.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ul>
    `;
    warnBox.classList.remove("hidden");
  } else {
    warnBox.classList.add("hidden");
  }

  const tbody = document.getElementById("syncPreviewTbody");
  if (!plan.entries.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-state" style="padding:18px">查詢報表中沒有請假明細（0 筆）。</td></tr>`;
  } else {
    tbody.innerHTML = plan.entries
      .map((entry) => {
        const meta = LEAVE_META[entry.leave_type] || { code: entry.leave_type_code, label: entry.leave_type, badgeClass: "" };
        let actionBadge = `<span class="badge badge-insert">＋ 新增記錄</span>`;
        if (entry.action === "unchanged") {
          actionBadge = `<span class="badge badge-unsent">＝ 已存在 #${entry.matched_leave_id}</span>`;
        } else if (entry.action === "conflict") {
          actionBadge = `<span class="badge badge-warn" title="${escapeHtml(entry.note || "")}">⚠️ ${escapeHtml(entry.note || "重疊略過")}</span>`;
        }
        return `
          <tr>
            <td><strong>${escapeHtml(entry.date)}</strong></td>
            <td><span class="badge ${meta.badgeClass}">${escapeHtml(entry.leave_type_code)} ${escapeHtml(meta.label)}</span></td>
            <td>${escapeHtml(SESSION_TEXT[entry.session] || entry.session)}</td>
            <td><strong>${formatNum(entry.days)}</strong> 天</td>
            <td>${actionBadge}</td>
          </tr>
        `;
      })
      .join("");
  }

  const extraBox = document.getElementById("syncExtraRecords");
  if (plan.mode === "replace_range" && plan.to_remove.length > 0) {
    extraBox.className = "sync-extra-box danger";
    extraBox.innerHTML = `
      <strong>以下 ${plan.to_remove.length} 筆查詢範圍內的本機記錄未出現在公司報表中，套用後將會移除：</strong>
      <ul>
        ${plan.to_remove
          .map((lv) => {
            const meta = LEAVE_META[lv.leave_type] || { code: lv.leave_type, label: lv.leave_type };
            return `<li>#${lv.id} · ${escapeHtml(formatDateRange(lv))} · ${meta.code} (${formatNum(lv.days)} 天)${lv.reason ? ` · ${escapeHtml(lv.reason)}` : ""}</li>`;
          })
          .join("")}
      </ul>
    `;
  } else if (plan.mode === "merge" && plan.local_only.length > 0) {
    extraBox.className = "sync-extra-box";
    extraBox.innerHTML = `
      <strong>本機在該查詢範圍內另有 ${plan.local_only.length} 筆記錄未出現在報表中（合併模式將保留不動）：</strong>
      <ul>
        ${plan.local_only
          .map((lv) => {
            const meta = LEAVE_META[lv.leave_type] || { code: lv.leave_type, label: lv.leave_type };
            return `<li>#${lv.id} · ${escapeHtml(formatDateRange(lv))} · ${meta.code} (${formatNum(lv.days)} 天)${lv.reason ? ` · ${escapeHtml(lv.reason)}` : ""}</li>`;
          })
          .join("")}
      </ul>
    `;
  } else {
    extraBox.className = "sync-extra-box hidden";
    extraBox.innerHTML = "";
  }
}

async function applyQuerySyncAction() {
  const text = document.getElementById("syncQueryText").value;
  const mode = getSelectedSyncMode();
  if (!text.trim() || !state.lastSyncPlan) return;

  if (mode === "replace_range" && state.lastSyncPlan.summary.to_remove > 0) {
    const cnt = state.lastSyncPlan.summary.to_remove;
    if (!confirm(`「完全同步」將會移除查詢範圍內未列於公司報表的 ${cnt} 筆本機記錄。確定要繼續嗎？`)) {
      return;
    }
  }

  const btn = document.getElementById("btnSyncApply");
  btn.disabled = true;
  try {
    const res = await api("/api/import/query/apply", {
      method: "POST",
      body: { text, mode },
    });
    const a = res.applied;
    const parts = [];
    if (a.inserted > 0) parts.push(`新增 ${a.inserted} 筆`);
    if (a.removed > 0) parts.push(`移除 ${a.removed} 筆`);
    if (a.unchanged > 0) parts.push(`已存在略過 ${a.unchanged} 筆`);
    toast(`✅ 公司查詢同步完成：${parts.join("、") || "無變更"}`, "success", 5000);

    if (res.years_affected && res.years_affected.length === 1) {
      const y = res.years_affected[0];
      const globalSel = document.getElementById("globalYear");
      if ([...globalSel.options].some((o) => Number(o.value) === y)) {
        state.year = y;
        globalSel.value = String(y);
        document.getElementById("filterYear").value = String(y);
      }
    }

    await refreshAllForYear();
    await previewQuerySync();
  } catch (err) {
    toast(`同步失敗：${err.message}`, "error", 5000);
    btn.disabled = false;
  }
}

// ---------------- Settings & Outlook Guide ----------------

function initSettingsTab() {
  document.getElementById("btnSaveQuotas").addEventListener("click", saveQuotas);
  document.getElementById("btnSaveProfileSettings").addEventListener("click", saveSettings);
  document.getElementById("btnSaveSmtpSettings").addEventListener("click", saveSettings);
  document.getElementById("btnResetDefaultTemplate").addEventListener("click", () => {
    document.getElementById("setSubjectTpl").value = state.templateDefaults.email_subject_template;
    document.getElementById("setBodyTpl").value = state.templateDefaults.email_body_template;
    toast("已套用預設範本，請按「儲存設定」生效", "info");
  });

  document.getElementById("setSmtpSecurity").addEventListener("change", (e) => {
    const portInput = document.getElementById("setSmtpPort");
    if (e.target.value === "ssl" && portInput.value === "587") {
      portInput.value = "465";
    } else if (e.target.value === "starttls" && portInput.value === "465") {
      portInput.value = "587";
    }
  });

  document.getElementById("holidayForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const date = document.getElementById("newHolidayDate").value;
    const name = document.getElementById("newHolidayName").value.trim();
    if (!date || !name) return;
    try {
      await api("/api/holidays", { method: "POST", body: { date, name } });
      document.getElementById("newHolidayName").value = "";
      toast("已新增公眾假期", "success");
      await loadHolidays();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btnTestEmailSafe").addEventListener("click", () => sendTestEmail(false));
  document.getElementById("btnTestEmailTrigger").addEventListener("click", () => sendTestEmail(true));

  document.getElementById("btnBackupJson2").addEventListener("click", () => {
    window.location.href = "/api/export/backup";
  });

  document.getElementById("importBackupFile").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const json = JSON.parse(text);
      const res = await api("/api/import/backup", { method: "POST", body: json });
      toast(
        `匯入完成：額度 ${res.imported.quotas} 筆、假期 ${res.imported.holidays} 筆、請假記錄 ${res.imported.leave_requests} 筆`,
        "success",
        5000
      );
      await refreshAllForYear();
    } catch (err) {
      toast(`匯入失敗：${err.message}`, "error");
    } finally {
      e.target.value = "";
    }
  });
}

async function loadSettings() {
  const data = await api("/api/settings");
  state.settings = data.settings || {};
  if (data.defaults) {
    state.templateDefaults = data.defaults;
  }
  populateSettingsForm();
  renderOutlookGuide();
  renderOutlookStatus();
}

async function loadSettingsTab() {
  await Promise.all([loadSettings(), loadQuotas(), loadHolidays()]);
}

function populateSettingsForm() {
  const s = state.settings;
  document.getElementById("setEmployeeName").value = s.employee_name || "";
  document.getElementById("setEmployeeId").value = s.employee_id || "";
  document.getElementById("setDepartment").value = s.department || "";
  document.getElementById("setCompanyEmail").value = s.company_email || "";
  document.getElementById("setHrEmail").value = s.hr_holiday_email || "holiday@company.com";
  document.getElementById("setTriggerTag").value = s.trigger_tag ?? "";
  document.getElementById("setManagerEmail").value = s.manager_email || "";
  document.getElementById("setSubjectTpl").value = s.email_subject_template || "";
  document.getElementById("setBodyTpl").value = s.email_body_template || "";

  document.getElementById("setSmtpHost").value = s.smtp_host || "smtp.gmail.com";
  document.getElementById("setSmtpPort").value = s.smtp_port || "587";
  document.getElementById("setSmtpSecurity").value = s.smtp_security || "starttls";
  document.getElementById("setSmtpUser").value = s.smtp_username || "";
  document.getElementById("setSmtpPass").value = "";
  document.getElementById("setSmtpFrom").value = s.smtp_from_email || "";
  document.getElementById("setSmtpFromName").value = s.smtp_from_name || "Leave Manager";
  document.getElementById("smtpPassStatus").textContent = s.smtp_password_set
    ? "✓ 已儲存密碼（如不需更改可留空）"
    : "尚未設定密碼";
}

function readSettingsForm() {
  return {
    employee_name: document.getElementById("setEmployeeName").value.trim(),
    employee_id: document.getElementById("setEmployeeId").value.trim(),
    department: document.getElementById("setDepartment").value.trim(),
    company_email: document.getElementById("setCompanyEmail").value.trim(),
    hr_holiday_email: document.getElementById("setHrEmail").value.trim(),
    trigger_tag: document.getElementById("setTriggerTag").value.trim(),
    manager_email: document.getElementById("setManagerEmail").value.trim(),
    email_subject_template: document.getElementById("setSubjectTpl").value,
    email_body_template: document.getElementById("setBodyTpl").value,
    smtp_host: document.getElementById("setSmtpHost").value.trim(),
    smtp_port: document.getElementById("setSmtpPort").value.trim() || "587",
    smtp_security: document.getElementById("setSmtpSecurity").value,
    smtp_username: document.getElementById("setSmtpUser").value.trim(),
    smtp_password: document.getElementById("setSmtpPass").value,
    smtp_from_email: document.getElementById("setSmtpFrom").value.trim(),
    smtp_from_name: document.getElementById("setSmtpFromName").value.trim(),
  };
}

async function saveSettings() {
  try {
    const res = await api("/api/settings", { method: "PUT", body: readSettingsForm() });
    state.settings = res.settings;
    populateSettingsForm();
    renderOutlookGuide();
    renderOutlookStatus();
    toast("✅ 設定已儲存！", "success");
  } catch (err) {
    toast(`儲存失敗：${err.message}`, "error");
  }
}

function applySmtpPreset(provider) {
  if (provider === "gmail") {
    document.getElementById("setSmtpHost").value = "smtp.gmail.com";
    document.getElementById("setSmtpPort").value = "587";
    document.getElementById("setSmtpSecurity").value = "starttls";
    toast("已套用 Gmail SMTP（請使用 Google 帳戶的 16 位應用程式密碼 App Password）", "info", 4500);
  } else if (provider === "outlook") {
    document.getElementById("setSmtpHost").value = "smtp-mail.outlook.com";
    document.getElementById("setSmtpPort").value = "587";
    document.getElementById("setSmtpSecurity").value = "starttls";
    toast("已套用 Outlook.com SMTP", "info");
  }
}
window.applySmtpPreset = applySmtpPreset;

async function sendTestEmail(includeTriggerTag) {
  if (includeTriggerTag) {
    const hr = document.getElementById("setHrEmail").value.trim() || "holiday@company.com";
    if (!confirm(`這封測試信會包含觸發關鍵字！如果你的 Outlook 規則已經啟用，它會自動轉發到 ${hr}。確定要發送嗎？`)) {
      return;
    }
  }
  const btn = document.getElementById(includeTriggerTag ? "btnTestEmailTrigger" : "btnTestEmailSafe");
  btn.disabled = true;
  try {
    const payload = { ...readSettingsForm(), include_trigger_tag: includeTriggerTag };
    const res = await api("/api/settings/test-email", { method: "POST", body: payload });
    toast(`✅ ${res.message}`, "success", 4500);
  } catch (err) {
    toast(`測試寄信失敗：${err.message}`, "error", 6000);
  } finally {
    btn.disabled = false;
  }
}

async function loadQuotas() {
  document.getElementById("quotaYearLabel").textContent = state.year;
  const data = await api(`/api/quotas?year=${state.year}`);
  const q = data.quotas;
  if (data.default_annual_entitlement !== undefined) {
    document.getElementById("qDefaultAnnualEnt").value = data.default_annual_entitlement;
  }
  document.getElementById("qAnnualEnt").value = q.annual.entitlement;
  document.getElementById("qAnnualCarry").value = q.annual.carry_over;
  document.getElementById("qAnnualNote").value = q.annual.note || "";

  document.getElementById("qSickEnt").value = q.sick.entitlement;
  document.getElementById("qSickCarry").value = q.sick.carry_over;
  document.getElementById("qSickNote").value = q.sick.note || "";
}

async function saveQuotas() {
  try {
    await api("/api/quotas", {
      method: "PUT",
      body: {
        year: state.year,
        default_annual_entitlement: Number(document.getElementById("qDefaultAnnualEnt").value || 0),
        quotas: {
          annual: {
            entitlement: Number(document.getElementById("qAnnualEnt").value || 0),
            carry_over: Number(document.getElementById("qAnnualCarry").value || 0),
            note: document.getElementById("qAnnualNote").value.trim(),
          },
          sick: {
            entitlement: Number(document.getElementById("qSickEnt").value || 0),
            carry_over: Number(document.getElementById("qSickCarry").value || 0),
            note: document.getElementById("qSickNote").value.trim(),
          },
        },
      },
    });
    toast(`✅ 已儲存 ${state.year} 年度假期額度！`, "success");
    await loadDashboard();
  } catch (err) {
    toast(`儲存失敗：${err.message}`, "error");
  }
}

async function loadHolidays() {
  const data = await api(`/api/holidays?year=${state.year}`);
  state.holidays = data.holidays || [];
  const list = document.getElementById("holidayList");
  if (!state.holidays.length) {
    list.innerHTML = `<div class="empty-state" style="padding:18px">尚無 ${state.year} 年公眾假期，可點上方按鈕一鍵匯入或手動新增。</div>`;
    return;
  }
  list.innerHTML = state.holidays
    .map(
      (h) => `
      <div class="holiday-item">
        <div><strong>${escapeHtml(h.date)}</strong> · ${escapeHtml(h.name)}</div>
        <button class="btn-icon" onclick="deleteHoliday('${escapeHtml(h.date)}')" title="刪除">✕</button>
      </div>
    `
    )
    .join("");
}

async function importHolidayPreset(presetKey) {
  try {
    const res = await api("/api/holidays/import-preset", {
      method: "POST",
      body: { preset: presetKey },
    });
    toast(`已匯入 ${res.imported} 筆公眾假期 (${presetKey})`, "success");
    await loadHolidays();
  } catch (err) {
    toast(err.message, "error");
  }
}
window.importHolidayPreset = importHolidayPreset;

async function deleteHoliday(dateStr) {
  try {
    await api(`/api/holidays/${encodeURIComponent(dateStr)}`, { method: "DELETE" });
    toast("已移除該公眾假期", "success");
    await loadHolidays();
  } catch (err) {
    toast(err.message, "error");
  }
}
window.deleteHoliday = deleteHoliday;

function renderOutlookGuide() {
  const s = state.settings;
  const sender = escapeHtml(s.smtp_from_email || s.smtp_username || "你的個人寄件信箱");
  const tag = escapeHtml(s.trigger_tag || "[LEAVE-AUTO]");
  const hr = escapeHtml(s.hr_holiday_email || "holiday@company.com");
  const cc = (s.manager_email || "").trim();

  document.getElementById("outlookGuideContent").innerHTML = `
    <div class="guide-card">
      <h4>方案 A：Outlook 收件匣規則 (Inbox Rule) — 最快 30 秒設定</h4>
      <p class="muted">適合所有 Outlook 桌面版與網頁版 (OWA)，完全不需額外工具。</p>
      <ol>
        <li>打開公司 Outlook → <strong>設定 (齒輪) → 郵件 → 規則 (Rules) → 新增規則</strong>。</li>
        <li>規則名稱填入：<code>自動轉發請假申請</code>。</li>
        <li><strong>條件 1（防誤觸必加）</strong>：寄件者 (From) 為 <code>${sender}</code>。</li>
        <li><strong>條件 2</strong>：主旨包含 (Subject includes) <code>${tag}</code>。</li>
        <li><strong>動作</strong>：選擇「轉寄給 (Forward to)」並填入 <code>${hr}</code>${cc ? `（亦可加選「轉寄給」<code>${escapeHtml(cc)}</code>）` : ""}。</li>
        <li>可加選第二個動作：「移至資料夾 → 請假備份」，保持收件匣整潔，按儲存即完成！</li>
      </ol>
      <div class="guide-tip">
        💡 <strong>安全提示：</strong>務必同時勾選「指定寄件者 + 主旨關鍵字」，避免其他外部郵件誤觸轉發。
      </div>
    </div>

    <div class="guide-card">
      <h4>方案 B：Microsoft Power Automate — 推薦（無 FW: 前綴，乾淨寄出）</h4>
      <p class="muted">若公司有 Microsoft 365 Power Automate，能直接以你的公司信箱發出一封乾淨的新信給 HR。</p>
      <ol>
        <li>登入 <strong>make.powerautomate.com</strong>（使用公司帳號）→ 建立 <strong>Automated cloud flow</strong>。</li>
        <li>觸發器選擇 <strong>Office 365 Outlook - When a new email arrives (V3)</strong>：
          <ul>
            <li>From：<code>${sender}</code></li>
            <li>Subject Filter：<code>${tag}</code></li>
          </ul>
        </li>
        <li>新增動作 <strong>Office 365 Outlook - Send an email (V2)</strong>：
          <ul>
            <li>To：<code>${hr}</code>${cc ? `<br />CC：<code>${escapeHtml(cc)}</code>` : ""}</li>
            <li>Subject：用表達式自動移除觸發標籤 <code>trim(replace(triggerOutputs()?['body/subject'], '${tag}', ''))</code></li>
            <li>Body：選取動態內容 <code>Body</code></li>
          </ul>
        </li>
        <li>儲存流程後，用上方「🧪 安全測試寄信」確認 SMTP 正常，再用「🚀 實測觸發寄信」驗證即可！</li>
      </ol>
      <div class="guide-tip">
        💡 HR 收到的信會完全像你親自從公司 Outlook 寄出的正式請假信，不會看到 <code>FW:</code> 或外部寄件者資訊。
      </div>
    </div>
  `;
}

// ---------------- Bootstrap ----------------

async function refreshAllForYear() {
  await Promise.all([loadDashboard(), loadRecords(), loadQuotas(), loadHolidays()]);
}

document.addEventListener("DOMContentLoaded", async () => {
  initYearSelectors();
  initApplyForm();
  initRecordsTab();
  initSyncTab();
  initSettingsTab();

  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("modalCloseBtn").addEventListener("click", closeModal);
  document.getElementById("modalBackdrop").addEventListener("click", (e) => {
    if (e.target.id === "modalBackdrop") closeModal();
  });

  try {
    await loadSettings();
    await refreshAllForYear();
    toggleSessionControls();
    await recalculateApply();
  } catch (err) {
    toast(`初始化載入失敗：${err.message}`, "error", 6000);
  }
});
