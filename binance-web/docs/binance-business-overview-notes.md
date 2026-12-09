# Binance 非交易业务核查

核查日期：2026-11-13（Asia/Shanghai）。范围：Binance.com 公开页面；本报告不等于某一地区或某一账户的权限清单，也不是完整交易标的名单。所有业务以下列当日官方页面为依据。

| 板块 | 当日确认的业务 | 具体用途和资产 | 官方来源 |
|---|---|---|---|
| 简单赚币 | Simple Earn 活期、定期，自动申购 | 存入数字资产赚币本位奖励；活期每分钟累计实时奖励，定期按约定锁定期限；收益及可申购币种随产品变化 | https://www.binance.com/en/earn/simple-earn |
| 质押 | ETH Staking、SOL Staking | Earn FAQ 列两者；ETH 质押取得 WBETH，代表质押 ETH 及累计奖励，可交易转账并用于抵押/DeFi；不是额外赠送一份 ETH | https://www.binance.com/en/earn ，https://www.binance.com/en/eth2 |
| 高阶赚币 | Dual Investment 双币投资、Discount Buy 折扣买币、Smart Arbitrage 智能套利、On-chain Yields 链上收益；Earn FAQ 另列 BTC Yield | 双币投资以目标价格和到期日进行买低卖高；折扣买币为结构化产品；智能套利组合现货和反向永续仓位赚资金费；链上收益经 Binance 参与协议，可能获得代币/积分 | https://www.binance.com/en/earn/advanced-earn ，https://www.binance.com/en/earn |
| 美元收益类 | USD Yield；RWUSD、BFUSD | 11 月官方活动明确 USDT/USDC Simple Earn、RWUSD、BFUSD 参与收益活动；RWUSD/BFUSD 已有现货交易入口（不应沿用旧时“不可交易”的概括） | https://www.binance.com/en/support/announcement/detail/dad3f7336cd343fd9752c63b21f8d52a |
| 新币分发 | Launchpool、HODLer Airdrops、Megadrop | Launchpool 锁定 BNB、FDUSD 或指定币获得项目空投；HODLer 按 BNB 历史余额快照奖励；符合条件的 BNB Simple Earn 活期/定期可自动参加 Launchpool，Megadrop 仅适用定期 BNB，具体活动另有条件 | https://www.binance.com/en/launchpool ，https://www.binance.com/en/earn/simple-earn |
| 贷款 | Lite Loan、Flexible Rate Loan、Fixed Rate Loan、VIP Loan | 加密资产抵押借贷；Lite 小额 30 天、一次性前置费用；Flexible 无固定期限、浮息按分钟；Fixed 30–180 天；VIP 面向 VIP1–9、更多抵押借币选择及额度 | https://www.binance.com/en/loan |
| 支付和链上接入 | Binance Pay 入口、Pay Onchain、On-ramp as a Service、Agent Pay x402 | Pay Onchain 从 Binance 余额给钱包/商户/平台付款；On-ramp 为钱包、dApp 等接入买币；x402 面向 AI 代理/API 支付。注意这是支付基础设施业务，不是新投资标的 | https://www.binance.com/en/binance-connect ，https://pay.binance.com/en |
| 家庭账户 | Binance Junior | 家长控制的 6–17 岁子账户：存取、赚币、限额下的 Junior 账户间转币；不应称为儿童全功能交易账户 | https://www.binance.com/en/binance-junior |
| 机构交易 | OTC & Execution、现货 RFQ、期权 RFQ、IOI、定制执行 | 为大额和复杂订单询价/执行；手工 Spot RFQ 和 IOI 最低 20 万美元等值，期权 RFQ 按标的限制 | https://www.binance.com/en/otc |
| 机构基础设施 | Portfolio Margin、机构质押/融资、Banking Triparty、Ceffu 托管合作、Capital Connect、API、资管账户/报表/权限、Crypto-as-a-Service、Binance Wealth、OMS Toolkit | 交易/托管/融资和账户管理服务；不增加零售用户可交易标的本身 | https://www.binance.com/en/vip-institutional-services |
| 信息、教育及生态入口 | Square、Academy、Research、Learn & Earn、Airdrop Portal、BNB、慈善、商家及联盟/推荐计划 | 官网导航和页脚确认存在这些业务入口；通常不属于交易品种 | https://www.binance.com/en |

## 关键边界

- Earn 官网称支持 300+ 加密资产，但它是收益产品范围，不能当作现货或合约币种数量。不同产品和地区支持的资产不同。来源：https://www.binance.com/en/earn 。
- Simple Earn 官方明确即使定位较低风险，极端行情也可能有本金损失；不能表述为银行存款或无风险保本。来源：https://www.binance.com/en/earn/simple-earn 。
- RWUSD 官方明确不是稳定币或证券，参与不带来底层资产所有权；BFUSD 不能提币。当前活动还列出二者可现货交易，避免混淆“可交易”和“可链上提取”。来源：https://www.binance.com/en/support/announcement/detail/dad3f7336cd343fd9752c63b21f8d52a 。
- Launchpool 页面核查时显示 New projects coming soon；业务存在不意味着任何时刻都有开放的新项目。来源：https://www.binance.com/en/launchpool 。
- Loans 的可借币/抵押币依产品、余额、额度变化，应查询 Loan Data 或 Lite Loan 页面，不能把全部现货币视为可抵押/可借。来源：https://www.binance.com/en/loan 。
- 官网 Auto-Invest 页脚入口请求后当前落到 Convert 页面。本次没有确认它仍是独立产品，故未独立列入现行产品表。
- Pay 首页请求返回空页，钱包子域读取失败；Pay 的存在来自主站当前导航，未核实 Pay 支持币种总数、国家数，未对 Wallet/Alpha 的完整能力作断言。
- 2026-11 活动对美国、英国、EEA、香港、新加坡、Binance FZE UAE 等的排除是该活动条款，不应直接推导为这些地区所有 Binance 产品均不可用；具体业务应分别查权限。来源同活动公告。

## 转交主线研究的线索

- 首页明确提供 “buy and sell U.S.-listed stocks” 入口：https://www.binance.com/en/support/announcement/detail/8c8fb6809d9c46789306905327e7567a 。需核实股票、bStocks、TradFi Futures 各自区别，不可直接使用 2021 年股票代币停办旧新闻否认当前产品。
- 11 月活动将 Spot、Margin、Convert、USDⓈ-M/COIN-M Futures、bStocks、Stock trading pairs 分别列出。VIP 页也列 TradFi Futures 手续费类别。来源同活动公告及 https://www.binance.com/en/vip-institutional-services 。
