# 币安 U 本位本机网关

网关进程常驻本机，维护币安用户数据流和持仓标记价流。脚本和应用通过 HTTP 读取快照与变更。单独复制本目录运行时，网关从该目录的上一级读取 `.env`。

供 Agent 调用的完整接口说明见 [AGENT_API.md](AGENT_API.md)。

## 目录

- `gateway.py` 解析启动参数并初始化网关，`dashboard_config.py` 读取本机配置。
- `api/` 处理 HTTP 请求和 MCP 调用。
- `core/` 协调账户采集、刷新和变更通知。
- `exchange/` 连接币安 REST 和 WebSocket，订阅标记价。
- `records/` 管理 SQLite 缓存和历史补查。
- `trades/` 负责成交统计、复盘和邮件提醒。
- `risk/` 负责风险设置、实时风险计算和价格试算。

## 启动

使用 Python 3.10 或更高版本。在本目录运行以下命令。

```powershell
python -m pip install -r requirements.txt
python gateway.py
```

在 Windows 上也可以双击 `start_gateway.bat`。使用 `Ctrl+C` 停止前台进程。默认监听 `127.0.0.1:8766`，可用 `--port` 指定端口。

首次配置可将项目根目录的 [.env.example](../.env.example) 复制为 `.env`，用 UTF-8 明文填写。网关先查环境变量，再查这个文件。在同一来源成对填写 `BINANCE_API_KEY` 与 `BINANCE_API_SECRET`。也可以运行 `python gateway.py --configure`，将只读凭据保存到 Windows 凭据管理器。环境变量与文件均未配置时，网关依次尝试 Windows 凭据管理器中的网关专用凭据和 `BinanceHoldings/ReadOnly`。

需要新成交邮件提醒时，在项目根目录的 `.env` 或启动网关的进程环境中设置 `BINANCE_TRADE_EMAIL_USER`、`BINANCE_TRADE_EMAIL_PASSWORD` 和 `BINANCE_TRADE_EMAIL_TO`。前两项填写 SMTP 发件邮箱和邮箱授权码，收件地址可用逗号分隔。默认 SMTP 地址为 `smtp.126.com:465`，其他邮箱可设置 `BINANCE_TRADE_EMAIL_HOST` 和 `BINANCE_TRADE_EMAIL_PORT`。只有三项必填值都已设置时才会启用提醒。Windows PowerShell 示例：

```powershell
$env:BINANCE_TRADE_EMAIL_USER = 'sender@126.com'
$env:BINANCE_TRADE_EMAIL_PASSWORD = '邮箱授权码'
$env:BINANCE_TRADE_EMAIL_TO = 'receiver@example.com'
python .\gateway.py
```

发件邮箱和授权码须来自同一来源。两项都留空或收件地址为空时关闭提醒。修改配置后重启网关。只有私有流首次写入的新成交才会触发异步邮件，历史补查和重复推送会跳过。邮件包含合约、方向、数量、成交价、成交额、手续费、已实现盈亏、成交时间、订单号和成交编号。

公开和私有 WebSocket 可以通过 `data/ws-proxy.txt` 指定 HTTP CONNECT 代理，文件中填一行代理 URL。环境变量 `BINANCE_WSS_PROXY` 可覆盖该设置。

本机 Agent 可连接 `http://127.0.0.1:8766/mcp` 查询账户、委托、成交和试算。只需启动网关，升级后要重启正在运行的旧进程。 [MCP 接入和调用示例](AGENT_API.md)

## 本地接口

```powershell
Invoke-RestMethod "http://127.0.0.1:8766/health"
Invoke-RestMethod "http://127.0.0.1:8766/v1/positions"
Invoke-RestMethod "http://127.0.0.1:8766/v1/orders?symbol=BTCUSDT&period=3month"
```

| 方法与路径 | 返回内容 |
| --- | --- |
| `GET /health` | 私有流状态、最后一次用户事件和标记价时间、各快照状态 |
| `GET /v1/account` | 币安账户快照，含保证金余额、维持保证金、未实现盈亏和资产余额 |
| `GET /v1/positions` | 非零 U 本位持仓，含校准时的标记价、开仓价和仓位方向 |
| `GET /v1/live` | 同一次校准的账户与持仓、实时风险、估值基准和输入有效状态 |
| `GET /v1/symbols` | 当前可交易合约目录和有持仓或挂单的合约 |
| `GET /v1/settings`、`PUT /v1/settings` | 读取或保存看板与 Agent 共用的起始缓冲和入金线 |
| `GET /v1/scenario` | 可用于看板风险试算的账户快照 |
| `POST /v1/scenario/calculate` | 试算一个或多个价格及模拟加仓 |
| `POST /v1/scenario/path` | 试算多段价格变化和逐级模拟加仓 |
| `GET /v1/updates?cursor=…` | 共享变更流，返回更新游标、账户样本、标记价或委托成交变更通知 |
| `GET /v1/open-orders` | 普通和条件挂单，可选 `symbol` 过滤 |
| `GET /v1/orders?symbol=BTCUSDT` | 指定合约的普通和条件委托 |
| `GET /v1/trades` | U 本位逐笔成交，可选 `symbol`、分页、筛选和排序 |
| `GET /v1/trade-stats` | 从 SQLite 按北京时间及合约汇总成交额、已实现盈亏和手续费 |
| `GET /v1/review?symbol=BTCUSDT` | 看板成交复盘的订单聚合标记和净持仓曲线 |
| `POST /mcp` | MCP 工具发现和调用 |

网关启动时从缓存目录读取明文 `risk-settings.json`，保存时用临时文件原子替换。默认路径为 `data/risk-settings.json`。风险设置和 `ws-proxy.txt` 按目录共用，SQLite 缓存按 API Key 的指纹区分。切换 API Key 后如需独立的设置，可用 `--cache-dir` 指定另一个目录。单次试算和价格路径试算只影响计算结果，不会向币安提交订单。

成交页面从本机 SQLite 按页读取记录。网关通过币安收入历史发现近 3 个月的活动合约，再逐个调用必须带 `symbol` 的 U 本位成交历史接口。同步追补新增时段和缺口，补查尾部时回看约两分钟，用合约和成交 ID 去重。新的私有流成交会立即入库。委托省略 `symbol` 时汇总本机缓存，指定合约后按需补查该合约历史。成交历史查询最多使用七天窗口，单个时间段过满时会继续拆分，直到接口完整返回或状态标记为 `partial`。当前持仓、挂单和收入记录会登记活动合约，其他合约可手动查询。REST 成交和收入历史最多回溯约 3 个月。历史及统计接口支持 `period=7day`、`1month`、`3month`，默认 3 个月。

成交接口通过 `latestTradeAt` 返回所选合约和时间范围内的最新成交时间。`history.coveredRanges.trade` 和 `history.missingRanges` 返回截至 `history.checkedThrough` 的已覆盖区间和缺口。全合约覆盖取合约发现记录与已发现合约成交覆盖的交集。核对截止时间会给最新成交留出入库时间。

明细传入 `page` 或 `limit` 可启用分页，默认值为 `1` 和 `50`，每页最多 `200` 笔。可用 `side=BUY` 或 `SELL`、`sort`、`order=asc` 或 `desc`，以及 `filter.<字段>` 查询。例如 `/v1/trades?period=7day&page=1&limit=50&side=BUY`。统计使用 `bucket=day`、`week`、`month` 或 `symbol`，周从周一开始，返回 `quoteAsset`、`marginAsset` 和各扣费资产的 `fees`。这两个接口都支持 `sync=0` 只读缓存，`refresh=1` 可主动补查。

## 更新与恢复

`/v1/open-orders?refresh=1` 主动校准挂单快照。带 `refresh=1` 的成交查询和指定合约的委托查询会重查缺失区间。具体连接和排查步骤见 [本机连接与维护](../binance-web/docs/binance-local-connectivity.md)。

- 账户与持仓约每 10 秒从币安校准一次，收到余额或仓位变动时提前校准。持仓标记价按约每秒的公开流更新。
- 委托和成交随私有流事件入库。私有流正常时，挂单约每 120 秒校准，成交约每 5 分钟补查缺失时段。私有流断开时，正常 REST 响应下相应间隔缩短到约 15 秒和 30 秒。
- 网关每 30 分钟续期 listenKey，自动发送心跳，断线后退避重连。连接恢复后重新校准账户、保证金设置、挂单并补查成交。
- 查询指定合约的委托历史时，私有流重连或传入 `refresh=1` 会触发未完成委托校准。私有流连接后首次查询或扩大时间范围也会校准。网关合并历史缺口与未完成委托所在的时间段，每次最多查询七天。
- 读取 `/v1/updates` 时将上次响应的 `cursor` 用于下一次查询。首次和网关重启后会返回各频道的当前状态。安静时约 18 秒返回心跳。
- `asOf` 及记录时间使用 Unix 毫秒。`stale: true` 表示正在显示上次的读数或流还在恢复。首次快照就绪前，相应接口返回 HTTP 503。
- 缓存保存在本目录的 `data/`，同一 API Key 重启后可复用。可以用 `--cache-dir` 指定缓存目录。全合约成交从 SQLite 聚合。全合约历史仅覆盖收入记录中发现的合约及近期持仓、委托和成交合约；其他合约可手动搜索补查。

[币安 U 本位用户数据流文档](https://developers.binance.com/docs/derivatives/usds-margined-futures/user-data-streams)
