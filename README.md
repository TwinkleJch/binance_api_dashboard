# Binance API Dashboard

本机运行的币安 U 本位只读项目，包含实时保证金看板、价格试算、委托单和成交明细。看板和价格试算仅支持全仓联合保证金模式。

## 范围与数据边界

本项目是本机只读监控与分析工具，用于查看持仓、保证金风险、委托和成交，不提供下单、改价、撤单或自动交易功能。看板和价格试算仅适用于启用 U 本位联合保证金、且所有非零持仓均为全仓的账户，试算结果是基于当前账户快照、标记价和风险档位的估算。

API 凭据只由本机 Python 进程从 Windows 凭据管理器或环境变量读取，浏览器页面不读取密钥。账户数据、历史记录和 WebSocket 代理配置保存在本机网关缓存目录，不会由项目上传。请勿公开或提交这些运行时文件。

## 目录

- [binance-web](binance-web/) 提供网页和本地 HTTP 服务，监听 127.0.0.1:8765。
- [binance-gateway](binance-gateway/) 采集账户、行情、委托和成交，监听 127.0.0.1:8766。

## 启动

首次部署使用 Python 3.10 或更高版本。在项目根目录安装网关依赖。

~~~powershell
python -m pip install -r .\binance-gateway\requirements.txt
~~~

在 Windows 上双击项目根目录的 [start_all.bat](start_all.bat)。它先启动网关，再启动 Web 看板。两个本地接口都可访问后，默认浏览器会打开[实时看板](http://127.0.0.1:8765/live)。网关连接币安并同步数据的状态可以在[网关健康检查](http://127.0.0.1:8766/health)查看。

再次双击会复用已响应的服务。要全部停止，在网关和看板各自的命令行窗口按 `Ctrl+C`。

也可以分别运行 [start_gateway.bat](binance-gateway/start_gateway.bat) 和 [start_dashboard.bat](binance-web/start_dashboard.bat)，或从根目录在两个终端中依次运行以下命令。

~~~powershell
python .\binance-gateway\gateway.py
python .\binance-web\binance_um_live.py
~~~

凭据通过 Windows 凭据管理器或环境变量提供，配置步骤见[网关说明](binance-gateway/README.md)和[看板说明](binance-web/README.md)。网关的 SQLite 缓存和 WebSocket 代理配置位于 binance-gateway/data/。连接路径、刷新状态与故障排查见[本机连接与维护](binance-web/docs/binance-local-connectivity.md)。

## 验证

推送到 `main` 或者向 `main` 发起拉取请求时，GitHub Actions 会在 Windows 和 Ubuntu 上使用 Python 3.10、3.14 运行网关测试，并检查 Python 和页面 JavaScript 的语法。也可以在 Actions 页面手动运行。测试使用模拟币安客户端和内存 SQLite。 [CI 运行记录](https://github.com/TwinkleJch/binance_api_dashboard/actions/workflows/ci.yml)

从项目根目录运行网关测试。

~~~powershell
python -m unittest discover -s binance-gateway -v
~~~
