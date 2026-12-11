# OKX 交易纪律与仓位终端 V4.5

看盘、开单、监控、复盘一体化的本地轻量终端。默认只读，不自动交易。

## 目录说明

- `main.py`：FastAPI 接口与四步流水线
- `database.py`：SQLite 表结构（WAL + 外键）
- `risk_engine.py`：时段、算仓、门禁、规则灯
- `okx_client.py`：OKX 行情与受模式保护的私有接口
- `audit_engine.py`：只读实盘稽核（校准净值、野单、强平价）
- `analytics.py`：50 笔统计与中文导出
- `scripts/migrate_v40.py`：从 V4.0 旧库无损迁移
- `static/`：全中文暗色桌面前端
- `tests/`：自动化测试
- `backups/`：旧库备份与迁移报告

## 从 `/workspace/okx-accept` 迁移旧库

```bash
cd /workspace/okx-v45
.venv/bin/python scripts/migrate_v40.py \
  --source /workspace/okx-accept/trading_journal.db \
  --target /workspace/okx-v45/trading_journal.db \
  --backup-dir /workspace/okx-v45/backups
```

迁移会先备份源库，再写入新表。配置中的百分数（如 `0.5`）会换算为小数（`0.005`）。交易表与盘前表按字段映射导入。

## 环境变量（`.env`）

复制 `.env.example` 为 `.env`：

```bash
OKX_API_KEY=
OKX_SECRET_KEY=
OKX_PASSPHRASE=
OKX_ALLOW_LIVE=false
APP_HOST=127.0.0.1
APP_PORT=8000
```

安全说明：

1. **只读预览模式（默认）**：可同步公开行情；本地登记开仓；禁止发单、改单、平仓。
2. **模拟盘模式**：私有请求自动带 `x-simulated-trading: 1`，只打模拟盘。
3. **实盘模式**：必须同时满足
   - `.env` 中 `OKX_ALLOW_LIVE=true`
   - 配置表 `okx_mode=LIVE`
   - 接口传入匹配的 `live_confirm_symbol`（如 `BTC-USDT-SWAP`）
4. 只读稽核仅在填写 API 密钥后可用；未配置时返回中文提示，且**不会改净值**。
5. 切勿把真实密钥提交到仓库。

## 本地启动

```bash
cd /workspace/okx-v45
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

浏览器打开：`http://127.0.0.1:8000`

运行测试：

```bash
.venv/bin/pytest -v
```

## 每日看盘开单标准操作流

1. 打开「看盘与开单流水线」，确认顶栏净值、日熔断、时段与运行模式。
2. **第 1 步**：选标的，同步 OKX 行情与费率，按 1D → 4H → 1H 填写看盘结论；条件不符可存为观察单。
3. **第 2 步**：选择剧本与方向，勾满四层开单理由；未过门禁可存观察单，或走违规报备（永久违规，禁止洗白）。
4. **第 3 步**：确认下单点与止损锚点，实时算仓；盈亏比或张数不达标不可进入执行，可存观察单。
5. **第 4 步**：速抄参数后登记/下单（只读仅登记）。
6. 切到「实时持仓与交易台账」：有持仓时每 5 秒刷新规则灯；按纪律移动止损、主线止盈、减半或结单。
7. 可用「OKX 实盘只读稽核」校准净值、核查野单与强平价（需密钥；默认不要开实盘）。
8. 收盘后在「50 笔统计与全局配置」复盘，并按需导出中文 CSV/Excel。

## 收益与风控口径

统一使用 USDT、人民币 (CNY) 与净 R。不展示、不计算杠杆收益率%。
