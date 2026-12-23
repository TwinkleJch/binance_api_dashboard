# 网关 Agent 调用手册

## 用途与边界

本机网关为 Agent 提供与 Web 看板对应的账户、持仓风险、价格试算、模拟加仓、委托、成交统计和成交复盘接口。接口不会下单、撤单或修改币安账户。`PUT /v1/settings` 保存看板与 Agent 共用的风险设置和本机出入金台账，不会向币安转账或提现。带 `refresh=1` 的请求会触发网关向币安读取并更新本地缓存，仍然属于读操作。

Agent 不需要接触币安 API Key 或 Secret。网关按进程环境变量、项目根目录 `.env`、Windows 凭据管理器的顺序读取 API 凭据，HTTP 响应不包含凭据。网关只监听回环地址，没有额外的 HTTP token 认证。

只做 Agent 查询时，启动网关即可，不需要启动 Web 服务。Agent 可用下列接口读取看板数据，并调用风险试算接口计算价格和模拟加仓的影响。

## 使用 MCP

先运行 `binance-gateway/start_gateway.bat`，也可以进入 `binance-gateway` 运行 `python gateway.py`。升级后请重启占用 8766 的旧网关进程。根目录的 `start_all.bat` 会复用已经响应的服务。

MCP 接入地址为 `http://127.0.0.1:8766/mcp`，传输类型选择 Streamable HTTP。在网关所在电脑的 Codex CLI 中执行以下命令，然后重新打开 Agent 会话，使其发现工具。

~~~powershell
codex mcp add binance-dashboard --url http://127.0.0.1:8766/mcp
~~~

其他本机 Agent 可使用同一个 URL。直接使用 HTTP 的脚本也可以调用下文的 `/v1/*` 接口。

| MCP 工具 | 对应接口 | 用途 |
| --- | --- | --- |
| `get_gateway_health` | `GET /health` | 网关、账户快照、私有流和行情就绪状态 |
| `get_live_overview` | `GET /v1/live` | 实时账户、持仓与风险 |
| `get_risk_settings` | `GET /v1/settings` | 查询起始缓冲和入金线 |
| `save_risk_settings` | `PUT /v1/settings` | 保存本机风险设置 |
| `list_symbols` | `GET /v1/symbols` | 合约目录 |
| `get_scenario_snapshot` | `GET /v1/scenario` | 读取试算基准与持仓方向 |
| `calculate_risk_scenario` | `POST /v1/scenario/calculate` | 调价和模拟加仓 |
| `calculate_risk_path` | `POST /v1/scenario/path` | 分步调价与逐级加仓 |
| `get_open_orders` | `GET /v1/open-orders` | 当前普通和条件委托 |
| `get_order_history` | `GET /v1/orders` | 委托历史 |
| `query_trades` | `GET /v1/trades` | 分页、筛选和排序 |
| `get_trade_statistics` | `GET /v1/trade-stats` | 按北京时间或合约汇总 |
| `get_trade_review` | `GET /v1/review` | 成交复盘与净持仓 |
| `wait_for_updates` | `GET /v1/updates` | 等待账户、市场或缓存变化 |

MCP 通过 `initialize` 协商版本，并用 `tools/list` 发现工具。客户端发 POST 时使用 `Content-Type: application/json` 和 `Accept: application/json, text/event-stream`，随后带上协商得到的 `MCP-Protocol-Version`。工具的 `structuredContent` 包含 `httpStatus` 和 `data`，HTTP 调用成功仍需检查工具状态。`/mcp` 以单条 JSON 响应处理请求，GET 返回 405。需要等待更新时可调用 `wait_for_updates`。 [MCP Streamable HTTP 规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

## 连接方式

网关默认监听 http://127.0.0.1:8766。调用必须发生在运行网关的同一台电脑上。若 Agent 运行在云端或另一台机器，127.0.0.1 指向 Agent 自己的运行环境，无法连接这台电脑上的网关。

请使用完整的 127.0.0.1 地址。网关会校验 Host、Origin 和 Sec-Fetch-Site。桌面 Agent 直接发 HTTP 请求时通常不需要额外请求头。浏览器跨域请求可能被拒绝。

数据响应使用 UTF-8 JSON。时间戳为 Unix 毫秒，向用户展示时转为北京时间（UTC+8）。金额、数量、价格等币安十进制字段通常以字符串返回，Agent 应保留原始精度，避免先转换成二进制浮点数再做精确加总。

## 建议的读取流程

1. 请求 `/health`，检查 ready、stream.state 和 snapshots 中的 stale。
2. 请求 `/v1/live` 获取同一次账户校准的账户与持仓。空 positions 数组表示当前没有非零持仓。
3. 读取 `/v1/live` 时检查 `stale`、`reconciling`、`privateConnected` 与 `liveRisk`。风险估算附上账户与行情采样时间、使用的估值基准及数据状态。
4. 风险试算先用 `/v1/scenario` 确认实际持仓代码和方向，再调用 `/v1/scenario/calculate` 或 `/v1/scenario/path`。试算响应会注明本次采用的基准和设置。
5. 查询成交明细时传 `page` 和 `limit`。只查缓存时传 `sync=0`，需要补齐历史时使用默认同步并检查 `history`。
6. 需要持续更新时使用 `/v1/updates` 的 cursor 长轮询，不必高频重复拉取全部成交历史。

## 接口一览

| 方法与路径 | 用途 | 主要参数 |
| --- | --- | --- |
| GET /health | 网关和基础快照健康状态 | 无 |
| GET /v1/account | 账户快照 | 无 |
| GET /v1/positions | 非零 U 本位持仓快照 | 无 |
| GET /v1/live | 同一校准时间的账户、持仓和风险估算输入 | refresh、wait |
| GET /v1/symbols | 当前可交易合约目录和有持仓或挂单的合约 | 无 |
| GET /v1/settings | 看板与 Agent 共用的风险设置 | 无 |
| PUT /v1/settings | 保存本机出入金记录和入金线 | JSON 请求体 |
| POST /v1/funding-history | 新增本机出入金记录并重算起始缓冲 | JSON 请求体 |
| GET /v1/scenario | 可用于看板风险试算的账户快照 | refresh、wait |
| POST /v1/scenario/calculate | 单个价格与模拟加仓试算 | JSON 请求体 |
| POST /v1/scenario/path | 多个价格点与逐级加仓试算 | JSON 请求体 |
| GET /v1/updates | 变更长轮询 | cursor |
| GET /v1/open-orders | 当前普通及条件委托 | symbol、refresh |
| GET /v1/orders | 普通及条件委托历史 | symbol、period、refresh |
| GET /v1/trades | 成交明细 | symbol、period、sync、refresh、分页、筛选和排序 |
| GET /v1/trade-stats | 成交汇总 | symbol、period、bucket、sync、refresh、分页、筛选和排序 |
| GET /v1/review | 看板成交复盘数据 | symbol、period、sync、refresh |

### /health

返回 HTTP 200。ready 表示账户、持仓和挂单三个快照均存在且未被网关标记为过期。它不代表行情、保证金档位和资产折算价均可用于估算。

stream.state 的值包括 connecting、connected 和 reconnecting。snapshots.account、snapshots.positions、snapshots.open-orders 分别包含 asOf、stale 和 error。market 对象将当前持仓合约映射到最近标记价时间戳，不在此接口返回标记价格。

### /v1/account 与 /v1/positions

两个接口返回包装对象，包含 asOf、data、stale 和 error。account.data 是币安账户数据，positions.data 是非零持仓列表。账户与持仓的 asOf 来自同一次校准。

若网关启动后尚未取得首次快照，接口返回 HTTP 503。已有快照但 stale 为 true 时仍可能返回 HTTP 200，Agent 必须检查 stale，不能仅根据 HTTP 状态判断数据可用。

### /v1/live

推荐将此接口作为单次风险读取的入口。account 和 positions 共用一个 asOf，避免把不同时间取得的账户与仓位拼在一起。

核心字段如下。

| 字段 | 含义 |
| --- | --- |
| asOf、stale、error | 账户样本时间和新鲜度 |
| account | 币安 U 本位账户字段 |
| positions | 非零持仓列表 |
| multiAssets | 是否开启联合保证金模式 |
| marginTypes | 当前持仓合约对应的保证金类型 |
| reference.tiers | 当前持仓合约的维持保证金档位 |
| reference.rates | 当前持仓抵押资产的美元折算输入 |
| reference.status.tiers、reference.status.rates | 对应输入的 asOf、validUntil、stale 和 error |
| marketReady | 当前估算输入是否齐备且新鲜 |
| marketUntil | marketReady 为 true 时，估算输入最早失效的时间戳 |
| reconciling | 账户或保证金配置正在等待重新校准 |
| privateConnected | 币安私有用户数据流是否连接 |
| riskSettings | 读取此账户样本时使用的本机风险设置 |
| liveRisk | 看板实时估算。检查 `available`、`valuationBasis`、`accountAsOf`、`marketAsOf` 和 `marketError` |

/v1/live?refresh=1 会要求网关提前校准账户。配合 wait=1 时，最多等待约 4 秒等待下一次账户读取尝试；这不保证币安读取成功或账户样本已完成校准。仍需检查 stale、reconciling 和 error。

`liveRisk.available=true` 时，`liveRisk.account` 给出保证金比率、剩余缓冲和入金线等读数。 `valuationBasis=mark-price` 使用可用的持仓标记价，`marketAsOf` 取这些报价的最早时间，`quoteAsOf` 按合约列出各自采样时间。行情缺失、过期或早于账户样本时，`valuationBasis=account-snapshot` 使用同一次校准的账户权益与持仓，`marketAsOf` 为空，`marketError` 提供原因。 `liveRisk.available=false` 时，`account` 和 `positions` 仍可能返回最近的原始账户数据，风险估算要等校准完成。

行情时间戳保留币安原值，账户样本使用本机时间。比较两者时，将行情时间减去 `liveRisk.exchangeOffsetMs`（交易所时间减本机时间，单位毫秒，旧版本默认 0）。回退时 `marketErrorKind` 为 `quote` 表示报价不可用，`risk-tier` 表示最新价格对应的风险档位无法完整估算。

### /v1/symbols

返回币安当前状态为 `TRADING` 的 U 本位合约，以及当前持仓或挂单中的合约。symbols 按活跃合约优先排序，每项包含 symbol 和 active。目录由网关周期性读取并缓存。`stale` 为 true 或 `pending` 为 true 时，Agent 仍可按用户提供的 symbol 查询，但应说明合约目录尚未完成更新。

### /v1/settings

读取和保存看板共用的风险设置与本机出入金台账。金额单位为 USD，金额固定两位小数。可只提交需要修改的字段，传 `null` 清空入金线。提交 `cashFlows` 会替换本机台账，并按入金减出金重算 `initialBuffer`。

~~~http
GET /v1/settings
~~~

响应字段包括 `initialBuffer`、`fundingBuffer`、`cashFlows`、`netCashFlow`、`saved`、`updatedAt` 和 `error`。`cashFlows` 中每项含 `id`、`occurredAt`、`direction`（`deposit` 或 `withdrawal`）和 `amount`。`occurredAt` 使用本机时间，格式为 `YYYY-MM-DDTHH:mm`。设置保存在网关缓存目录的 `risk-settings.json` 中，默认路径为 `binance-gateway/data/risk-settings.json`。同一缓存目录下的不同 API Key 共用这份设置。保存设置只写本机文件。旧设置文件仍可读取，未提供 `cashFlows` 时保留原来的手动起始缓冲。

~~~http
PUT /v1/settings
Content-Type: application/json

{"cashFlows":[{"id":"local-1","occurredAt":"2026-12-18T23:49","direction":"deposit","amount":"2500.00"}],"fundingBuffer":"4500.00"}
~~~

### /v1/scenario 与风险试算

`GET /v1/scenario` 返回包含账户权益、维持保证金、未实现盈亏、当前持仓、折算价、风险档位及设置。响应的 schema 为 `binance-um-scenario/1`。`asOf` 是 Unix 毫秒。计算要求账户开启 U 本位联合保证金，且所有非零持仓均为全仓。账户校准中、数据过期、折算价或风险档位不可用时，接口会返回错误状态，Agent 不应继续给出有效风险结论。

用 `calculate_risk_scenario` 或 `POST /v1/scenario/calculate` 试算一次。 `prices` 将合约映射到模拟标记价，未调价的其他合约使用基准价格。 `additions` 是模拟加仓数组。 `price` 是成交价，`quantity` 是加仓数量。省略该合约的 `prices` 时，模拟标记价取它最近一笔模拟成交价。有多空两腿时，用 `side` 指定当前持仓的 `LONG` 或 `SHORT`。单向持仓可省略此字段。

~~~http
POST /v1/scenario/calculate
Content-Type: application/json

{"prices":{"BTCUSDT":"25000"},"additions":[{"symbol":"BTCUSDT","price":"25000","quantity":"0.005"}]}
~~~

`account` 包含模拟后的权益、维持保证金、保证金比率、剩余缓冲、距入金线和触线状态。 `positions` 提供每个仓位试算前后的数量、综合成本、标记价、盈亏和维持保证金。 `delta` 是对本次试算基准的变化量。试算响应附带 `snapshotAsOf`、`marketAsOf`、`valuationBasis` 和 `settings`。 `complete=false` 时查看各仓位的错误，`null` 触线状态表示无法判断或尚未设置入金线。

用 `calculate_risk_path` 或 `POST /v1/scenario/path` 试算多步。每步给出 `prices` 和本步的 `additions`，其他合约沿用前一步的价格。已模拟的加仓会累积到后续各步。以下示例假设当前 BTC 标记价为 50000，实际调用时按账户的合约代码和起点生成各档。

~~~http
POST /v1/scenario/path
Content-Type: application/json

{"steps":[
  {"label":"45000","prices":{"BTCUSDT":"45000"},"additions":[{"symbol":"BTCUSDT","price":"45000","quantity":"0.005"}]},
  {"label":"40000","prices":{"BTCUSDT":"40000"},"additions":[{"symbol":"BTCUSDT","price":"40000","quantity":"0.005"}]},
  {"label":"35000","prices":{"BTCUSDT":"35000"},"additions":[{"symbol":"BTCUSDT","price":"35000","quantity":"0.005"}]},
  {"label":"30000","prices":{"BTCUSDT":"30000"},"additions":[{"symbol":"BTCUSDT","price":"30000","quantity":"0.005"}]},
  {"label":"25000","prices":{"BTCUSDT":"25000"},"additions":[{"symbol":"BTCUSDT","price":"25000","quantity":"0.005"}]}
]}
~~~

`start` 是实际基准的风险，`steps` 给出各档调价和加仓后的 `account`、`positions`。含加仓的步骤还会返回以该档价格、加仓前仓位计算的 `beforeAdditions`。 `firstFundingLineStep` 和 `firstLiquidationStep` 指首次确认触线的步骤，`0` 代表起点。对应的 `Phase` 字段指明触线是在起点、加仓前、加仓后还是纯调价时。 `lineStatus` 可为 `reached`、`not-reached`、`unknown` 或 `not-configured`。若 `complete=false`，需说明存在无法估算的步骤。触线后的读数是按原模拟路径外推。

可以直接问下面两类问题。

- 「如果 NVDA 跌到 120 再加仓 5，我的保证金会怎样？」先识别现有的 NVDA 合约和仓位方向，再用 `calculate_risk_scenario` 比较综合成本、维持保证金和剩余缓冲。
- 「其他情况不变，BTC 每跌 5000 加仓 0.005，到 25000 会触及强平线吗？」从本次标记价向下排出加仓档位。若 25000 位于两档之间，把它作为最后一个仅调价的步骤。用 `calculate_risk_path` 查询沿途的风险和首次触线点。

结果基于输入的账户快照、折算价和维持保证金档位，资金费和手续费按零计。回答使用模拟价格点的估算，并附上北京时间的样本时间。

### /v1/updates

接口最长等待约 18 秒。第一次调用、cursor 无效或网关重启后会立即返回各频道的当前状态。之后把响应的 cursor 原样放入下一次请求。cursor 是不透明字符串，格式和版本不应由 Agent 自行构造。

changed 数组可能包含 account、market、orders、trades 和 settings。

- account、market 或 settings 变更时响应包含 live，其中 status 是 /v1/live 对应的 HTTP 状态，data 是其响应对象。
- market 变更时响应包含 quotes，结构为合约代码映射到 price 和 asOf。
- orders、trades 变更只表示对应数据发生变化，Agent 再调用所需接口读取详细内容。
- settings 变更时响应包含 riskSettings，表示风险缓冲设置已更新。
- 没有变化时会在长轮询超时后返回，changed 可能为空。

cursor 示例代码如下。

~~~python
import json
import urllib.parse
import urllib.request

base = "http://127.0.0.1:8766"
cursor = ""

while True:
    query = urllib.parse.urlencode({"cursor": cursor})
    request = urllib.request.Request(f"{base}/v1/updates?{query}")
    with urllib.request.urlopen(request, timeout=25) as response:
        update = json.load(response)
    cursor = update["cursor"]
    if "account" in update["changed"]:
        live = update["live"]["data"]
        print(live["asOf"], live["positions"])
~~~

### /v1/open-orders

默认返回本机缓存中的普通和条件挂单，包装对象包含 asOf、stale、error 和 data。可用 symbol 限定合约。传 refresh=1 会主动向币安重新读取挂单快照。

挂单记录包含 kind、id、symbol、side、positionSide、type、status、price、triggerPrice、origQty、executedQty、avgPrice、reduceOnly、closePosition、time 和 updateTime。价格和数量字段可能为 null 或十进制字符串。普通委托和条件委托通过 kind 区分。

### /v1/orders

委托历史默认查询近 3 个月，可通过 period=7day、1month 或 3month 指定窗口。推荐提供 symbol。指定 symbol 时网关会安排该合约的历史查询，refresh=1 会强制补查缺失区间，并重查已覆盖范围内未完成委托所在的窗口。私有流重连后也会执行未完成委托状态校准。省略 symbol 时只读取本机已缓存的委托记录，不会发现并补齐所有合约的历史。

响应包含 symbol、period、from、to、history 和 data。history.state、history.error 与 history.coveredRanges 描述补查状态和已覆盖区间。记录字段与当前挂单结构相近，并附带 current，表示该委托目前是否仍在挂单集合中。此接口不提供分页，查询全合约或长时间范围时应预期返回较多记录。

### /v1/trades

默认时间范围为近 3 个月，也支持 period=7day、1month、3month。可用 symbol 限定合约。成交记录保存在本机 SQLite 中，私有数据流收到的新成交也会入库。

查询历史的行为如下。

- sync=0 只读取本机已有缓存，不请求后台安排历史补查。
- 默认 sync=1 行为会安排发现或补齐历史区间，响应立即返回，补查状态见 history.state。
- refresh=1 会强制重查缺失区间，即使同时传 sync=0 也会安排补查。

请始终传 page 和 limit，避免无分页请求返回整个选择范围内的成交。page 为正整数，limit 为 1 至 200，默认分页值是 page=1、limit=50。分页和筛选启用后，响应增加 pagination，包含 page、limit、pages 和 total。页码超出范围时，返回值会调整到最后一页。

可用的查询参数如下。

| 参数 | 说明 |
| --- | --- |
| side | all、BUY 或 SELL |
| sort | time、symbol、price、quoteQty、qty、realizedPnl、commission、orderId 或 side |
| order | asc 或 desc |
| filter.symbol | 合约代码或多仓、空仓文本筛选 |
| filter.time | 按北京时间文本包含匹配 |
| filter.price、filter.quoteQty、filter.qty | 支持文本匹配、数值比较和数值区间 |
| filter.realizedPnl | 筛选已实现盈亏 |
| filter.commission | 按手续费数值文本或手续费资产文本筛选 |
| filter.orderId | 按订单 ID 文本匹配 |

数值筛选支持 >=、<=、>、<、=，也支持下界..上界。例如 filter.price=%3E%3D100 表示价格不低于 100。建议使用 URL 编码传递比较符号。

成交记录保留币安字段，并增加 kind、id 和 updateTime。常用字段包括 symbol、side、positionSide、price、qty、quoteQty、commission、commissionAsset、realizedPnl、maker、buyer 和 time。

响应中的 latestTradeAt 是当前缓存内符合范围的最新成交时间。history.coveredRanges.trade 表示已覆盖区间，history.missingRanges 表示缺口，history.checkedThrough 是本次覆盖核对截止时间。区间端点均为 Unix 毫秒。全合约查询的历史覆盖范围依据收入记录发现的合约及近期持仓、委托和成交活动生成，不能把没有缺口误解为币安所有历史合约均已发现。

### /v1/trade-stats

使用与成交查询相同的 period、symbol、sync、refresh、分页和筛选参数，另有 bucket。bucket 可选 day、week、month 或 symbol，默认为 day。日、周和月按北京时间分组，周从周一开始。

每条汇总包含 period、symbol、count、quoteQty、realizedPnl、fees、quoteAsset 和 marginAsset。fees 是按手续费资产分组的数组，每项包含 asset 和 amount。bucket=symbol 时 period 为 null。金额以十进制字符串返回。

统计排序的 sort 可选 period、time、symbol、count、quoteQty 或 realizedPnl。time 为向后兼容别名，按 period 排序；默认 period 降序。quoteQty 和 realizedPnl 按精确十进制数排序，不使用二进制浮点近似。fees 包含多个资产，不能作为单一数值排序。统计不支持的 sort 值会返回 HTTP 400。

### /v1/review

该接口返回看板成交复盘使用的订单级标记和净持仓曲线。symbol 必填，period 支持 `7day`、`1month`、`3month`，默认 `3month`。默认会安排历史缺口补查，`sync=0` 只读取缓存，`refresh=1` 强制补查缺口。

响应的 `reviewVersion` 为 1。trades 已按订单与买卖方向聚合，包含 `key`、`orderId`、`side`、`quantity`、`averagePrice`、`firstTime`、`time` 和 `tradeCount`。时间字段和 steps 中的 time 均为 Unix 毫秒。positionAvailable 为 true 时，trades 还包含成交前后的净持仓 before 和 after，steps 是逐笔成交后的净持仓阶梯数据，baseline 是所选范围起点的持仓数量。count 是原始成交笔数，trades 数组长度是聚合后的订单标记数。

positionAvailable 为 false 时，历史或当前持仓数据不足以可靠回推净持仓，Agent 应只解释成交价格和方向，并保留 positionStale、historyComplete、historyStatus、missingRanges 等状态字段。coveredRanges、missingRanges 和 positionAsOf 可用于说明数据覆盖和持仓采样时间。

合约目录可先通过 `/v1/symbols` 获取。已知 symbol 时也可以直接请求复盘接口。询问某个持仓价格下的保证金变化时，先读取 `/v1/scenario` 确认用户实际持仓代码，再把对应代码放入 prices 和 additions。评估 BTC 下跌并逐级加仓时，把每个价格层级放入 `/v1/scenario/path` 的 steps。

## 常见状态码与数据判断

| HTTP 状态 | 含义 |
| --- | --- |
| 200 | 请求成功。仍需检查 stale、history.state 和 marketReady 等字段 |
| 400 | symbol、period、bucket、分页、排序或筛选参数无效 |
| 403 | Host、Origin 或 Sec-Fetch-Site 校验未通过 |
| 409 | 风险试算所需的联合保证金或全仓账户模式不符合要求 |
| 404 | 路径不存在 |
| 405 | MCP 端点通过 POST 调用 |
| 503 | 首次快照尚未准备好，或相关账户快照暂不可用 |

错误响应通常为 {"error":"..."}。HTTP 200 不代表数据完整。风险读取时应至少保存 asOf、stale、privateConnected、reconciling、marketReady 和 reference.status，并在展示时附带数据时间。

账户、持仓和委托缓存的详细就绪状态见 /health。成交补查进度见 /v1/trades 或 /v1/trade-stats 返回的 history。网关连接和启动故障排查见 binance-web/docs/binance-local-connectivity.md。
