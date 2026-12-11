/* 全中文映射字典：页面展示一律走 CN_MAP / cn()，数据库枚举键保持英文。 */
(function (global) {
  const CN_MAP = {
    okx_mode: {
      READ_ONLY: "只读预览模式",
      DEMO: "模拟盘模式",
      LIVE: "实盘模式",
    },
    symbol: {
      "BTC-USDT-SWAP": "BTC 永续",
      "ETH-USDT-SWAP": "ETH 永续",
      "SOL-USDT-SWAP": "SOL 永续",
    },
    direction: {
      LONG: "做多",
      SHORT: "做空",
    },
    session_tag: {
      EU_US: "欧美主攻时段",
      ASIA: "亚盘观察时段",
      LOW_LIQ: "低流动性禁区",
      TRANSITION: "常规过渡时段",
    },
    h4_cycle: {
      STRONG_TREND: "单边强突破",
      NARROW_CHANNEL: "窄通道",
      WIDE_CHANNEL: "宽通道",
      TRADING_RANGE: "震荡区间",
    },
    h4_bias: {
      BULL: "偏多",
      BEAR: "偏空",
      NEUTRAL: "震荡",
    },
    oi_trend: {
      UP: "上升",
      DOWN: "下降",
      FLAT: "持平",
    },
    cvd_status: {
      ALIGNED: "同向同步",
      DIVERGENCE: "背离",
      NEUTRAL: "中性",
    },
    setup_type: {
      SETUP_A_PULLBACK: "剧本A·顺势回踩",
      SETUP_B1_WITH_BIAS: "剧本B1·震荡顺背景",
      SETUP_B2_COUNTER_BIAS: "剧本B2·震荡逆背景·中轨全平",
      NON_STANDARD: "非标准计划外",
      SETUP_B_FAKEOUT: "剧本B·假突破(旧)",
      OTHER: "其他",
    },
    order_type: {
      STOP_BREAKOUT: "止损突破单",
      MARKET_CLOSE: "15 分钟收盘市价单",
    },
    sl_anchor_type: {
      SIGNAL_BAR: "信号 K 极值外侧",
      SWING_POINT: "回调波段极值外侧",
      FAKEOUT_WICK: "假突破针尖外侧",
    },
    compliance_status: {
      COMPLIANT: "合规",
      VIOLATION: "违规",
    },
    trade_status: {
      OPEN: "持仓中",
      CLOSED: "已平仓",
    },
    observation_stage: {
      STEP1_WATCH: "第 1 步·看盘",
      STEP2_GATE: "第 2 步·门禁",
      STEP3_CALC: "第 3 步·算仓",
    },
    observation_status: {
      WATCHING: "持续观察中",
      PROMOTED: "已转入执行",
      EXPIRED: "已失效放弃",
    },
    exit_trigger: {
      TP_FRONT_RUN: "目标止盈",
      TRAILING_MAJOR_HL_LH: "移动止损",
      HARD_STOP_LOSS: "硬止损触发",
      TIME_STOP_6_8_BARS: "时间止损",
      VOLUME_FALSIFICATION: "反向放量吞没证伪",
      MACRO_EVENT_HEDGE: "宏观事件避险",
      EMOTIONAL_MANUAL: "情绪违规平仓",
      BREAKEVEN_RUNNER: "支线保本",
    },
    rule_light_level: {
      green: "badge-green",
      yellow: "badge-yellow",
      red: "badge-red",
      gray: "badge-gray",
    },
    risk_mode: {
      PERCENT: "按净值百分比",
      FIXED_USDT: "固定 USDT 金额",
    },
    source_type: {
      WORKFLOW: "流水线",
      LEGACY_V40: "旧版盘前清单",
    },
    check_source: {
      MANUAL: "[人工核对]",
      MARKET: "[盘面数据]",
      SYSTEM: "[系统算仓]",
    },
    abbrev: {
      POC: "控制点 (POC)",
      HVN: "筹码密集峰 (HVN)",
      LVN: "筹码真空带 (LVN)",
      OI: "持仓量 (OI)",
      CVD: "主动买卖净差 (CVD)",
      MM: "等距测幅 (MM)",
      CLX: "高潮量 (CLX)",
      VMA20: "20 周期均量 (VMA20)",
      MMR: "维持保证金率 (MMR)",
      MFE: "最大浮盈 (MFE)",
      MAE: "最大浮亏 (MAE)",
      PASS: "合格",
      FAIL: "不达标",
    },
    gate_layer_title: {
      1: "第一层·舞台（4H 位置与背景）",
      2: "第二层·扳机（15 分钟右侧价格行为）",
      3: "第三层·燃料（量能与资金真假）",
      4: "第四层·空间与红线（等距测幅与纪律）",
    },
    // 后端 GATE_LAYERS 固定 ID；前端用更贴合四层漏斗的中文文案，必要时按剧本切换。
    gate_item: {
      L1_SESSION: {
        source: "MANUAL",
        common: "处于活跃时段，且资金费率无同向极端拥挤",
      },
      L1_H4_CONTEXT: {
        source: "MANUAL",
        common: "4H 背景与所选剧本匹配，且无硬限制冲突",
        A: "价格到达通道沿 / 关键位 / 筹码密集峰 (HVN) 边缘或未补缺口；4H 背景支持顺势回踩",
        B: "4H 为宽通道或震荡区间；同位测试少于 3 次；背景与箱体边界逻辑匹配",
      },
      L1_NO_MACRO: {
        source: "MANUAL",
        common: "无即将公布的高危宏观事件（CPI / 非农 / 利率决议前后 30 分钟）",
      },
      L2_LEVEL: {
        source: "MARKET",
        common: "不在震荡中区或控制点 (POC) 粘合带；关键价位逻辑成立",
        A: "价格到达通道沿 / 关键位 / 筹码密集峰 (HVN) 边缘或未补缺口；同位测试少于 3 次",
        B: "箱体边界 / 关键位有效；不在震荡中区或控制点 (POC) 粘合带",
      },
      L2_TRIGGER: {
        source: "MANUAL",
        common: "入场触发形态清晰可执行；严禁左侧挂单",
        A: "严禁左侧挂单；确认缩量后 15 分钟收盘 A+ 二次进场 (H2/L2) 或突破回踩 (BOPB) 信号 K",
        B: "严禁左侧挂单；确认箱体低区只多 / 高区只空：边界外收针或大实体收回，且未触发连续 2 根放量实体收于边界外的真突破熔断",
      },
      L2_INVALIDATION: {
        source: "MANUAL",
        common: "证伪条件明确，保护止损位置不可协商",
      },
      L3_VOLUME: {
        source: "MARKET",
        common: "量价配合支持方向",
        A: "主推放量 (≥1.5×VMA20) → 回调缩量 (≤0.7×VMA20) → 信号 K 再放量，且回调未放量砸穿 20 均线",
        B: "缩量真空假突破收回，或高潮放量收回",
      },
      L3_OI_CVD: {
        source: "MARKET",
        common: "持仓量 (OI) / 主动买卖净差 (CVD) 未明显背离",
        A: "持仓量 (OI) 上升且主动买卖净差 (CVD) 同向同步（无轧空清算追多风险）",
        B: "配合持仓量 (OI) 骤降清算扫损，或主动买卖净差 (CVD) 背离",
      },
      L4_RR: {
        source: "SYSTEM",
        common: "前方距大周期/小周期等距测幅 (MM) 终点仍有充足盈利空间；扣费后净盈亏比可达剧本门槛",
      },
      L4_RISK: {
        source: "SYSTEM",
        common: "单笔风险与日熔断额度可承接；非浮亏加仓、非报复性开单",
      },
      L4_STOP: {
        source: "MANUAL",
        common: "保护止损位置不可协商，且处于可交易活跃时段",
      },
    },
  };

  function cn(category, key, fallback) {
    if (key === null || key === undefined || key === "") {
      return fallback || "未记录";
    }
    const bucket = CN_MAP[category];
    if (!bucket) return fallback != null ? fallback : String(key);
    if (Object.prototype.hasOwnProperty.call(bucket, key)) return bucket[key];
    return fallback != null ? fallback : String(key);
  }

  function gateItemText(itemId, setupType) {
    const meta = CN_MAP.gate_item[itemId];
    if (!meta) return itemId;
    const setup = String(setupType || "");
    if (setup === "SETUP_A_PULLBACK" && meta.A) return meta.A;
    if (
      (setup === "SETUP_B1_WITH_BIAS" ||
        setup === "SETUP_B2_COUNTER_BIAS" ||
        setup === "SETUP_B_FAKEOUT") &&
      meta.B
    ) {
      return meta.B;
    }
    return meta.common || itemId;
  }

  function gateItemSource(itemId) {
    const meta = CN_MAP.gate_item[itemId];
    const src = meta && meta.source ? meta.source : "MANUAL";
    return CN_MAP.check_source[src] || "[人工核对]";
  }

  function abbrev(key) {
    return CN_MAP.abbrev[key] || key;
  }

  global.CN_MAP = CN_MAP;
  global.cn = cn;
  global.gateItemText = gateItemText;
  global.gateItemSource = gateItemSource;
  global.abbrev = abbrev;
})(window);
