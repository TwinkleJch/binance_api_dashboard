# Binance API Dashboard

本机运行的币安 U 本位只读项目，包含实时保证金看板、价格试算、委托单、成交明细和成交复盘。看板和价格试算仅支持全仓联合保证金模式。

## 范围与数据边界

本项目是本机只读监控与分析工具，用于查看持仓、保证金风险、委托和成交，不提供下单、改价、撤单或自动交易功能。看板和价格试算仅适用于启用 U 本位联合保证金、且所有非零持仓均为全仓的账户，试算结果是基于当前账户快照、标记价和风险档位的估算。

API 凭据只由本机 Python 进程从 Windows 凭据管理器或环境变量读取，浏览器页面不读取密钥。账户数据、历史记录、风险设置和 WebSocket 代理配置保存在本机网关缓存目录，不会由项目上传。请勿公开或提交这些运行时文件。

## 目录

- [binance-web](binance-web/) 提供网页和本地 HTTP 服务，监听 127.0.0.1:8765。
- [binance-gateway](binance-gateway/) 采集账户、行情、委托和成交，监听 127.0.0.1:8766。

## 启动

1. 安装 Python 3.10 或更高版本，确保 `python --version` 可用。在项目根目录安装网关依赖。

   ~~~powershell
   python -m pip install -r .\binance-gateway\requirements.txt
   ~~~

2. 在币安创建 HMAC API Key，启用读取权限并关闭交易、提现和划转权限。有固定网络出口时可配置 IP 白名单。在 Windows 上运行下面的命令，将凭据保存到本机凭据管理器。也可以在启动进程的环境中设置 `BINANCE_API_KEY` 和 `BINANCE_API_SECRET`。

   ~~~powershell
   python .\binance-gateway\gateway.py --configure
   ~~~

3. 在 Windows 上双击项目根目录的 [start_all.bat](start_all.bat)。它依次启动网关和 Web 看板，随后在默认浏览器打开[实时看板](http://127.0.0.1:8765/live)。
4. 打开[网关健康检查](http://127.0.0.1:8766/health)，确认 `ready` 为 `true`、`stream.state` 为 `connected`。`ready` 检查的是账户、持仓和挂单快照。历史成交仍可能在后台补查，进度可在成交页的「历史覆盖」查看。连接出错时可查阅[本机连接与维护](binance-web/docs/binance-local-connectivity.md)。

再次双击会复用已响应的服务。要全部停止，在网关和看板各自的命令行窗口按 `Ctrl+C`。

在同一台电脑上使用 Agent 时，单独启动 `binance-gateway/start_gateway.bat` 即可查询账户、试算风险、查委托、统计成交和查看成交复盘。Codex CLI 通过以下命令添加网关，其他支持 Streamable HTTP 的 MCP 客户端可填同一个 URL。升级后先重启旧网关。 [Agent 接入与试算示例](binance-gateway/AGENT_API.md)

~~~powershell
codex mcp add binance-dashboard --url http://127.0.0.1:8766/mcp
~~~

也可以分别运行 [start_gateway.bat](binance-gateway/start_gateway.bat) 和 [start_dashboard.bat](binance-web/start_dashboard.bat)，或从根目录在两个终端中依次运行以下命令。

~~~powershell
python .\binance-gateway\gateway.py
python .\binance-web\binance_um_live.py
~~~

macOS 和 Linux 可用环境变量提供凭据。在项目根目录为两个终端分别运行 `python binance-gateway/gateway.py` 和 `python binance-web/binance_um_live.py`。SQLite 缓存和 WebSocket 代理配置位于 `binance-gateway/data/`。更多参数见[网关说明](binance-gateway/README.md)。

## 风险设置与离线试算

打开看板右上角「风险设置」，可以填写起始缓冲和入金线，单位都是 USD。起始缓冲是线性强平进度的计算基准。入金线是剩余缓冲的提醒阈值。两项初始为空，连接本机网关后保存在网关缓存目录的 `risk-settings.json`，实时看板、价格试算和 Agent 共用。网关尚未保存时，原浏览器打开 Web 看板会自动迁移旧值。直接打开离线快照时，设置只保存在当前浏览器。

想先体验试算，可下载[模拟快照](binance-web/examples/scenario-demo.json)，直接用浏览器打开项目里的 `binance-web/binance-um-scenario.html`，点击「载入快照」并选择该 JSON。样本使用虚构账户数据，整个过程可离线完成。用已连接账户试算时，页面会显示美元折算价和维持保证金档位的更新时间及有效状态。

## 成交与复盘

[成交明细](http://127.0.0.1:8765/trades)按每页 50 笔读取 SQLite 缓存，支持按方向和字段筛选、排序。页面分别显示最新成交时间与历史核对覆盖。全合约视图以币安收入记录和已知活动合约为范围，可手动补查指定合约。REST 在缓存基础上补查新时段和缺口，补查尾部时回看最近约两分钟并去重。

[成交复盘](http://127.0.0.1:8765/review)可按合约和时间范围查看成交价格、买卖时点、成交数量及持仓净量变化。同一订单的多次成交合并计算，箭尖对准末笔成交的北京时间和按成交数量加权的均价。同向订单过于密集时共用箭头，重复点击可逐笔查看，价格轴会标出当前订单的均价。净持仓阶梯线以账户持仓为基准，按逐笔成交回推。历史覆盖有缺口或账户待校准时，页面会标明净持仓待核对。

## 验证

从项目根目录运行网关和 Web 兼容性测试。

~~~powershell
python -m unittest discover -s binance-gateway -v
python -m unittest discover -s binance-web -v
node --test .\binance-web\test_risk_format.js .\binance-web\test_review_markers.js
~~~

前端维保率格式化和成交复盘标记测试使用 Node.js 内置测试运行器，无需安装 npm 包。Node.js 只用于开发和验证，运行项目仍不需要 Node.js。
