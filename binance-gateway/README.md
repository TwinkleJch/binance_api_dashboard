# 币安 U 本位本机网关

网关进程常驻本机，维护币安用户数据流和持仓标记价流。脚本和应用通过 HTTP 读取快照与变更。将本目录复制到其他位置后也可单独运行。

## 启动

使用 Python 3.10 或更高版本。在本目录运行以下命令。

```powershell
python -m pip install -r requirements.txt
python gateway.py
```

在 Windows 上也可以双击 `start_gateway.bat`。使用 `Ctrl+C` 停止前台进程。默认监听 `127.0.0.1:8766`，可用 `--port` 指定端口。

网关优先使用环境变量 `BINANCE_API_KEY` 与 `BINANCE_API_SECRET`。也可以运行 `python gateway.py --configure`，将只读凭据保存到 Windows 凭据管理器。如果网关尚未单独配置，则读取凭据管理器里的 `BinanceHoldings/ReadOnly`。

公开和私有 WebSocket 可以通过 `data/ws-proxy.txt` 指定 HTTP CONNECT 代理，文件中填一行代理 URL。环境变量 `BINANCE_WSS_PROXY` 可覆盖该设置。

## 本地接口

```powershell
Invoke-RestMethod "http://127.0.0.1:8766/health"
Invoke-RestMethod "http://127.0.0.1:8766/v1/positions"
Invoke-RestMethod "http://127.0.0.1:8766/v1/orders?symbol=BTCUSDT&period=3month"
```

| GET 路径 | 返回内容 |
| --- | --- |
| `/health` | 私有流状态、最后一次用户事件和标记价时间、各快照状态 |
| `/v1/account` | 币安账户快照，含保证金余额、维持保证金、未实现盈亏和资产余额 |
| `/v1/positions` | 非零 U 本位持仓，含校准时的标记价、开仓价和仓位方向 |
| `/v1/live` | 同一次校准的账户与持仓，以及估算所需的保证金设置、档位和折算价 |
| `/v1/updates?cursor=…` | 共享变更流，返回更新游标、账户样本、标记价或委托成交变更通知 |
| `/v1/open-orders` | 普通和条件挂单，可选 `symbol` 过滤 |
| `/v1/orders?symbol=BTCUSDT` | 指定合约的普通和条件委托 |
| `/v1/trades` | U 本位逐笔成交，可选 `symbol` 过滤 |

成交页面先汇总本机 SQLite 中已有的所有合约记录。网关通过币安收入历史发现近 3 个月有账户事件的合约，再逐个调用必须带 `symbol` 的 U 本位成交历史接口。首次读取后，网关会追补缺失的时间区间并保存每个合约的覆盖范围。之后每次同步只查询覆盖区间之后的数据或已知缺口，新的私有流成交会立即入库。委托省略 `symbol` 时汇总本机缓存，指定合约后按需补查该合约历史。成交历史查询最多使用七天窗口，单个时间段过满时会继续拆分，直到接口完整返回或状态标记为 `partial`。当前持仓、挂单和收入记录会登记活动合约。没有成交或收入痕迹的旧合约可在成交页手动输入代码补查。收入、成交和委托均按币安接口权限及保留规则返回，历史缺失范围会在 `coveredRanges` 中显示。成交和收入历史都限制为币安最近 3 个月的可查询范围，早于这一范围无法由 REST 回溯。历史接口支持 `period=7day`、`1month`、`3month`，默认 3 个月。

## 更新与恢复

`/v1/open-orders?refresh=1` 主动校准挂单快照。带 `refresh=1` 的成交查询和指定合约的委托查询会重查缺失区间。具体连接和排查步骤见 [本机连接与维护](../binance-web/docs/binance-local-connectivity.md)。

- 账户与持仓约每 10 秒从币安校准一次，收到余额或仓位变动时提前校准。持仓标记价按约每秒的公开流更新。
- 委托和成交随私有流事件入库。私有流正常时，挂单约每 120 秒校准，成交约每 5 分钟补查缺失时段。私有流断开时，正常 REST 响应下相应间隔缩短到约 15 秒和 30 秒。
- 网关每 30 分钟续期 listenKey，自动发送心跳，断线后退避重连。连接恢复后重新校准账户、保证金设置、挂单并补查成交。
- 读取 `/v1/updates` 时将上次响应的 `cursor` 用于下一次查询。首次和网关重启后会返回各频道的当前状态。安静时约 18 秒返回心跳。聚合成交的 `coveredRanges.trade` 表示所有已发现合约都完成历史核对的共同时间段。
- `asOf` 及记录时间使用 Unix 毫秒。`stale: true` 表示正在显示上次的读数或流还在恢复。首次快照就绪前，相应接口返回 HTTP 503。
- 缓存保存在本目录的 `data/`，同一 API Key 重启后可复用。可以用 `--cache-dir` 指定缓存目录。全合约成交从 SQLite 聚合。全合约历史仅覆盖收入记录中发现的合约及近期持仓、委托和成交合约；其他合约可手动搜索补查。

[币安 U 本位用户数据流文档](https://developers.binance.com/docs/derivatives/usds-margined-futures/user-data-streams)
