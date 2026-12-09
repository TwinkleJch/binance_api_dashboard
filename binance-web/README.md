# Binance Web

币安 U 本位全仓联合保证金实时看板和价格试算页面，配套本地 Python 服务运行。看板要求账户启用联合保证金模式，所有非零持仓均为全仓。逐仓和单资产全仓模式不在当前试算范围内。

## 启动

在 Windows 上双击 start_dashboard.bat。服务启动后，在浏览器打开 http://127.0.0.1:8765/live。关闭服务时在控制台按 Ctrl+C。

也可以在此目录打开终端并运行 python binance_um_live.py。

同时运行本机网关时，实时看板、价格试算、委托和成交都使用 `127.0.0.1:8766` 的数据。实时页跟随持仓标记价，委托与成交随用户事件更新。浏览器切页时复用已经收到的数据和各面板的筛选条件。详见 [网关接口说明](../binance-gateway/README.md) 和 [本机连接与维护](docs/binance-local-connectivity.md)。

## API 凭据

服务从 Windows 凭据管理器读取 Binance API 凭据。可运行 python binance_positions.py --configure 保存凭据，这一步需要安装 pywin32。

也可以在启动服务前设置环境变量 BINANCE_API_KEY 和 BINANCE_API_SECRET。服务只监听本机地址 127.0.0.1，默认端口为 8765。

## 目录内容

- binance-um-scenario.html 是看板和试算页面。
- binance_um_live.py 是本地 Web 服务。
- binance_positions.py、binance_um_snapshot.py 和 binance_um_positions.py 是账户数据与快照模块及命令入口。
- binance-um-icon.png 是页面图标。
- docs/ 保存项目说明和市场资料。
- data/ 保存市场数据文件。

页面和服务依赖 Python 标准库。Windows 凭据管理器存取功能额外依赖 pywin32。
