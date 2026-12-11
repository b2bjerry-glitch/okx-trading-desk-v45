(function () {
  "use strict";

  const SYMBOLS = ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"];
  const SETUPS = [
    "SETUP_A_PULLBACK",
    "SETUP_B1_WITH_BIAS",
    "SETUP_B2_COUNTER_BIAS",
  ];
  const STEP_LABELS = [
    "第 1 步：自上而下看盘",
    "第 2 步：四层开单理由门禁",
    "第 3 步：下单点与张数算仓",
    "第 4 步：执行确认与速抄护航",
  ];

  const state = {
    status: null,
    config: null,
    tab: "workflow",
    obsSub: "obs",
    viewStep: 1,
    maxStep: 1,
    workflow: null,
    dailyWatch: null,
    market: null,
    sizing: null,
    previewTimer: null,
    clockTimer: null,
    statusTimer: null,
    lockoutTimer: null,
    positionPollTimer: null,
    auditResult: null,
    positions: [],
    trades: [],
    observations: [],
    watchLogs: [],
    analytics: null,
    tradeFilter: {
      symbol: "",
      setup_type: "",
      direction: "",
      session_tag: "",
      compliance_status: "",
    },
    obsFilter: { symbol: "", status: "" },
    step1: blankStep1(),
    step2: blankStep2(),
    step3: blankStep3(),
  };

  function blankStep1() {
    const today = shanghaiDate();
    return {
      symbol: "BTC-USDT-SWAP",
      trade_date: today,
      pre_market_equity: null,
      macro_event_flag: 0,
      macro_event_note: "",
      d1_key_levels: "",
      h4_cycle: "TRADING_RANGE",
      h4_bias: "NEUTRAL",
      poc_price: null,
      hvn_levels: "",
      lvn_levels: "",
      in_watch_zone: 0,
      h1_gap_status: "",
      oi_trend: "",
      cvd_status: "",
      last_price: null,
      funding_rate: null,
      open_interest: null,
      ct_val: null,
      watch_note: "",
    };
  }

  function blankStep2() {
    return {
      setup_type: "SETUP_A_PULLBACK",
      direction: "LONG",
      gate_checks: {},
      clx_bonus: 0,
      strong_trend_relax_rr: 0,
      violation_override: false,
      violation_reason: "",
    };
  }

  function blankStep3() {
    return {
      order_type: "STOP_BREAKOUT",
      sl_anchor_type: "SIGNAL_BAR",
      risk_mode: "PERCENT",
      risk_value: null,
      entry_price: null,
      sl_price: null,
      tp_price: null,
      use_live_spec: true,
    };
  }

  function shanghaiDate() {
    return new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date());
  }

  function shanghaiNowText(iso) {
    const d = iso ? new Date(iso) : new Date();
    return new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(d);
  }

  function $(id) {
    return document.getElementById(id);
  }

  function toast(message, type) {
    const root = $("toast-root");
    const el = document.createElement("div");
    el.className = "toast " + (type === "err" ? "err" : "ok");
    el.textContent = message;
    root.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function api(path, options) {
    const opts = options || {};
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const ct = res.headers.get("content-type") || "";
    let data = null;
    if (ct.includes("application/json")) {
      data = await res.json();
    } else if (ct.includes("text/")) {
      data = await res.text();
    } else {
      data = await res.blob();
    }
    if (!res.ok) {
      let detail = "请求失败";
      if (data && typeof data === "object") {
        detail = data.detail || data.message || JSON.stringify(data);
        if (Array.isArray(detail)) {
          detail = detail
            .map((x) => (typeof x === "object" ? x.msg || JSON.stringify(x) : String(x)))
            .join("；");
        }
      } else if (typeof data === "string") {
        detail = data;
      }
      const err = new Error(detail);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function num(v, digits) {
    if (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return n.toLocaleString("zh-CN", {
      minimumFractionDigits: digits == null ? 2 : digits,
      maximumFractionDigits: digits == null ? 4 : digits,
    });
  }

  function pct(v, digits) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
    return (Number(v) * 100).toFixed(digits == null ? 1 : digits) + "%";
  }

  function moneyPair(usdt, cny) {
    return num(usdt, 2) + " USDT / " + num(cny, 2) + " 人民币";
  }

  function copyText(text) {
    const value = String(text ?? "");
    if (!value) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(value).then(
        () => toast("已复制", "ok"),
        () => fallbackCopy(value)
      );
    } else {
      fallbackCopy(value);
    }
  }

  function fallbackCopy(value) {
    const ta = document.createElement("textarea");
    ta.value = value;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast("已复制", "ok");
  }

  function modeBadgeClass(mode) {
    if (mode === "LIVE") return "badge badge-red";
    if (mode === "DEMO") return "badge badge-yellow";
    return "badge badge-blue";
  }

  function pnlClass(v) {
    const n = Number(v || 0);
    if (n > 0) return "text-up";
    if (n < 0) return "text-down";
    return "";
  }

  function currentH4Cycle() {
    return (state.dailyWatch && state.dailyWatch.h4_cycle) || state.step1.h4_cycle;
  }

  function b1Blocked() {
    const cycle = currentH4Cycle();
    const cfg = state.config || {};
    if (!cfg.block_b1_in_strong_trend) return false;
    return cycle === "STRONG_TREND" || cycle === "NARROW_CHANNEL";
  }

  function b2Blocked() {
    const cycle = currentH4Cycle();
    return cycle === "STRONG_TREND" || cycle === "NARROW_CHANNEL";
  }

  function requiredGateIds() {
    const layers = (state.status && state.status.gate_layers) || [];
    const ids = [];
    layers.forEach((layer) => (layer.items || []).forEach((it) => ids.push(it.id)));
    return ids;
  }

  function gateProgress() {
    const ids = requiredGateIds();
    const passed = ids.filter((id) => !!state.step2.gate_checks[id]).length;
    return { passed, total: ids.length, ids };
  }

  function buildGateSummary() {
    const parts = [];
    requiredGateIds().forEach((id) => {
      if (state.step2.gate_checks[id]) {
        parts.push(gateItemText(id, state.step2.setup_type));
      }
    });
    let text = parts.length ? parts.join("；") : "尚未勾选";
    if (state.step2.clx_bonus) text += "；触发高潮量 (CLX) 加分";
    return text;
  }

  /* ---------------- top bar ---------------- */
  function renderTopbar() {
    const s = state.status || {};
    const mode = s.okx_mode || "READ_ONLY";
    $("mode-badge").className = modeBadgeClass(mode);
    $("mode-badge").textContent = cn("okx_mode", mode);
    $("equity-display").textContent = moneyPair(s.equity_usdt, s.equity_cny);
    const pnlEl = $("pnl-display");
    pnlEl.className = "num text-[15px] font-semibold " + pnlClass(s.realized_pnl_usdt_today);
    pnlEl.textContent =
      num(s.realized_pnl_usdt_today, 2) +
      " USDT · " +
      num(s.realized_net_r_today, 2) +
      "R";

    const limit = Number(s.daily_loss_limit_usdt || 0);
    const used = Math.abs(Math.min(0, Number(s.realized_pnl_usdt_today || 0)));
    const ratio = limit > 0 ? Math.min(1, used / limit) : 0;
    $("breaker-pct").textContent = (ratio * 100).toFixed(0) + "%";
    const bar = $("breaker-bar");
    bar.style.width = (ratio * 100).toFixed(1) + "%";
    bar.className = "progress-fill " + (s.daily_breaker ? "" : ratio > 0.66 ? "warn" : "ok");

    $("clock-display").textContent = shanghaiNowText(s.now_shanghai);
    $("session-badge").textContent = cn("session_tag", s.session_tag, s.session_label || "—");
    $("dst-badge").textContent = Number(s.is_dst) === 1 ? "夏令时" : "冬令时";
    $("obs-capsule").textContent = "观察单：" + Number(s.watching_count || 0) + " 笔";

    const banner = $("banner-lockout");
    const parts = [];
    if (s.daily_breaker) parts.push(s.daily_breaker_reason || "已触发日熔断");
    if (s.violation_lockout) {
      const mins = Number(s.lockout_remaining_minutes || 0);
      const h = Math.floor(mins / 60);
      const m = Math.floor(mins % 60);
      parts.push(
        (s.lockout_reason || "连续违规停盘中") +
          "；剩余 " +
          h +
          " 小时 " +
          m +
          " 分（至 " +
          (s.lockout_until || "—") +
          "）"
      );
    }
    if (parts.length) {
      banner.classList.add("show");
      $("banner-text").textContent = parts.join(" ｜ ");
    } else {
      banner.classList.remove("show");
    }
  }

  function renderRiskSummary() {
    const s = state.status || {};
    const fr = state.step1.funding_rate;
    const crowded = fr != null && Math.abs(Number(fr)) > 0.0005;
    const lines = [];
    lines.push(s.daily_breaker ? "日熔断：已触发，禁止推进" : "日熔断：未触发");
    lines.push(s.violation_lockout ? "24 小时停盘：生效中" : "24 小时停盘：未触发");
    lines.push(
      state.step1.macro_event_flag
        ? "宏观高危事件：已标记，禁止推进"
        : "宏观高危事件：未标记"
    );
    lines.push(
      state.step1.in_watch_zone ? "观察区：已进入" : "观察区：未进入（不能推进第 2 步）"
    );
    lines.push(
      crowded
        ? "资金费率拥挤警报：绝对值超过 0.05%"
        : "资金费率：未见极端拥挤（阈值 ±0.05%）"
    );
    if (state.market && state.market.degraded) {
      lines.push("行情降级：" + (state.market.message || "已使用本地兜底规格"));
    }
    $("s1-risk-summary").innerHTML = lines.map((x) => "<div>" + escapeHtml(x) + "</div>").join("");
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  /* ---------------- tabs / steps ---------------- */
  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll("[data-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-tab") === tab);
    });
    ["workflow", "positions", "observations", "analytics"].forEach((name) => {
      const el = $("tab-" + name);
      if (el) el.classList.toggle("hidden", name !== tab);
    });
    if (tab === "positions") {
      refreshPositionsAndTrades().then(() => syncPositionPolling());
    } else {
      stopPositionPolling();
    }
    if (tab === "observations") {
      if (state.obsSub === "obs") refreshObservations();
      else refreshWatchLogs();
    }
    if (tab === "analytics") refreshAnalyticsAndConfig();
  }

  function stopPositionPolling() {
    if (state.positionPollTimer) {
      clearInterval(state.positionPollTimer);
      state.positionPollTimer = null;
    }
    const hint = $("positions-poll-hint");
    if (hint) hint.textContent = "停留本页且有持仓时每 5 秒自动刷新";
  }

  function syncPositionPolling() {
    stopPositionPolling();
    const canPoll =
      state.tab === "positions" &&
      !document.hidden &&
      Array.isArray(state.positions) &&
      state.positions.length > 0;
    const hint = $("positions-poll-hint");
    if (!canPoll) {
      if (hint) {
        hint.textContent = state.positions && state.positions.length
          ? "页面隐藏或已切走，轮询已暂停"
          : "当前无活跃持仓，轮询待机";
      }
      return;
    }
    if (hint) hint.textContent = "正在每 5 秒刷新持仓与规则灯";
    state.positionPollTimer = setInterval(() => {
      if (state.tab !== "positions" || document.hidden) {
        stopPositionPolling();
        return;
      }
      refreshPositionsLiveOnly();
    }, 5000);
  }

  async function refreshPositionsLiveOnly() {
    try {
      const live = await api("/api/positions/live");
      state.positions = live.items || [];
      renderPositions();
      syncPositionPolling();
    } catch (e) {
      /* 轮询失败不打断页面，仅提示一次级文案 */
      const hint = $("positions-poll-hint");
      if (hint) hint.textContent = e.message || "持仓刷新失败，稍后重试";
    }
  }

  function switchObsSub(sub) {
    state.obsSub = sub;
    document.querySelectorAll("[data-obs-sub]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-obs-sub") === sub);
    });
    $("obs-panel").classList.toggle("hidden", sub !== "obs");
    $("watch-panel").classList.toggle("hidden", sub !== "watch");
    if (sub === "obs") refreshObservations();
    else refreshWatchLogs();
  }

  function setViewStep(step) {
    if (step > state.maxStep) return;
    state.viewStep = step;
    renderStepProgress();
    for (let i = 1; i <= 4; i++) {
      const panel = $("panel-step-" + i);
      if (panel) panel.classList.toggle("hidden", i !== step);
    }
    if (step === 2) renderStep2();
    if (step === 3) {
      renderStep3();
      schedulePreview();
    }
    if (step === 4) renderStep4();
  }

  function renderStepProgress() {
    const root = $("step-progress");
    root.innerHTML = "";
    STEP_LABELS.forEach((label, idx) => {
      const step = idx + 1;
      const el = document.createElement("button");
      el.type = "button";
      el.className = "step-pill";
      if (step < state.maxStep) el.classList.add("done");
      else if (step === state.maxStep) el.classList.add("current");
      else el.classList.add("locked");
      if (step === state.viewStep) el.classList.add("ring", "ring-accent/40");
      el.textContent = label;
      el.addEventListener("click", () => {
        if (step <= state.maxStep) setViewStep(step);
      });
      root.appendChild(el);
    });
  }

  /* ---------------- step 1 ---------------- */
  function renderSymbolSwitcher() {
    const root = $("symbol-switcher");
    root.innerHTML = "";
    SYMBOLS.forEach((sym) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "choice" + (state.step1.symbol === sym ? " active" : "");
      btn.textContent = cn("symbol", sym);
      btn.addEventListener("click", () => {
        state.step1.symbol = sym;
        renderSymbolSwitcher();
      });
      root.appendChild(btn);
    });
  }

  function renderChoiceGroup(rootId, options, current, onPick, mapCat) {
    const root = $(rootId);
    root.innerHTML = "";
    options.forEach((opt) => {
      const btn = document.createElement("button");
      btn.type = "button";
      let disabled = !!opt.disabled;
      btn.className = "choice" + (current === opt.value ? " active" : "") + (disabled ? " disabled" : "");
      btn.textContent = opt.label || cn(mapCat, opt.value);
      btn.disabled = disabled;
      btn.addEventListener("click", () => {
        if (disabled) return;
        onPick(opt.value);
      });
      root.appendChild(btn);
    });
  }

  function bindStep1Form() {
    renderSymbolSwitcher();
    renderChoiceGroup(
      "s1-h4-cycle",
      [
        { value: "STRONG_TREND" },
        { value: "NARROW_CHANNEL" },
        { value: "WIDE_CHANNEL" },
        { value: "TRADING_RANGE" },
      ],
      state.step1.h4_cycle,
      (v) => {
        state.step1.h4_cycle = v;
        bindStep1Form();
        renderRiskSummary();
      },
      "h4_cycle"
    );
    renderChoiceGroup(
      "s1-h4-bias",
      [{ value: "BULL" }, { value: "BEAR" }, { value: "NEUTRAL" }],
      state.step1.h4_bias,
      (v) => {
        state.step1.h4_bias = v;
        bindStep1Form();
      },
      "h4_bias"
    );

    $("s1-trade-date").value = state.step1.trade_date || shanghaiDate();
    $("s1-equity").value =
      state.step1.pre_market_equity != null
        ? state.step1.pre_market_equity
        : state.config
        ? state.config.equity_usdt
        : "";
    $("s1-d1-levels").value = state.step1.d1_key_levels || "";
    $("s1-macro").checked = !!state.step1.macro_event_flag;
    $("s1-macro-note").value = state.step1.macro_event_note || "";
    $("s1-poc").value = state.step1.poc_price != null ? state.step1.poc_price : "";
    $("s1-hvn").value = state.step1.hvn_levels || "";
    $("s1-lvn").value = state.step1.lvn_levels || "";
    $("s1-watchzone").checked = !!state.step1.in_watch_zone;
    $("s1-h1-gap").value = state.step1.h1_gap_status || "";
    $("s1-oi-trend").value = state.step1.oi_trend || "";
    $("s1-cvd").value = state.step1.cvd_status || "";
    $("s1-note").value = state.step1.watch_note || "";
    updateMarketSummary();
    renderRiskSummary();
  }

  function readStep1FromForm() {
    state.step1.trade_date = $("s1-trade-date").value || shanghaiDate();
    const eq = $("s1-equity").value;
    state.step1.pre_market_equity = eq === "" ? null : Number(eq);
    state.step1.d1_key_levels = $("s1-d1-levels").value.trim();
    state.step1.macro_event_flag = $("s1-macro").checked ? 1 : 0;
    state.step1.macro_event_note = $("s1-macro-note").value.trim();
    const poc = $("s1-poc").value;
    state.step1.poc_price = poc === "" ? null : Number(poc);
    state.step1.hvn_levels = $("s1-hvn").value.trim();
    state.step1.lvn_levels = $("s1-lvn").value.trim();
    state.step1.in_watch_zone = $("s1-watchzone").checked ? 1 : 0;
    state.step1.h1_gap_status = $("s1-h1-gap").value.trim();
    state.step1.oi_trend = $("s1-oi-trend").value || null;
    state.step1.cvd_status = $("s1-cvd").value || null;
    state.step1.watch_note = $("s1-note").value.trim();
  }

  function updateMarketSummary() {
    const m = state.market;
    const s1 = state.step1;
    if (!m && s1.last_price == null) {
      $("market-summary").textContent = "尚未同步";
      $("market-summary").classList.remove("text-down");
      return;
    }
    const last = m ? m.last_price : s1.last_price;
    const fr = m ? m.funding_rate : s1.funding_rate;
    const oi = m ? m.open_interest : s1.open_interest;
    const ct = m ? m.ctVal : s1.ct_val;
    const frPct = fr == null ? "—" : (Number(fr) * 100).toFixed(4) + "%";
    const crowded = fr != null && Math.abs(Number(fr)) > 0.0005;
    const text =
      "最新价 " +
      num(last, 2) +
      " · 8 小时资金费率 " +
      frPct +
      " · 持仓量 (OI) " +
      num(oi, 2) +
      " · 合约面值 " +
      num(ct, 4);
    $("market-summary").textContent = text + (m && m.degraded ? "（已降级）" : "");
    $("market-summary").classList.toggle("text-down", !!crowded);
  }

  async function syncMarket() {
    try {
      const data = await api("/api/okx/market/" + state.step1.symbol);
      state.market = data;
      state.step1.last_price = data.last_price;
      state.step1.funding_rate = data.funding_rate;
      state.step1.open_interest = data.open_interest;
      state.step1.ct_val = data.ctVal;
      updateMarketSummary();
      renderRiskSummary();
      toast(data.degraded ? data.message || "行情已降级" : "行情已同步", data.degraded ? "err" : "ok");
    } catch (e) {
      toast(e.message || "同步失败", "err");
    }
  }

  function step1Payload() {
    readStep1FromForm();
    return {
      symbol: state.step1.symbol,
      pre_market_equity: state.step1.pre_market_equity,
      macro_event_flag: state.step1.macro_event_flag,
      macro_event_note: state.step1.macro_event_note || null,
      d1_key_levels: state.step1.d1_key_levels || null,
      h4_cycle: state.step1.h4_cycle,
      h4_bias: state.step1.h4_bias,
      poc_price: state.step1.poc_price,
      hvn_levels: state.step1.hvn_levels || null,
      lvn_levels: state.step1.lvn_levels || null,
      in_watch_zone: state.step1.in_watch_zone,
      h1_gap_status: state.step1.h1_gap_status || null,
      oi_trend: state.step1.oi_trend || null,
      cvd_status: state.step1.cvd_status || null,
      last_price: state.step1.last_price,
      funding_rate: state.step1.funding_rate,
      open_interest: state.step1.open_interest,
      ct_val: state.step1.ct_val,
      watch_note: state.step1.watch_note || null,
      sync_market: false,
    };
  }

  async function submitStep1() {
    try {
      const body = step1Payload();
      const data = await api("/api/workflow/step1", {
        method: "POST",
        body: JSON.stringify(body),
      });
      if (!data.ok) {
        toast(data.message || "第 1 步被拦截", "err");
        if (data.daily_watch) state.dailyWatch = data.daily_watch;
        renderRiskSummary();
        return;
      }
      state.workflow = data.workflow;
      state.dailyWatch = data.daily_watch;
      state.maxStep = 2;
      toast(data.message || "已进入第 2 步", "ok");
      setViewStep(2);
      refreshStatus();
    } catch (e) {
      toast(e.message || "提交失败", "err");
    }
  }

  /* ---------------- step 2 ---------------- */
  function renderStep2() {
    const watch = state.dailyWatch || {};
    $("s2-context").innerHTML = [
      ["标的", cn("symbol", watch.symbol || state.step1.symbol)],
      ["1D 关键位", watch.d1_key_levels || state.step1.d1_key_levels || "—"],
      ["4H 周期", cn("h4_cycle", watch.h4_cycle || state.step1.h4_cycle)],
      ["4H 方向", cn("h4_bias", watch.h4_bias || state.step1.h4_bias)],
      ["控制点 (POC)", num(watch.poc_price != null ? watch.poc_price : state.step1.poc_price, 2)],
      ["筹码密集峰 (HVN)", watch.hvn_levels || state.step1.hvn_levels || "—"],
      ["筹码真空带 (LVN)", watch.lvn_levels || state.step1.lvn_levels || "—"],
      [
        "资金费率",
        watch.funding_rate != null
          ? (Number(watch.funding_rate) * 100).toFixed(4) + "%"
          : state.step1.funding_rate != null
          ? (Number(state.step1.funding_rate) * 100).toFixed(4) + "%"
          : "—",
      ],
      [
        "持仓量 (OI)",
        num(watch.open_interest != null ? watch.open_interest : state.step1.open_interest, 2),
      ],
      [
        "主动买卖净差 (CVD)",
        cn("cvd_status", watch.cvd_status || state.step1.cvd_status, "—"),
      ],
    ]
      .map(
        ([k, v]) =>
          '<span class="inline-block mr-4 mb-1"><span class="label">' +
          escapeHtml(k) +
          "：</span>" +
          escapeHtml(String(v)) +
          "</span>"
      )
      .join("");

    const setupRoot = $("s2-setups");
    setupRoot.innerHTML = "";
    SETUPS.forEach((setup) => {
      const blocked =
        (setup === "SETUP_B2_COUNTER_BIAS" && b2Blocked()) ||
        (setup === "SETUP_B1_WITH_BIAS" && b1Blocked());
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "choice" +
        (state.step2.setup_type === setup ? " active" : "") +
        (blocked ? " disabled" : "");
      btn.textContent = cn("setup_type", setup);
      btn.disabled = blocked;
      btn.addEventListener("click", () => {
        if (blocked) return;
        state.step2.setup_type = setup;
        if (setup !== "SETUP_A_PULLBACK") state.step2.strong_trend_relax_rr = 0;
        renderStep2();
      });
      setupRoot.appendChild(btn);
    });

    $("s2-relax-wrap").classList.toggle(
      "hidden",
      state.step2.setup_type !== "SETUP_A_PULLBACK"
    );
    $("s2-relax").checked = !!state.step2.strong_trend_relax_rr;

    renderChoiceGroup(
      "s2-direction",
      [{ value: "LONG" }, { value: "SHORT" }],
      state.step2.direction,
      (v) => {
        state.step2.direction = v;
        renderStep2();
      },
      "direction"
    );

    const layers = (state.status && state.status.gate_layers) || [];
    const gateRoot = $("s2-gates");
    gateRoot.innerHTML = "";
    layers.forEach((layer) => {
      const box = document.createElement("div");
      box.className = "space-y-2";
      const title = document.createElement("div");
      title.className = "font-semibold text-white";
      title.textContent = CN_MAP.gate_layer_title[layer.layer] || layer.name;
      box.appendChild(title);
      (layer.items || []).forEach((item) => {
        const row = document.createElement("label");
        row.className = "check-row";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = !!state.step2.gate_checks[item.id];
        cb.addEventListener("change", () => {
          state.step2.gate_checks[item.id] = cb.checked;
          updateGateProgressUI();
        });
        const body = document.createElement("div");
        body.innerHTML =
          '<div class="text-body">' +
          escapeHtml(gateItemText(item.id, state.step2.setup_type)) +
          '</div><div class="label mt-1">' +
          escapeHtml(gateItemSource(item.id)) +
          "</div>";
        row.appendChild(cb);
        row.appendChild(body);
        box.appendChild(row);
      });
      gateRoot.appendChild(box);
    });

    $("s2-clx").checked = !!state.step2.clx_bonus;
    updateGateProgressUI();
  }

  function updateGateProgressUI() {
    const { passed, total } = gateProgress();
    $("s2-progress").textContent = "已通过 " + passed + " / " + total + " 项";
    $("s2-summary").textContent = buildGateSummary();
    $("btn-step2-next").disabled = passed < total;
  }

  async function submitStep2(override) {
    try {
      const body = {
        setup_type: state.step2.setup_type,
        direction: state.step2.direction,
        gate_checks: state.step2.gate_checks,
        clx_bonus: state.step2.clx_bonus ? 1 : 0,
        strong_trend_relax_rr:
          state.step2.setup_type === "SETUP_A_PULLBACK" && state.step2.strong_trend_relax_rr
            ? 1
            : 0,
        violation_override: !!override,
        violation_reason: override ? state.step2.violation_reason : null,
        order_type: state.step3.order_type,
        sl_anchor_type: state.step3.sl_anchor_type,
      };
      const data = await api("/api/workflow/step2", {
        method: "POST",
        body: JSON.stringify(body),
      });
      state.workflow = data.workflow;
      state.maxStep = Math.max(state.maxStep, 3);
      toast(data.message || "已进入第 3 步", "ok");
      setViewStep(3);
      refreshStatus();
    } catch (e) {
      toast(e.message || "第 2 步失败", "err");
    }
  }

  /* ---------------- step 3 ---------------- */
  function renderStep3() {
    renderChoiceGroup(
      "s3-order-type",
      [
        { value: "STOP_BREAKOUT", label: cn("order_type", "STOP_BREAKOUT") },
        { value: "MARKET_CLOSE", label: cn("order_type", "MARKET_CLOSE") },
      ],
      state.step3.order_type,
      (v) => {
        state.step3.order_type = v;
        renderStep3();
      }
    );
    renderChoiceGroup(
      "s3-sl-anchor",
      [
        { value: "SIGNAL_BAR" },
        { value: "SWING_POINT" },
        { value: "FAKEOUT_WICK" },
      ],
      state.step3.sl_anchor_type,
      (v) => {
        state.step3.sl_anchor_type = v;
        renderStep3();
      },
      "sl_anchor_type"
    );
    renderChoiceGroup(
      "s3-risk-mode",
      [
        { value: "PERCENT", label: cn("risk_mode", "PERCENT") },
        { value: "FIXED_USDT", label: cn("risk_mode", "FIXED_USDT") },
      ],
      state.step3.risk_mode,
      (v) => {
        state.step3.risk_mode = v;
        if (v === "PERCENT") {
          state.step3.risk_value =
            state.step3.risk_value != null
              ? state.step3.risk_value
              : state.config
              ? state.config.risk_pct
              : 0.005;
        } else {
          state.step3.risk_value =
            state.config && state.config.risk_fixed_usdt
              ? state.config.risk_fixed_usdt
              : 50;
        }
        renderStep3();
        schedulePreview();
      }
    );

    const isPct = state.step3.risk_mode === "PERCENT";
    $("s3-risk-value-label").textContent = isPct
      ? "单笔风险比例（例如 0.005 = 0.5%）"
      : "固定风险额 (USDT)";
    if (state.step3.risk_value == null && state.config) {
      state.step3.risk_value = isPct ? state.config.risk_pct : state.config.risk_fixed_usdt;
    }
    $("s3-risk-value").value =
      state.step3.risk_value != null ? state.step3.risk_value : "";
    $("s3-entry").value = state.step3.entry_price != null ? state.step3.entry_price : "";
    $("s3-sl").value = state.step3.sl_price != null ? state.step3.sl_price : "";
    $("s3-tp").value = state.step3.tp_price != null ? state.step3.tp_price : "";

    const watch = state.dailyWatch || state.step1;
    $("s3-level-hint").textContent =
      "参考：1D 关键位 " +
      (watch.d1_key_levels || "—") +
      "；控制点 (POC) " +
      (watch.poc_price != null ? watch.poc_price : "—") +
      "；筹码密集峰 (HVN) " +
      (watch.hvn_levels || "—");
    const setup = (state.workflow && state.workflow.setup_type) || state.step2.setup_type;
    $("s3-b2-hint").classList.toggle("hidden", setup !== "SETUP_B2_COUNTER_BIAS");
    renderSizingPreview(state.sizing);
  }

  function readStep3FromForm() {
    const riskVal = $("s3-risk-value").value;
    const entry = $("s3-entry").value;
    const sl = $("s3-sl").value;
    const tp = $("s3-tp").value;
    state.step3.risk_value = riskVal === "" ? null : Number(riskVal);
    state.step3.entry_price = entry === "" ? null : Number(entry);
    state.step3.sl_price = sl === "" ? null : Number(sl);
    state.step3.tp_price = tp === "" ? null : Number(tp);
  }

  function step3Payload() {
    readStep3FromForm();
    return {
      entry_price: state.step3.entry_price,
      sl_price: state.step3.sl_price,
      tp_price: state.step3.tp_price,
      risk_mode: state.step3.risk_mode,
      risk_value: state.step3.risk_value,
      use_live_spec: true,
      order_type: state.step3.order_type,
      sl_anchor_type: state.step3.sl_anchor_type,
    };
  }

  function schedulePreview() {
    if (state.previewTimer) clearTimeout(state.previewTimer);
    state.previewTimer = setTimeout(runPreview, 200);
  }

  async function runPreview() {
    readStep3FromForm();
    if (
      state.step3.entry_price == null ||
      state.step3.sl_price == null ||
      state.step3.tp_price == null
    ) {
      $("s3-preview").textContent = "填写入场价、止损价、止盈价后自动计算";
      $("btn-step3-next").disabled = true;
      return;
    }
    if (state.maxStep < 3 && !(state.workflow && Number(state.workflow.current_step) >= 3)) {
      return;
    }
    try {
      const data = await api("/api/workflow/step3/preview", {
        method: "POST",
        body: JSON.stringify(step3Payload()),
      });
      state.sizing = data;
      renderSizingPreview(data);
      $("btn-step3-next").disabled = !(data.ok && data.rr_ok && data.contracts_sz > 0);
    } catch (e) {
      state.sizing = null;
      $("s3-preview").innerHTML =
        '<div class="text-down">' + escapeHtml(e.message || "算仓失败") + "</div>";
      $("btn-step3-next").disabled = true;
    }
  }

  function copyBtn(value) {
    return (
      '<button type="button" class="btn copy-btn" data-copy="' +
      escapeHtml(String(value)) +
      '">一键复制</button>'
    );
  }

  function renderSizingPreview(data) {
    if (!data) {
      $("s3-preview").textContent = "填写价位后自动计算";
      return;
    }
    const rrOk = !!data.rr_ok;
    const feeWarn = Number(data.fee_to_risk_pct || 0) > 15;
    $("s3-preview").innerHTML = `
      <div class="grid grid-cols-2 gap-3">
        <div class="panel p-3"><div class="label">精确开仓张数</div><div class="core-num">${num(
          data.contracts_sz,
          0
        )} 张 ${copyBtn(data.contracts_sz)}</div></div>
        <div class="panel p-3"><div class="label">折合币数</div><div class="core-num">${num(
          data.coin_qty,
          6
        )} ${copyBtn(data.coin_qty)}</div></div>
        <div class="panel p-3"><div class="label">名义价值</div><div class="core-num">${num(
          data.notional_usdt,
          2
        )} USDT<div class="text-body text-gray-400">${num(
      data.notional_cny,
      2
    )} 人民币</div></div></div>
        <div class="panel p-3"><div class="label">实际最大风险额</div><div class="core-num">${num(
          data.actual_risk_usdt,
          2
        )} USDT</div></div>
      </div>
      <div class="panel p-3 grid grid-cols-2 gap-2">
        <div>止损距离：<span class="num">${num(data.stop_distance_pct, 3)}%</span></div>
        <div class="${feeWarn ? "text-warn" : ""}">双边磨损占 1R：<span class="num">${num(
      data.fee_to_risk_pct,
      2
    )}%</span>${feeWarn ? "（超过 15%，止损过窄）" : ""}</div>
        <div>建议逐仓杠杆：<span class="num">${num(data.suggested_leverage, 0)} 倍</span>（上限 10 倍）</div>
        <div>最大安全杠杆：<span class="num">${num(data.max_safe_leverage, 0)} 倍</span></div>
        <div>预估逐仓保证金：<span class="num">${num(data.estimated_margin_usdt, 2)} USDT</span></div>
        <div>计划风险额：<span class="num">${num(data.planned_risk_usdt, 2)} USDT</span></div>
      </div>
      <div class="panel p-3 ${rrOk ? "border-up" : "border-down"}" style="border-width:1px">
        <div class="label">净盈亏比校验</div>
        <div class="core-num ${rrOk ? "text-up" : "text-down"}">${num(data.net_rr, 3)}R · ${
      rrOk ? "合格" : "不达标"
    }</div>
        <div class="label mt-1">门槛 ${num(data.rr_threshold, 1)}R${
      data.message ? "；" + escapeHtml(data.message) : ""
    }</div>
      </div>
      <div class="panel p-3">
        <div class="label mb-2">含磨损目标价</div>
        <div class="grid grid-cols-4 gap-2 num">
          <div>1R ${num(data.target_1r, 2)}</div>
          <div>1.5R ${num(data.target_1_5r, 2)}</div>
          <div>2R ${num(data.target_2r, 2)}</div>
          <div>3R ${num(data.target_3r, 2)}</div>
        </div>
      </div>
      <div class="panel p-3 grid grid-cols-2 gap-2">
        <div>主线张数：<span class="num">${num(data.main_contracts_sz, 0)}</span> ${copyBtn(
      data.main_contracts_sz
    )}</div>
        <div>支线张数：<span class="num">${num(data.runner_contracts_sz, 0)}</span> ${copyBtn(
      data.runner_contracts_sz
    )}</div>
        <div class="col-span-2">支线含费保本价：<span class="num">${num(
          data.runner_breakeven_price,
          2
        )}</span> ${copyBtn(data.runner_breakeven_price)}</div>
      </div>
    `;
    $("s3-preview").querySelectorAll("[data-copy]").forEach((btn) => {
      btn.addEventListener("click", () => copyText(btn.getAttribute("data-copy")));
    });
  }

  async function submitStep3() {
    try {
      const data = await api("/api/workflow/step3/confirm", {
        method: "POST",
        body: JSON.stringify(step3Payload()),
      });
      state.workflow = data.workflow;
      state.sizing = data.sizing;
      state.maxStep = 4;
      toast(data.message || "已锁定算仓", "ok");
      setViewStep(4);
    } catch (e) {
      toast(e.message || "锁定失败", "err");
    }
  }

  /* ---------------- step 4 ---------------- */
  function renderStep4() {
    const wf = state.workflow || {};
    const snap = wf.calc_snapshot || state.sizing || {};
    const mode = (state.status && state.status.okx_mode) || "READ_ONLY";
    const rows = [
      ["标的", cn("symbol", wf.symbol)],
      ["方向", cn("direction", wf.direction)],
      ["剧本", cn("setup_type", wf.setup_type)],
      ["开单理由摘要", wf.entry_rationale_summary || "—"],
      ["下单方式", cn("order_type", wf.order_type || state.step3.order_type)],
      ["止损锚点", cn("sl_anchor_type", wf.sl_anchor_type || state.step3.sl_anchor_type)],
      ["开仓张数", snap.contracts_sz, true],
      ["折合币数", snap.coin_qty, true],
      ["建议杠杆", snap.suggested_leverage, true],
      ["入场价", snap.entry_price, true],
      ["止损价", snap.sl_price, true],
      ["止盈价", snap.tp_price, true],
      ["主线张数", snap.main_contracts_sz, true],
      ["支线张数", snap.runner_contracts_sz, true],
      ["支线保本价", snap.runner_breakeven_price, true],
      ["净盈亏比", snap.net_rr != null ? num(snap.net_rr, 3) + "R" : "—"],
      ["合规状态", cn("compliance_status", wf.is_violation_override ? "VIOLATION" : "COMPLIANT")],
    ];
    $("s4-card").innerHTML = rows
      .map(([k, v, copyable]) => {
        const val = v == null || v === "" ? "—" : v;
        return (
          '<div class="panel p-3 flex items-start justify-between gap-2"><div><div class="label">' +
          escapeHtml(k) +
          '</div><div class="num text-[15px] font-semibold">' +
          escapeHtml(String(val)) +
          "</div></div>" +
          (copyable ? copyBtn(val) : "") +
          "</div>"
        );
      })
      .join("");
    $("s4-card").querySelectorAll("[data-copy]").forEach((btn) => {
      btn.addEventListener("click", () => copyText(btn.getAttribute("data-copy")));
    });

    const exec = $("btn-step4-exec");
    if (mode === "DEMO") exec.textContent = "发送至 OKX 模拟盘下单";
    else if (mode === "LIVE") exec.textContent = "实盘下单（需二次确认标的代号）";
    else exec.textContent = "登记为手动开仓单并进入持仓监控";
  }

  async function submitStep4() {
    const mode = (state.status && state.status.okx_mode) || "READ_ONLY";
    let liveConfirm = null;
    if (mode === "LIVE") {
      const symbol = state.workflow && state.workflow.symbol;
      const typed = await promptModal({
        title: "实盘二次确认",
        message:
          "当前为实盘模式。请手动输入完整标的代号以确认（展示名：" +
          cn("symbol", symbol) +
          "）。",
        placeholder: symbol || "BTC-USDT-SWAP",
        danger: true,
        confirmText: "确认实盘下单",
      });
      if (!typed) return;
      liveConfirm = typed.trim();
    }
    try {
      const data = await api("/api/workflow/step4/execute", {
        method: "POST",
        body: JSON.stringify({ live_confirm_symbol: liveConfirm }),
      });
      toast(data.message || "开仓已登记", "ok");
      state.workflow = null;
      state.dailyWatch = null;
      state.maxStep = 1;
      state.viewStep = 1;
      state.step1 = blankStep1();
      state.step2 = blankStep2();
      state.step3 = blankStep3();
      if (state.config) state.step1.pre_market_equity = state.config.equity_usdt;
      bindStep1Form();
      setViewStep(1);
      await refreshStatus();
      switchTab("positions");
    } catch (e) {
      toast(e.message || "执行失败", "err");
    }
  }

  /* ---------------- observations ---------------- */
  function autoUnmetReason(stage) {
    if (stage === "STEP1_WATCH") {
      readStep1FromForm();
      const parts = [];
      if (!state.step1.in_watch_zone) parts.push("尚未进入观察区");
      if (state.step1.macro_event_flag) parts.push("存在宏观高危事件");
      const fr = state.step1.funding_rate;
      if (fr != null && Math.abs(Number(fr)) > 0.0005) parts.push("资金费率拥挤（超过 ±0.05%）");
      if (state.status && state.status.daily_breaker) parts.push("日熔断已触发");
      if (state.status && state.status.violation_lockout) parts.push("24 小时停盘中");
      return parts.length ? parts.join("；") : "条件不符，暂存观察";
    }
    if (stage === "STEP2_GATE") {
      const missing = requiredGateIds().filter((id) => !state.step2.gate_checks[id]);
      if (!missing.length) return "门禁未过或主动存档";
      return (
        "未勾满四层理由：" +
        missing.map((id) => gateItemText(id, state.step2.setup_type)).join("；")
      );
    }
    if (stage === "STEP3_CALC") {
      if (state.sizing && state.sizing.message) return state.sizing.message;
      return "点位或盈亏比不符，暂存观察";
    }
    return "条件不符";
  }

  function openObservationModal(stage) {
    const unmet = autoUnmetReason(stage);
    openModal({
      title: "存为观察单",
      bodyHtml:
        '<div class="space-y-3">' +
        '<div><div class="label mb-1">不符原因</div><textarea id="modal-unmet" class="w-full">' +
        escapeHtml(unmet) +
        "</textarea></div>" +
        '<div><div class="label mb-1">后续关注条件</div><textarea id="modal-trigger" placeholder="例如：回到通道沿且缩量收复后再看"></textarea></div>' +
        "</div>",
      confirmText: "确认存档并重置流程",
      onConfirm: async () => {
        const unmetReason = ($("modal-unmet").value || "").trim();
        if (!unmetReason) {
          toast("请填写不符原因", "err");
          return false;
        }
        const trigger = ($("modal-trigger").value || "").trim();
        const payload = {
          stage,
          unmet_reason: unmetReason,
          watch_trigger_note: trigger || null,
          reset_workflow: true,
          snapshot: {
            step1: step1Payload(),
            step2: { ...state.step2 },
            step3: { ...state.step3 },
            sizing: state.sizing,
          },
        };
        if (stage === "STEP1_WATCH") {
          payload.step1 = step1Payload();
          payload.symbol = state.step1.symbol;
          payload.h4_cycle = state.step1.h4_cycle;
          payload.h4_bias = state.step1.h4_bias;
        } else if (state.workflow) {
          payload.symbol = state.workflow.symbol;
          payload.setup_type = state.workflow.setup_type || state.step2.setup_type;
          payload.direction = state.workflow.direction || state.step2.direction;
          payload.ref_price = state.step3.entry_price;
          payload.sl_price = state.step3.sl_price;
          payload.tp_price = state.step3.tp_price;
          payload.planned_rr = state.sizing ? state.sizing.net_rr : null;
        }
        try {
          await api("/api/observations", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          toast("观察单已存档，流程已重置", "ok");
          state.workflow = null;
          state.dailyWatch = null;
          state.maxStep = 1;
          state.step1 = blankStep1();
          state.step2 = blankStep2();
          state.step3 = blankStep3();
          if (state.config) state.step1.pre_market_equity = state.config.equity_usdt;
          bindStep1Form();
          setViewStep(1);
          await refreshStatus();
          return true;
        } catch (e) {
          toast(e.message || "存档失败", "err");
          return false;
        }
      },
    });
  }

  /* ---------------- positions / trades ---------------- */
  async function refreshPositionsAndTrades() {
    try {
      const [live, trades] = await Promise.all([
        api("/api/positions/live"),
        api("/api/trades?" + tradeQuery()),
      ]);
      state.positions = live.items || [];
      state.trades = trades.items || [];
      renderPositions();
      renderTrades();
      if (state.tab === "positions") syncPositionPolling();
    } catch (e) {
      toast(e.message || "加载持仓失败", "err");
    }
  }

  function tradeQuery() {
    const q = new URLSearchParams();
    Object.entries(state.tradeFilter).forEach(([k, v]) => {
      if (v) q.set(k, v);
    });
    return q.toString();
  }

  function renderTradeFilters() {
    const root = $("trade-filters");
    const fields = [
      {
        key: "symbol",
        label: "标的",
        options: [["", "全部标的"]].concat(SYMBOLS.map((s) => [s, cn("symbol", s)])),
      },
      {
        key: "setup_type",
        label: "剧本",
        options: [
          ["", "全部剧本"],
          ...SETUPS.map((s) => [s, cn("setup_type", s)]),
          ["NON_STANDARD", cn("setup_type", "NON_STANDARD")],
        ],
      },
      {
        key: "direction",
        label: "方向",
        options: [
          ["", "全部方向"],
          ["LONG", "做多"],
          ["SHORT", "做空"],
        ],
      },
      {
        key: "session_tag",
        label: "时段",
        options: [
          ["", "全部时段"],
          ["EU_US", cn("session_tag", "EU_US")],
          ["ASIA", cn("session_tag", "ASIA")],
          ["LOW_LIQ", cn("session_tag", "LOW_LIQ")],
          ["TRANSITION", cn("session_tag", "TRANSITION")],
        ],
      },
      {
        key: "compliance_status",
        label: "合规",
        options: [
          ["", "全部合规状态"],
          ["COMPLIANT", "合规"],
          ["VIOLATION", "违规"],
        ],
      },
    ];
    root.innerHTML = fields
      .map((f) => {
        return (
          '<div><div class="label mb-1">' +
          f.label +
          '</div><select data-trade-filter="' +
          f.key +
          '">' +
          f.options
            .map(
              ([v, lab]) =>
                '<option value="' +
                v +
                '"' +
                (state.tradeFilter[f.key] === v ? " selected" : "") +
                ">" +
                escapeHtml(lab) +
                "</option>"
            )
            .join("") +
          "</select></div>"
        );
      })
      .join("");
    root.querySelectorAll("[data-trade-filter]").forEach((sel) => {
      sel.addEventListener("change", () => {
        state.tradeFilter[sel.getAttribute("data-trade-filter")] = sel.value;
        refreshPositionsAndTrades();
      });
    });
  }

  function lightBadgeClass(level) {
    if (level === "green") return "badge-green";
    if (level === "red") return "badge-red";
    if (level === "yellow") return "badge-yellow";
    return "badge-gray";
  }

  function renderPositions() {
    const root = $("positions-live");
    if (!state.positions.length) {
      root.innerHTML = '<div class="label">当前无活跃持仓</div>';
      return;
    }
    const rate = Number((state.status && state.status.usd_cny_rate) || (state.config && state.config.usd_cny_rate) || 7.2);
    root.innerHTML = state.positions
      .map((p) => {
        const lights = (p.rule_lights || [])
          .map((l) => {
            const cls = lightBadgeClass(l.level || (l.ok ? "green" : "yellow"));
            return (
              '<div class="panel p-2 flex-1 min-w-[180px]">' +
              '<div class="badge ' +
              cls +
              ' mb-1">' +
              escapeHtml(l.name || "") +
              "</div>" +
              '<div class="label">' +
              escapeHtml(l.detail || "") +
              "</div></div>"
            );
          })
          .join("");
        const isB2 = p.setup_type === "SETUP_B2_COUNTER_BIAS";
        const mainBtnLabel = isB2 ? "中轨 100% 全平结单" : "主线止盈";
        const mainBtnClass = isB2 ? "btn btn-danger" : "btn";
        const cny =
          p.unrealized_pnl_cny != null
            ? p.unrealized_pnl_cny
            : Number(p.unrealized_pnl_usdt || 0) * rate;
        const staleNote = p.market_note || (p.market_stale ? "行情暂未更新" : "");
        return (
          '<div class="panel p-3 space-y-2" data-pos-card="' +
          p.id +
          '">' +
          '<div class="flex flex-wrap justify-between gap-2">' +
          "<div><span class=\"font-semibold text-core\">#" +
          p.id +
          " " +
          escapeHtml(cn("symbol", p.symbol)) +
          " · " +
          escapeHtml(cn("direction", p.direction)) +
          " · " +
          escapeHtml(cn("setup_type", p.setup_type)) +
          '</span><div class="label mt-1">入场 ' +
          num(p.entry_price, 2) +
          " · 当前止损 " +
          num(p.current_sl_price, 2) +
          " · 止盈 " +
          num(p.tp_price, 2) +
          " · 张数 " +
          num(p.contracts_sz, 0) +
          " · 支线保本 " +
          num(p.runner_breakeven_price, 2) +
          "</div></div>" +
          '<div class="text-right"><div class="label">扣费未实现盈亏</div><div class="num font-semibold text-core ' +
          pnlClass(p.unrealized_pnl_usdt) +
          '">' +
          num(p.unrealized_pnl_usdt, 2) +
          " USDT / " +
          num(cny, 2) +
          " 人民币 · " +
          num(p.unrealized_net_r, 2) +
          "R</div><div class=\"label\">持仓约 " +
          num(p.bars_15m, 0) +
          " 根 15 分钟 K 线 · 标记价 " +
          num(p.mark_price, 2) +
          (staleNote ? " · " + escapeHtml(staleNote) : "") +
          "</div></div></div>" +
          '<div class="flex flex-wrap gap-2">' +
          lights +
          "</div>" +
          '<div class="flex flex-wrap gap-2">' +
          '<button class="btn" data-act="move-sl" data-id="' +
          p.id +
          '">移动止损</button>' +
          '<button class="' +
          mainBtnClass +
          '" data-act="main-tp" data-id="' +
          p.id +
          '">' +
          mainBtnLabel +
          "</button>" +
          '<button class="btn" data-act="half" data-id="' +
          p.id +
          '">减半平仓</button>' +
          '<button class="btn btn-danger" data-act="close" data-id="' +
          p.id +
          '">平仓结单</button>' +
          "</div></div>"
        );
      })
      .join("");
    root.querySelectorAll("[data-act]").forEach((btn) => {
      btn.addEventListener("click", () =>
        handlePositionAction(btn.getAttribute("data-act"), Number(btn.getAttribute("data-id")))
      );
    });
  }

  function findPosition(id) {
    return state.positions.find((p) => p.id === id);
  }

  function handlePositionAction(act, id) {
    const pos = findPosition(id);
    if (!pos) return;
    if (act === "move-sl") {
      openModal({
        title: "移动止损",
        bodyHtml:
          '<div class="space-y-2"><div class="label">做多只允许上移，做空只允许下移，严禁外扩。</div>' +
          '<div class="label">当前止损：' +
          num(pos.current_sl_price, 2) +
          " · 支线含费保本价：" +
          num(pos.runner_breakeven_price, 2) +
          '</div><input id="modal-new-sl" type="number" step="any" />' +
          '<button type="button" class="btn" id="modal-fill-be">一键填入支线含费保本价</button></div>',
        confirmText: "确认移动止损",
        onOpen: () => {
          const fill = $("modal-fill-be");
          if (fill) {
            fill.onclick = () => {
              $("modal-new-sl").value = pos.runner_breakeven_price != null ? pos.runner_breakeven_price : "";
            };
          }
        },
        onConfirm: async () => {
          const v = $("modal-new-sl").value;
          if (v === "") {
            toast("请输入新止损价", "err");
            return false;
          }
          // 前端外扩拦截
          const next = Number(v);
          const cur = Number(pos.current_sl_price);
          if (pos.direction === "LONG" && next <= cur) {
            toast("做多移动止损只允许上移，严禁外扩或持平", "err");
            return false;
          }
          if (pos.direction === "SHORT" && next >= cur) {
            toast("做空移动止损只允许下移，严禁外扩或持平", "err");
            return false;
          }
          try {
            await api("/api/trades/" + id + "/move-sl", {
              method: "POST",
              body: JSON.stringify({ new_sl_price: next }),
            });
            toast("止损已更新", "ok");
            refreshPositionsAndTrades();
            return true;
          } catch (e) {
            toast(e.message || "失败", "err");
            return false;
          }
        },
      });
    } else if (act === "main-tp" || act === "half") {
      const isB2 = pos.setup_type === "SETUP_B2_COUNTER_BIAS" && act === "main-tp";
      if (isB2) {
        // B2 中轨全平：直接走结单弹窗
        handlePositionAction("close", id);
        return;
      }
      openModal({
        title: act === "main-tp" ? "主线止盈" : "减半平仓",
        bodyHtml:
          '<div class="space-y-2"><div class="label">' +
          (act === "main-tp"
            ? "将按主线张数部分平仓，并把剩余支线止损上移至含费保本价。"
            : "将平掉当前约一半仓位并更新剩余张数。") +
          '</div><input id="modal-exit" type="number" step="any" placeholder="平仓价（可留空）" /></div>',
        confirmText: "确认执行",
        onConfirm: async () => {
          const v = $("modal-exit").value;
          try {
            await api("/api/trades/" + id + "/partial-close", {
              method: "POST",
              body: JSON.stringify({
                mode: act === "main-tp" ? "MAIN_TP" : "HALF_CLOSE",
                exit_price: v === "" ? null : Number(v),
              }),
            });
            toast(act === "main-tp" ? "主线止盈已记录，支线止损已推保本" : "减半平仓已记录", "ok");
            refreshPositionsAndTrades();
            refreshStatus();
            return true;
          } catch (e) {
            toast(e.message || "失败", "err");
            return false;
          }
        },
      });
    } else if (act === "close") {
      const triggers = (state.status && state.status.exit_triggers) || [];
      openModal({
        title: "平仓结单",
        bodyHtml:
          '<div class="space-y-3">' +
          '<div><div class="label mb-1">平仓价</div><div class="flex gap-2">' +
          '<input id="modal-exit" class="flex-1" type="number" step="any" value="' +
          (pos.mark_price != null ? pos.mark_price : "") +
          '" />' +
          '<button type="button" class="btn" id="modal-fill-mark">一键填入 OKX 最新价</button>' +
          '<button type="button" class="btn" id="modal-pull-okx">拉取 OKX 真实结单盈亏</button>' +
          "</div>" +
          '<div id="modal-okx-fill-hint" class="label mt-1"></div></div>' +
          '<div><div class="label mb-1">离场触发</div><select id="modal-trigger">' +
          triggers
            .map(
              (t) =>
                '<option value="' +
                t.value +
                '">' +
                escapeHtml(t.label || cn("exit_trigger", t.value)) +
                "</option>"
            )
            .join("") +
          '</select></div>' +
          '<div class="grid grid-cols-2 gap-2">' +
          '<div><div class="label mb-1">最大浮盈 (MFE) R</div><input id="modal-mfe" type="number" step="any" /></div>' +
          '<div><div class="label mb-1">最大浮亏 (MAE) R</div><input id="modal-mae" type="number" step="any" /></div>' +
          "</div>" +
          '<div><div class="label mb-1">复盘备注</div><textarea id="modal-note"></textarea></div>' +
          '<input type="hidden" id="modal-pnl" />' +
          '<input type="hidden" id="modal-net-r" />' +
          "</div>",
        confirmText: "确认平仓结单",
        danger: true,
        onOpen: () => {
          const fill = $("modal-fill-mark");
          if (fill) {
            fill.onclick = async () => {
              try {
                const m = await api("/api/okx/market/" + encodeURIComponent(pos.symbol));
                if (m.last_price != null) {
                  $("modal-exit").value = m.last_price;
                  toast("已填入最新价", "ok");
                } else {
                  toast(m.message || "行情暂未更新", "err");
                }
              } catch (e) {
                toast(e.message || "拉取最新价失败", "err");
              }
            };
          }
          const pull = $("modal-pull-okx");
          if (pull) {
            pull.onclick = async () => {
              try {
                const res = await api("/api/trades/" + id + "/sync-okx-close", {
                  method: "POST",
                  body: JSON.stringify({ apply: false }),
                });
                if (res.exit_price != null) $("modal-exit").value = res.exit_price;
                if (res.realized_pnl_usdt != null) $("modal-pnl").value = res.realized_pnl_usdt;
                const risk = Number(pos.actual_risk_usdt || 0);
                if (res.realized_pnl_usdt != null && risk > 0) {
                  $("modal-net-r").value = Number(res.realized_pnl_usdt) / risk;
                }
                $("modal-okx-fill-hint").textContent =
                  res.message ||
                  ("已预填结单：平仓价 " +
                    (res.exit_price != null ? res.exit_price : "—") +
                    "，净盈亏 " +
                    (res.realized_pnl_usdt != null ? res.realized_pnl_usdt : "—") +
                    " USDT");
                toast("已拉取 OKX 结单预览（尚未提交）", "ok");
              } catch (e) {
                $("modal-okx-fill-hint").textContent = e.message || "拉取失败";
                toast(e.message || "拉取 OKX 结单失败", "err");
              }
            };
          }
        },
        onConfirm: async () => {
          const exitPrice = $("modal-exit").value;
          if (exitPrice === "") {
            toast("请填写平仓价", "err");
            return false;
          }
          const mfe = $("modal-mfe").value;
          const mae = $("modal-mae").value;
          const pnl = $("modal-pnl").value;
          const netR = $("modal-net-r").value;
          try {
            await api("/api/trades/" + id + "/close", {
              method: "POST",
              body: JSON.stringify({
                exit_price: Number(exitPrice),
                exit_trigger: $("modal-trigger").value,
                mfe_r: mfe === "" ? null : Number(mfe),
                mae_r: mae === "" ? null : Number(mae),
                realized_pnl_usdt: pnl === "" ? null : Number(pnl),
                realized_net_r: netR === "" ? null : Number(netR),
                review_note: $("modal-note").value.trim() || null,
              }),
            });
            toast("已平仓结单", "ok");
            refreshPositionsAndTrades();
            refreshStatus();
            return true;
          } catch (e) {
            toast(e.message || "失败", "err");
            return false;
          }
        },
      });
    }
  }

  async function runAuditEquity() {
    try {
      const res = await api("/api/audit/sync-equity");
      state.auditResult = res;
      renderAuditResult();
      toast(res.message || "净值已校准", "ok");
      refreshStatus();
      if (state.tab === "analytics") refreshAnalyticsAndConfig();
    } catch (e) {
      state.auditResult = { ok: false, message: e.message || "校准失败" };
      renderAuditResult();
      toast(e.message || "校准失败", "err");
    }
  }

  async function runAuditPositions() {
    try {
      const res = await api("/api/audit/positions");
      state.auditResult = res;
      renderAuditResult();
      toast(res.message || "稽核完成", res.has_critical ? "err" : "ok");
    } catch (e) {
      state.auditResult = { ok: false, message: e.message || "稽核失败" };
      renderAuditResult();
      toast(e.message || "稽核失败", "err");
    }
  }

  function renderAuditResult() {
    const root = $("audit-result");
    if (!root) return;
    const res = state.auditResult;
    if (!res) {
      root.innerHTML = '<div class="label">尚未执行稽核</div>';
      return;
    }
    if (res.ok === false || (res.message && res.rogues === undefined && res.equity_usdt_after === undefined && res.ok !== true)) {
      // generic error-ish
    }
    let html = "";
    if (res.equity_usdt_after != null) {
      html +=
        '<div>净值校准：' +
        num(res.equity_usdt_before, 2) +
        " → <span class=\"num font-semibold\">" +
        num(res.equity_usdt_after, 2) +
        " USDT</span></div>";
    }
    if (res.message) {
      html += '<div class="label">' + escapeHtml(res.message) + "</div>";
    }
    if (Array.isArray(res.alerts) && res.alerts.length) {
      html +=
        '<div class="space-y-1">' +
        res.alerts
          .map(
            (a) =>
              '<div class="' +
              (a.level === "critical" ? "text-down" : "") +
              '">' +
              escapeHtml(a.message || "") +
              "</div>"
          )
          .join("") +
        "</div>";
    }
    if (Array.isArray(res.rogues) && res.rogues.length) {
      html += '<div class="font-semibold mt-2">计划外野单</div>';
      html += res.rogues
        .map((r, idx) => {
          return (
            '<div class="panel p-2 flex flex-wrap items-center justify-between gap-2">' +
            "<div>" +
            escapeHtml(cn("symbol", r.symbol, r.symbol)) +
            " · " +
            escapeHtml(cn("direction", r.direction, r.direction)) +
            " · " +
            num(r.contracts_sz, 2) +
            " 张 · 均价 " +
            num(r.avg_px, 2) +
            (r.is_cross_margin ? ' · <span class="badge badge-red">全仓</span>' : " · 逐仓") +
            "</div>" +
            '<button class="btn btn-danger" type="button" data-import-rogue="' +
            idx +
            '">按违规单录入台账</button></div>'
          );
        })
        .join("");
    } else if (res.rogues) {
      html += '<div class="label">未发现计划外野单</div>';
    }
    if (Array.isArray(res.matched) && res.matched.length) {
      html += '<div class="font-semibold mt-2">已匹配本地持仓</div>';
      html += res.matched
        .map((m) => {
          return (
            "<div class=\"label\">#" +
            (m.local_trade_id || "—") +
            " " +
            escapeHtml(cn("symbol", m.symbol, m.symbol)) +
            (m.liquidation_breach ? ' · <span class="badge badge-red">强平价风险</span>' : "") +
            (m.is_cross_margin ? ' · <span class="badge badge-red">全仓</span>' : "") +
            " · 强平价 " +
            num(m.liq_px, 2) +
            "</div>"
          );
        })
        .join("");
    }
    root.innerHTML = html || '<div class="label">无结果</div>';
    root.querySelectorAll("[data-import-rogue]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.getAttribute("data-import-rogue"));
        const rogue = (state.auditResult && state.auditResult.rogues || [])[idx];
        if (!rogue) return;
        try {
          await api("/api/audit/import-rogue", {
            method: "POST",
            body: JSON.stringify({
              symbol: rogue.symbol,
              direction: rogue.direction,
              contracts_sz: rogue.contracts_sz,
              avg_px: rogue.avg_px,
              mark_px: rogue.mark_px,
              okx_pos_id: rogue.okx_pos_id,
              mgn_mode: rogue.mgn_mode,
              lever: rogue.lever ? Number(rogue.lever) : null,
              liq_px: rogue.liq_px,
            }),
          });
          toast("野单已按违规录入", "ok");
          refreshPositionsAndTrades();
          refreshStatus();
          runAuditPositions();
        } catch (e) {
          toast(e.message || "导入失败", "err");
        }
      });
    });
  }

  function renderTrades() {
    const tbody = $("trades-tbody");
    const rows = state.trades.filter((t) => t.status === "CLOSED" || true).slice(0, 50);
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="12" class="label">暂无台账记录</td></tr>';
      return;
    }
    tbody.innerHTML = rows
      .map((t) => {
        return (
          "<tr>" +
          "<td class='num'>#" +
          t.id +
          "</td>" +
          "<td class='num'>" +
          escapeHtml((t.closed_at || t.created_at || "").replace("T", " ").slice(0, 19)) +
          "</td>" +
          "<td>" +
          escapeHtml(cn("symbol", t.symbol)) +
          "</td>" +
          "<td>" +
          escapeHtml(cn("direction", t.direction)) +
          "</td>" +
          "<td>" +
          escapeHtml(cn("setup_type", t.setup_type)) +
          "</td>" +
          "<td>" +
          escapeHtml(cn("session_tag", t.session_tag)) +
          "</td>" +
          "<td><span class='badge " +
          (t.compliance_status === "COMPLIANT" ? "badge-green" : "badge-red") +
          "'>" +
          escapeHtml(cn("compliance_status", t.compliance_status)) +
          "</span></td>" +
          "<td>" +
          (Number(t.clx_bonus) === 1 ? "是" : "否") +
          "</td>" +
          "<td class='num'>" +
          num(t.net_rr, 2) +
          "</td>" +
          "<td class='num " +
          pnlClass(t.realized_net_r) +
          "'>" +
          num(t.realized_net_r, 2) +
          "</td>" +
          "<td>" +
          escapeHtml(t.entry_rationale_summary || "—") +
          "</td>" +
          "<td><button class='btn copy-btn' data-edit-trade='" +
          t.id +
          "'>编辑复盘</button> <button class='btn copy-btn btn-danger' data-del-trade='" +
          t.id +
          "'>删除</button></td>" +
          "</tr>"
        );
      })
      .join("");
    tbody.querySelectorAll("[data-edit-trade]").forEach((btn) => {
      btn.addEventListener("click", () => editTradeNote(Number(btn.getAttribute("data-edit-trade"))));
    });
    tbody.querySelectorAll("[data-del-trade]").forEach((btn) => {
      btn.addEventListener("click", () => deleteTrade(Number(btn.getAttribute("data-del-trade"))));
    });
  }

  function editTradeNote(id) {
    const trade = state.trades.find((t) => t.id === id);
    if (!trade) return;
    openModal({
      title: "编辑复盘备注",
      bodyHtml:
        '<div class="space-y-2"><div class="text-down text-body">合规状态已锁死，禁止洗白。此处仅可修改复盘备注、最大浮盈 (MFE)、最大浮亏 (MAE)。</div>' +
        '<div class="label">当前合规：' +
        escapeHtml(cn("compliance_status", trade.compliance_status)) +
        "</div>" +
        '<textarea id="modal-note">' +
        escapeHtml(trade.review_note || "") +
        "</textarea>" +
        '<div class="grid grid-cols-2 gap-2">' +
        '<div><div class="label mb-1">最大浮盈 (MFE) R</div><input id="modal-mfe" type="number" step="any" value="' +
        (trade.mfe_r != null ? trade.mfe_r : "") +
        '" /></div>' +
        '<div><div class="label mb-1">最大浮亏 (MAE) R</div><input id="modal-mae" type="number" step="any" value="' +
        (trade.mae_r != null ? trade.mae_r : "") +
        '" /></div></div></div>',
      confirmText: "保存",
      onConfirm: async () => {
        const mfe = $("modal-mfe").value;
        const mae = $("modal-mae").value;
        try {
          await api("/api/trades/" + id, {
            method: "PUT",
            body: JSON.stringify({
              review_note: $("modal-note").value,
              mfe_r: mfe === "" ? null : Number(mfe),
              mae_r: mae === "" ? null : Number(mae),
            }),
          });
          toast("已保存", "ok");
          refreshPositionsAndTrades();
          return true;
        } catch (e) {
          toast(e.message || "保存失败", "err");
          return false;
        }
      },
    });
  }

  function deleteTrade(id) {
    openModal({
      title: "删除台账记录",
      bodyHtml: "<div>确认删除编号 #" + id + " 吗？此操作不可恢复。</div>",
      confirmText: "确认删除",
      danger: true,
      onConfirm: async () => {
        try {
          await api("/api/trades/" + id, { method: "DELETE" });
          toast("已删除", "ok");
          refreshPositionsAndTrades();
          return true;
        } catch (e) {
          toast(e.message || "删除失败", "err");
          return false;
        }
      },
    });
  }

  /* ---------------- observations list ---------------- */
  function renderObsFilters() {
    const root = $("obs-filters");
    root.innerHTML =
      '<div><div class="label mb-1">状态</div><select id="obs-status-filter">' +
      [
        ["", "全部状态"],
        ["WATCHING", "持续观察中"],
        ["PROMOTED", "已转入执行"],
        ["EXPIRED", "已失效放弃"],
      ]
        .map(
          ([v, l]) =>
            '<option value="' +
            v +
            '"' +
            (state.obsFilter.status === v ? " selected" : "") +
            ">" +
            l +
            "</option>"
        )
        .join("") +
      '</select></div><div><div class="label mb-1">标的</div><select id="obs-symbol-filter">' +
      [["", "全部标的"]]
        .concat(SYMBOLS.map((s) => [s, cn("symbol", s)]))
        .map(
          ([v, l]) =>
            '<option value="' +
            v +
            '"' +
            (state.obsFilter.symbol === v ? " selected" : "") +
            ">" +
            l +
            "</option>"
        )
        .join("") +
      "</select></div>";
    $("obs-status-filter").addEventListener("change", (e) => {
      state.obsFilter.status = e.target.value;
      refreshObservations();
    });
    $("obs-symbol-filter").addEventListener("change", (e) => {
      state.obsFilter.symbol = e.target.value;
      refreshObservations();
    });
  }

  async function refreshObservations() {
    try {
      const q = new URLSearchParams();
      if (state.obsFilter.status) q.set("status", state.obsFilter.status);
      if (state.obsFilter.symbol) q.set("symbol", state.obsFilter.symbol);
      const data = await api("/api/observations?" + q.toString());
      state.observations = data.items || [];
      renderObservations();
    } catch (e) {
      toast(e.message || "加载观察单失败", "err");
    }
  }

  function renderObservations() {
    const root = $("obs-list");
    if (!state.observations.length) {
      root.innerHTML = '<div class="label">暂无观察单</div>';
      return;
    }
    root.innerHTML = state.observations
      .map((o) => {
        return (
          '<div class="panel p-3 space-y-2">' +
          '<div class="flex flex-wrap justify-between gap-2"><div class="font-semibold">#' +
          o.id +
          " " +
          escapeHtml(cn("symbol", o.symbol)) +
          " · " +
          escapeHtml(cn("observation_stage", o.stage)) +
          ' · <span class="badge badge-gray">' +
          escapeHtml(cn("observation_status", o.status)) +
          "</span></div><div class=\"label num\">" +
          escapeHtml((o.created_at || "").replace("T", " ").slice(0, 19)) +
          "</div></div>" +
          '<div class="text-body">4H ' +
          escapeHtml(cn("h4_cycle", o.h4_cycle, "—")) +
          " / " +
          escapeHtml(cn("h4_bias", o.h4_bias, "—")) +
          " · 剧本 " +
          escapeHtml(cn("setup_type", o.setup_type, "—")) +
          " · 方向 " +
          escapeHtml(cn("direction", o.direction, "—")) +
          "</div>" +
          '<div class="label">拟定价位：入场 ' +
          num(o.ref_price, 2) +
          " · 止损 " +
          num(o.sl_price, 2) +
          " · 止盈 " +
          num(o.tp_price, 2) +
          " · 计划净盈亏比 " +
          num(o.planned_rr, 2) +
          "</div>" +
          "<div>不符原因：" +
          escapeHtml(o.unmet_reason || "—") +
          "</div>" +
          "<div class=\"label\">后续关注：" +
          escapeHtml(o.watch_trigger_note || "—") +
          "</div>" +
          "<div class=\"label\">事后复盘：" +
          escapeHtml(o.review_note || "—") +
          "</div>" +
          '<div class="flex flex-wrap gap-2">' +
          (o.status === "WATCHING"
            ? '<button class="btn btn-primary" data-obs-act="activate" data-id="' +
              o.id +
              '">重新载入流水线</button>'
            : "") +
          '<button class="btn" data-obs-act="review" data-id="' +
          o.id +
          '">复盘/标记失效</button>' +
          '<button class="btn btn-danger" data-obs-act="delete" data-id="' +
          o.id +
          '">删除</button>' +
          "</div></div>"
        );
      })
      .join("");
    root.querySelectorAll("[data-obs-act]").forEach((btn) => {
      btn.addEventListener("click", () =>
        handleObsAction(btn.getAttribute("data-obs-act"), Number(btn.getAttribute("data-id")))
      );
    });
  }

  function handleObsAction(act, id) {
    const obs = state.observations.find((o) => o.id === id);
    if (!obs) return;
    if (act === "activate") {
      api("/api/observations/" + id + "/activate", { method: "POST" })
        .then(async (data) => {
          toast(data.message || "已激活", "ok");
          await restoreWorkflowFromActive();
          switchTab("workflow");
          refreshStatus();
        })
        .catch((e) => toast(e.message || "激活失败", "err"));
    } else if (act === "review") {
      openModal({
        title: "复盘 / 标记失效",
        bodyHtml:
          '<div class="space-y-3"><div><div class="label mb-1">状态</div><select id="modal-status"><option value="WATCHING">持续观察中</option><option value="EXPIRED">已失效放弃</option></select></div>' +
          '<div><div class="label mb-1">后续关注条件</div><textarea id="modal-trigger">' +
          escapeHtml(obs.watch_trigger_note || "") +
          '</textarea></div><div><div class="label mb-1">事后验证复盘备注</div><textarea id="modal-note">' +
          escapeHtml(obs.review_note || "") +
          "</textarea></div></div>",
        confirmText: "保存",
        onConfirm: async () => {
          try {
            await api("/api/observations/" + id, {
              method: "PUT",
              body: JSON.stringify({
                status: $("modal-status").value,
                watch_trigger_note: $("modal-trigger").value.trim() || null,
                review_note: $("modal-note").value.trim() || null,
              }),
            });
            toast("已更新", "ok");
            refreshObservations();
            refreshStatus();
            return true;
          } catch (e) {
            toast(e.message || "失败", "err");
            return false;
          }
        },
      });
      setTimeout(() => {
        if ($("modal-status")) $("modal-status").value = obs.status === "EXPIRED" ? "EXPIRED" : "WATCHING";
      }, 0);
    } else if (act === "delete") {
      openModal({
        title: "删除观察单",
        bodyHtml: "<div>确认删除观察单 #" + id + " 吗？</div>",
        confirmText: "确认删除",
        danger: true,
        onConfirm: async () => {
          try {
            await api("/api/observations/" + id, { method: "DELETE" });
            toast("已删除", "ok");
            refreshObservations();
            refreshStatus();
            return true;
          } catch (e) {
            toast(e.message || "失败", "err");
            return false;
          }
        },
      });
    }
  }

  async function refreshWatchLogs() {
    try {
      const data = await api("/api/watch-logs?days=30");
      state.watchLogs = data.items || [];
      renderWatchLogs();
    } catch (e) {
      toast(e.message || "加载盘前日志失败", "err");
    }
  }

  function renderWatchLogs() {
    const root = $("watch-list");
    if (!state.watchLogs.length) {
      root.innerHTML = '<div class="label">近 30 日暂无记录</div>';
      return;
    }
    root.innerHTML = state.watchLogs
      .map((w) => {
        const id = "watch-detail-" + w.id;
        return (
          '<div class="panel p-3">' +
          '<button type="button" class="w-full text-left" data-toggle="' +
          id +
          '"><div class="flex justify-between gap-2"><div class="font-semibold">' +
          escapeHtml(w.trade_date || "") +
          " · " +
          escapeHtml(cn("symbol", w.symbol, w.symbol || "—")) +
          " · " +
          escapeHtml(cn("h4_cycle", w.h4_cycle, "—")) +
          " / " +
          escapeHtml(cn("h4_bias", w.h4_bias, "—")) +
          '</div><div class="label">' +
          escapeHtml(cn("source_type", w.source_type, w.source_type || "")) +
          "</div></div>" +
          '<div class="label mt-1">' +
          escapeHtml(w.watch_note || w.d1_key_levels || "点击展开详情") +
          "</div></button>" +
          '<div id="' +
          id +
          '" class="hidden mt-2 text-body space-y-1">' +
          "<div>盘前净值：" +
          num(w.pre_market_equity, 2) +
          "</div>" +
          "<div>1D 关键位：" +
          escapeHtml(w.d1_key_levels || "—") +
          "</div>" +
          "<div>宏观：" +
          (Number(w.macro_event_flag) === 1 ? "有高危事件" : "无") +
          " " +
          escapeHtml(w.macro_event_note || "") +
          "</div>" +
          "<div>控制点 (POC)：" +
          num(w.poc_price, 2) +
          " · 筹码密集峰 (HVN)：" +
          escapeHtml(w.hvn_levels || "—") +
          " · 筹码真空带 (LVN)：" +
          escapeHtml(w.lvn_levels || "—") +
          "</div>" +
          "<div>观察区：" +
          (Number(w.in_watch_zone) === 1 ? "是" : "否") +
          " · 持仓量 (OI) 趋势：" +
          escapeHtml(cn("oi_trend", w.oi_trend, "—")) +
          " · 主动买卖净差 (CVD)：" +
          escapeHtml(cn("cvd_status", w.cvd_status, "—")) +
          "</div>" +
          "<div>最新价 " +
          num(w.last_price, 2) +
          " · 资金费率 " +
          (w.funding_rate != null ? (Number(w.funding_rate) * 100).toFixed(4) + "%" : "—") +
          "</div>" +
          "<div>笔记：" +
          escapeHtml(w.watch_note || "—") +
          "</div>" +
          "</div></div>"
        );
      })
      .join("");
    root.querySelectorAll("[data-toggle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const el = $(btn.getAttribute("data-toggle"));
        if (el) el.classList.toggle("hidden");
      });
    });
  }

  function openAddWatchModal() {
    openModal({
      title: "补录当日盘前笔记",
      bodyHtml:
        '<div class="space-y-3">' +
        '<div><div class="label mb-1">标的</div><select id="modal-symbol">' +
        SYMBOLS.map(
          (s) => '<option value="' + s + '">' + escapeHtml(cn("symbol", s)) + "</option>"
        ).join("") +
        '</select></div><div><div class="label mb-1">交易日</div><input id="modal-date" type="date" value="' +
        shanghaiDate() +
        '" /></div>' +
        '<div><div class="label mb-1">盘前净值</div><input id="modal-equity" type="number" step="any" value="' +
        (state.config ? state.config.equity_usdt : "") +
        '" /></div>' +
        '<div><div class="label mb-1">1D 关键位</div><input id="modal-d1" type="text" /></div>' +
        '<div><div class="label mb-1">看盘笔记</div><textarea id="modal-note"></textarea></div>' +
        "</div>",
      confirmText: "保存补录",
      onConfirm: async () => {
        try {
          await api("/api/watch-logs", {
            method: "POST",
            body: JSON.stringify({
              trade_date: $("modal-date").value || shanghaiDate(),
              symbol: $("modal-symbol").value,
              pre_market_equity:
                $("modal-equity").value === "" ? null : Number($("modal-equity").value),
              d1_key_levels: $("modal-d1").value.trim() || null,
              watch_note: $("modal-note").value.trim() || null,
              h4_cycle: "TRADING_RANGE",
              h4_bias: "NEUTRAL",
            }),
          });
          toast("已补录", "ok");
          refreshWatchLogs();
          return true;
        } catch (e) {
          toast(e.message || "失败", "err");
          return false;
        }
      },
    });
  }

  /* ---------------- analytics / config ---------------- */
  async function refreshAnalyticsAndConfig() {
    try {
      const [analytics, config] = await Promise.all([
        api("/api/analytics"),
        api("/api/config"),
      ]);
      state.analytics = analytics;
      state.config = config;
      renderAnalytics();
      renderConfigForm();
    } catch (e) {
      toast(e.message || "加载统计失败", "err");
    }
  }

  function renderAnalytics() {
    const a = state.analytics;
    if (!a) return;
    const p = a.progress_50 || {};
    $("analytics-progress").innerHTML =
      '<div class="label mb-1">已平仓 ' +
      Number(p.closed_count || 0) +
      " / 50 · 剩余 " +
      Number(p.remaining || 0) +
      '</div><div class="progress-track"><div class="progress-fill ok" style="width:' +
      ((p.progress_ratio || 0) * 100).toFixed(1) +
      '%"></div></div>';

    const cards = [
      ["总笔数", a.total_trades],
      ["合规率", pct(a.compliance_rate)],
      ["违规率", pct(a.violation_rate)],
      ["胜率", pct(a.win_rate)],
      ["平均盈亏 R", num(a.avg_net_r, 2)],
      ["净期望值 R", num(a.expectancy_r, 2)],
    ];
    $("analytics-kpis").innerHTML = cards
      .map(
        ([k, v]) =>
          '<div class="panel p-3"><div class="label">' +
          k +
          '</div><div class="core-num">' +
          escapeHtml(String(v)) +
          "</div></div>"
      )
      .join("");

    drawEquityCurve(a.equity_curve || []);

    function summaryTable(rows, titleKey) {
      return (
        '<table class="table"><thead><tr><th>' +
        titleKey +
        "</th><th>笔数</th><th>胜率</th><th>平均净 R</th><th>期望 R</th></tr></thead><tbody>" +
        (rows || [])
          .map((r) => {
            return (
              "<tr><td>" +
              escapeHtml(r.label || cn(titleKey === "剧本" ? "setup_type" : "session_tag", r.key, r.key)) +
              "</td><td class='num'>" +
              r.trade_count +
              "</td><td class='num'>" +
              pct(r.win_rate) +
              "</td><td class='num'>" +
              num(r.avg_net_r, 2) +
              "</td><td class='num'>" +
              num(r.expectancy_r, 2) +
              "</td></tr>"
            );
          })
          .join("") +
        "</tbody></table>"
      );
    }

    const b1 = (a.b1_vs_b2 && a.b1_vs_b2.B1) || {};
    const b2 = (a.b1_vs_b2 && a.b1_vs_b2.B2) || {};
    $("analytics-b1b2").innerHTML =
      '<table class="table"><thead><tr><th>剧本</th><th>笔数</th><th>胜率</th><th>平均净 R</th></tr></thead><tbody>' +
      ["B1", "B2"]
        .map((k) => {
          const row = k === "B1" ? b1 : b2;
          return (
            "<tr><td>" +
            (k === "B1" ? cn("setup_type", "SETUP_B1_WITH_BIAS") : cn("setup_type", "SETUP_B2_COUNTER_BIAS")) +
            "</td><td class='num'>" +
            Number(row.trade_count || 0) +
            "</td><td class='num'>" +
            pct(row.win_rate) +
            "</td><td class='num'>" +
            num(row.avg_net_r, 2) +
            "</td></tr>"
          );
        })
        .join("") +
      "</tbody></table>";

    const withClx = (a.clx_compare && a.clx_compare.with_clx) || {};
    const withoutClx = (a.clx_compare && a.clx_compare.without_clx) || {};
    $("analytics-clx").innerHTML =
      '<table class="table"><thead><tr><th>分组</th><th>笔数</th><th>胜率</th><th>平均净 R</th></tr></thead><tbody>' +
      [
        ["带高潮量 (CLX) 加分", withClx],
        ["无高潮量 (CLX)", withoutClx],
      ]
        .map(
          ([lab, row]) =>
            "<tr><td>" +
            lab +
            "</td><td class='num'>" +
            Number(row.trade_count || 0) +
            "</td><td class='num'>" +
            pct(row.win_rate) +
            "</td><td class='num'>" +
            num(row.avg_net_r, 2) +
            "</td></tr>"
        )
        .join("") +
      "</tbody></table>";

    $("analytics-dims").innerHTML = [
      ["按剧本", a.by_setup, "setup_type"],
      ["按时段", a.by_session, "session_tag"],
      ["按方向", a.by_direction, "direction"],
      ["按离场触发", a.by_exit_trigger, "exit_trigger"],
    ]
      .map(([title, rows, cat]) => {
        return (
          '<div class="panel p-3"><div class="font-semibold mb-2">' +
          title +
          '</div><table class="table"><thead><tr><th>分组</th><th>笔数</th><th>胜率</th><th>平均净 R</th></tr></thead><tbody>' +
          (rows || [])
            .map((r) => {
              return (
                "<tr><td>" +
                escapeHtml(r.label || cn(cat, r.key, r.key || "未记录")) +
                "</td><td class='num'>" +
                r.trade_count +
                "</td><td class='num'>" +
                pct(r.win_rate) +
                "</td><td class='num'>" +
                num(r.avg_net_r, 2) +
                "</td></tr>"
              );
            })
            .join("") +
          "</tbody></table></div>"
        );
      })
      .join("");
  }

  function drawEquityCurve(points) {
    const canvas = $("equity-canvas");
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#0B0E11";
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = "#2A3444";
    ctx.strokeRect(0.5, 0.5, w - 1, h - 1);
    if (!points.length) {
      ctx.fillStyle = "#9CA3AF";
      ctx.font = "14px sans-serif";
      ctx.fillText("暂无已平仓记录，曲线为空", 24, h / 2);
      return;
    }
    const ys = points.map((p) => Number(p.cumulative_net_r || 0));
    const minY = Math.min(0, ...ys);
    const maxY = Math.max(0, ...ys);
    const span = maxY - minY || 1;
    const pad = 20;
    const xAt = (i) => pad + (i * (w - pad * 2)) / Math.max(points.length - 1, 1);
    const yAt = (v) => h - pad - ((v - minY) / span) * (h - pad * 2);
    ctx.strokeStyle = "#2A3444";
    ctx.beginPath();
    ctx.moveTo(pad, yAt(0));
    ctx.lineTo(w - pad, yAt(0));
    ctx.stroke();
    ctx.strokeStyle = "#38BDF8";
    ctx.lineWidth = 2;
    ctx.beginPath();
    points.forEach((p, i) => {
      const x = xAt(i);
      const y = yAt(Number(p.cumulative_net_r || 0));
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  function renderConfigForm() {
    const c = state.config || {};
    $("config-form").innerHTML = [
      cfgInput("equity_usdt", "账户净值 USDT", c.equity_usdt),
      cfgInput("usd_cny_rate", "汇率（人民币 / 美元）", c.usd_cny_rate),
      cfgSelect("risk_mode", "风险模式", c.risk_mode, [
        ["PERCENT", cn("risk_mode", "PERCENT")],
        ["FIXED_USDT", cn("risk_mode", "FIXED_USDT")],
      ]),
      cfgInput("risk_pct", "默认单笔风险比例", c.risk_pct),
      cfgInput("risk_fixed_usdt", "固定风险额 USDT", c.risk_fixed_usdt),
      cfgInput("daily_loss_limit_pct", "日熔断比例", c.daily_loss_limit_pct),
      cfgInput("fee_rate_roundtrip", "双边费率磨损", c.fee_rate_roundtrip),
      cfgInput("default_mmr", "维持保证金率 (MMR)", c.default_mmr),
      cfgInput("main_ratio", "主线比例", c.main_ratio),
      cfgSelect("is_dst", "冬夏令时", String(c.is_dst || 0), [
        ["0", "冬令时"],
        ["1", "夏令时"],
      ]),
      cfgSelect("block_b1_in_strong_trend", "强趋势禁 B1", String(c.block_b1_in_strong_trend ?? 1), [
        ["1", "启用"],
        ["0", "关闭"],
      ]),
      cfgSelect("okx_mode", "运行模式", c.okx_mode || "READ_ONLY", [
        ["READ_ONLY", cn("okx_mode", "READ_ONLY")],
        ["DEMO", cn("okx_mode", "DEMO")],
        ["LIVE", cn("okx_mode", "LIVE")],
      ]),
    ].join("");

    const s = state.status || {};
    $("config-keys").innerHTML =
      "<div>OKX API 密钥配置状态：" +
      (s.okx_api_configured ? '<span class="text-up">已在服务器 .env 配置</span>' : '<span class="text-warn">未配置（只读行情仍可用；模拟盘/实盘私有接口不可用）</span>') +
      "</div><div class=\"label mt-1\">密钥不会回传到前端。实盘环境开关：" +
      (s.okx_allow_live ? "已允许" : "未允许（OKX_ALLOW_LIVE）") +
      "</div>";
  }

  function cfgInput(key, label, value) {
    return (
      '<div><div class="label mb-1">' +
      escapeHtml(label) +
      '</div><input data-cfg="' +
      key +
      '" type="number" step="any" value="' +
      (value != null ? value : "") +
      '" /></div>'
    );
  }

  function cfgSelect(key, label, value, options) {
    return (
      '<div><div class="label mb-1">' +
      escapeHtml(label) +
      '</div><select data-cfg="' +
      key +
      '">' +
      options
        .map(
          ([v, lab]) =>
            '<option value="' +
            v +
            '"' +
            (String(value) === String(v) ? " selected" : "") +
            ">" +
            escapeHtml(lab) +
            "</option>"
        )
        .join("") +
      "</select></div>"
    );
  }

  async function saveConfig() {
    const payload = {};
    document.querySelectorAll("[data-cfg]").forEach((el) => {
      const key = el.getAttribute("data-cfg");
      let val = el.value;
      if (["is_dst", "block_b1_in_strong_trend"].includes(key)) val = Number(val);
      else if (key === "okx_mode" || key === "risk_mode") val = val;
      else val = val === "" ? null : Number(val);
      payload[key] = val;
    });
    try {
      state.config = await api("/api/config", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      toast("配置已保存", "ok");
      await refreshStatus();
      renderConfigForm();
    } catch (e) {
      toast(e.message || "保存失败", "err");
    }
  }

  /* ---------------- modal helpers ---------------- */
  function openModal({ title, bodyHtml, confirmText, danger, onConfirm, onOpen }) {
    const root = $("modal-root");
    root.className = "modal-mask";
    root.innerHTML =
      '<div class="modal">' +
      '<div class="flex justify-between items-center mb-3"><div class="font-semibold text-white text-[16px]">' +
      escapeHtml(title || "") +
      '</div><button type="button" class="btn" id="modal-cancel">关闭</button></div>' +
      '<div class="mb-4">' +
      bodyHtml +
      "</div>" +
      '<div class="flex justify-end gap-2"><button type="button" class="btn" id="modal-cancel-2">取消</button>' +
      '<button type="button" class="btn ' +
      (danger ? "btn-danger" : "btn-primary") +
      '" id="modal-ok">' +
      escapeHtml(confirmText || "确认") +
      "</button></div></div>";
    const close = () => {
      root.className = "hidden";
      root.innerHTML = "";
    };
    $("modal-cancel").onclick = close;
    $("modal-cancel-2").onclick = close;
    $("modal-ok").onclick = async () => {
      if (!onConfirm) return close();
      const ok = await onConfirm();
      if (ok !== false) close();
    };
    if (typeof onOpen === "function") onOpen();
  }

  function promptModal({ title, message, placeholder, danger, confirmText }) {
    return new Promise((resolve) => {
      openModal({
        title,
        bodyHtml:
          '<div class="space-y-2"><div class="text-body">' +
          escapeHtml(message || "") +
          '</div><input id="modal-prompt" type="text" placeholder="' +
          escapeHtml(placeholder || "") +
          '" /></div>',
        confirmText: confirmText || "确认",
        danger,
        onConfirm: async () => {
          const v = $("modal-prompt").value;
          resolve(v);
          return true;
        },
      });
      const cancel = () => resolve(null);
      $("modal-cancel").addEventListener("click", cancel);
      $("modal-cancel-2").addEventListener("click", cancel);
    });
  }

  function openViolationModal() {
    openModal({
      title: "违规报备通道",
      danger: true,
      confirmText: "确认强行记录为违规单",
      bodyHtml:
        '<div class="space-y-3 text-body">' +
        '<div class="text-down">警告：该通道将永久标记为违规，禁止洗白，并计入连续违规 24 小时停盘计数。</div>' +
        '<div><div class="label mb-1">违规原因（必填）</div><textarea id="modal-violation" placeholder="说明为何强行记录"></textarea></div>' +
        "</div>",
      onConfirm: async () => {
        const reason = ($("modal-violation").value || "").trim();
        if (!reason) {
          toast("必须填写违规原因", "err");
          return false;
        }
        state.step2.violation_reason = reason;
        await submitStep2(true);
        return true;
      },
    });
  }

  /* ---------------- workflow restore ---------------- */
  async function restoreWorkflowFromActive() {
    const data = await api("/api/workflow/active");
    if (!data.active) {
      state.workflow = null;
      state.dailyWatch = null;
      state.maxStep = 1;
      state.viewStep = 1;
      bindStep1Form();
      setViewStep(1);
      return;
    }
    state.workflow = data.workflow;
    state.dailyWatch = data.daily_watch;
    const wf = data.workflow || {};
    const watch = data.daily_watch || {};
    state.step1 = {
      ...blankStep1(),
      symbol: wf.symbol || watch.symbol || "BTC-USDT-SWAP",
      trade_date: watch.trade_date || shanghaiDate(),
      pre_market_equity: watch.pre_market_equity,
      macro_event_flag: Number(watch.macro_event_flag || 0),
      macro_event_note: watch.macro_event_note || "",
      d1_key_levels: watch.d1_key_levels || "",
      h4_cycle: watch.h4_cycle || "TRADING_RANGE",
      h4_bias: watch.h4_bias || "NEUTRAL",
      poc_price: watch.poc_price,
      hvn_levels: watch.hvn_levels || "",
      lvn_levels: watch.lvn_levels || "",
      in_watch_zone: Number(watch.in_watch_zone || 0),
      h1_gap_status: watch.h1_gap_status || "",
      oi_trend: watch.oi_trend || "",
      cvd_status: watch.cvd_status || "",
      last_price: watch.last_price,
      funding_rate: watch.funding_rate,
      open_interest: watch.open_interest,
      ct_val: watch.ct_val,
      watch_note: watch.watch_note || "",
    };
    state.step2 = {
      ...blankStep2(),
      setup_type: wf.setup_type || "SETUP_A_PULLBACK",
      direction: wf.direction || "LONG",
      gate_checks: wf.gate_checks || {},
      clx_bonus: Number(wf.clx_bonus || 0),
      strong_trend_relax_rr: Number(wf.strong_trend_relax_rr || 0),
      violation_override: !!Number(wf.is_violation_override || 0),
      violation_reason: wf.violation_reason || "",
    };
    const snap = wf.calc_snapshot || {};
    state.step3 = {
      ...blankStep3(),
      order_type: wf.order_type || "STOP_BREAKOUT",
      sl_anchor_type: wf.sl_anchor_type || "SIGNAL_BAR",
      risk_mode: wf.risk_mode || (state.config && state.config.risk_mode) || "PERCENT",
      risk_value:
        wf.risk_value != null
          ? wf.risk_value
          : state.config
          ? state.config.risk_mode === "FIXED_USDT"
            ? state.config.risk_fixed_usdt
            : state.config.risk_pct
          : null,
      entry_price: wf.entry_price != null ? wf.entry_price : snap.entry_price,
      sl_price: wf.sl_price != null ? wf.sl_price : snap.sl_price,
      tp_price: wf.tp_price != null ? wf.tp_price : snap.tp_price,
    };
    state.sizing = snap || null;
    state.maxStep = Math.max(1, Number(wf.current_step || 1));
    bindStep1Form();
    setViewStep(state.maxStep);
  }

  async function resetWorkflow() {
    try {
      const data = await api("/api/workflow/reset", { method: "POST", body: "{}" });
      toast(data.message || "已重置", "ok");
      state.workflow = null;
      state.dailyWatch = null;
      state.sizing = null;
      state.maxStep = 1;
      state.step1 = blankStep1();
      state.step2 = blankStep2();
      state.step3 = blankStep3();
      if (state.config) {
        state.step1.pre_market_equity = state.config.equity_usdt;
        state.step3.risk_mode = state.config.risk_mode;
        state.step3.risk_value =
          state.config.risk_mode === "FIXED_USDT"
            ? state.config.risk_fixed_usdt
            : state.config.risk_pct;
      }
      bindStep1Form();
      setViewStep(1);
      refreshStatus();
    } catch (e) {
      toast(e.message || "重置失败", "err");
    }
  }

  async function refreshStatus() {
    try {
      state.status = await api("/api/status");
      renderTopbar();
      renderRiskSummary();
    } catch (e) {
      toast(e.message || "状态刷新失败", "err");
    }
  }

  async function exportFile(kind) {
    try {
      const res = await fetch(kind === "csv" ? "/api/export/csv" : "/api/export/xlsx");
      if (!res.ok) throw new Error("导出失败");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = kind === "csv" ? "交易台账.csv" : "交易台账.xlsx";
      a.click();
      URL.revokeObjectURL(url);
      toast("导出完成", "ok");
    } catch (e) {
      toast(e.message || "导出失败", "err");
    }
  }

  /* ---------------- events ---------------- */
  function bindEvents() {
    document.querySelectorAll("[data-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
    });
    document.querySelectorAll("[data-obs-sub]").forEach((btn) => {
      btn.addEventListener("click", () => switchObsSub(btn.getAttribute("data-obs-sub")));
    });
    $("obs-capsule").addEventListener("click", () => {
      switchTab("observations");
      switchObsSub("obs");
    });
    $("btn-reset-workflow").addEventListener("click", resetWorkflow);
    $("btn-sync-market").addEventListener("click", syncMarket);
    $("btn-step1-next").addEventListener("click", submitStep1);
    $("btn-step2-next").addEventListener("click", () => submitStep2(false));
    $("btn-violation").addEventListener("click", openViolationModal);
    $("btn-step3-next").addEventListener("click", submitStep3);
    $("btn-step4-exec").addEventListener("click", submitStep4);
    $("btn-fill-last").addEventListener("click", () => {
      const last =
        state.step1.last_price != null
          ? state.step1.last_price
          : state.market
          ? state.market.last_price
          : null;
      if (last == null) {
        toast("请先同步行情", "err");
        return;
      }
      state.step3.entry_price = last;
      $("s3-entry").value = last;
      schedulePreview();
    });
    ["s3-entry", "s3-sl", "s3-tp", "s3-risk-value"].forEach((id) => {
      $(id).addEventListener("input", schedulePreview);
    });
    $("s2-relax").addEventListener("change", (e) => {
      state.step2.strong_trend_relax_rr = e.target.checked ? 1 : 0;
    });
    $("s2-clx").addEventListener("change", (e) => {
      state.step2.clx_bonus = e.target.checked ? 1 : 0;
      updateGateProgressUI();
    });
    $("s1-macro").addEventListener("change", () => {
      state.step1.macro_event_flag = $("s1-macro").checked ? 1 : 0;
      renderRiskSummary();
    });
    $("s1-watchzone").addEventListener("change", () => {
      state.step1.in_watch_zone = $("s1-watchzone").checked ? 1 : 0;
      renderRiskSummary();
    });
    document.querySelectorAll("[data-obs-stage]").forEach((btn) => {
      btn.addEventListener("click", () => openObservationModal(btn.getAttribute("data-obs-stage")));
    });
    $("btn-refresh-positions").addEventListener("click", refreshPositionsAndTrades);
    $("btn-export-csv").addEventListener("click", () => exportFile("csv"));
    $("btn-export-xlsx").addEventListener("click", () => exportFile("xlsx"));
    $("btn-add-watch").addEventListener("click", openAddWatchModal);
    $("btn-save-config").addEventListener("click", saveConfig);
    if ($("btn-audit-equity")) {
      $("btn-audit-equity").addEventListener("click", runAuditEquity);
    }
    if ($("btn-audit-positions")) {
      $("btn-audit-positions").addEventListener("click", runAuditPositions);
    }
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) stopPositionPolling();
      else if (state.tab === "positions") syncPositionPolling();
    });
  }

  async function boot() {
    bindEvents();
    renderTradeFilters();
    renderObsFilters();
    renderStepProgress();
    try {
      state.config = await api("/api/config");
      state.step1.pre_market_equity = state.config.equity_usdt;
      state.step3.risk_mode = state.config.risk_mode || "PERCENT";
      state.step3.risk_value =
        state.config.risk_mode === "FIXED_USDT"
          ? state.config.risk_fixed_usdt
          : state.config.risk_pct;
      await refreshStatus();
      await restoreWorkflowFromActive();
      bindStep1Form();
      const bootTab = new URLSearchParams(location.search).get("tab") || "workflow";
      switchTab(["workflow", "positions", "observations", "analytics"].includes(bootTab) ? bootTab : "workflow");
    } catch (e) {
      toast(e.message || "初始化失败", "err");
    }
    state.statusTimer = setInterval(refreshStatus, 60000);
    state.clockTimer = setInterval(() => {
      if (state.status) {
        $("clock-display").textContent = shanghaiNowText();
      }
    }, 1000);
  }

  boot();
})();
