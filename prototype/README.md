# 潮汐 · 事件复盘（离线原型）

保留上游桌面工作台不变。下载整个 prototype 目录，解压后用桌面浏览器双击打开 index.html，不必安装依赖、运行服务或登录。所有数据均为固定模拟，未接入 OKX、Telegram 或任何实盘系统。

- 单击图中编号或右侧事件，联动查看社群反应与价格变化。选择 3 小时、6 小时或全时段重新定位。主图和情绪副图共享时间轴。
- 北京时间，每根 K 线 5 分钟，事件发生在该根开盘时。+5 / +30 分钟为对应时刻已收盘价格相对事件前一根收盘价的涨跌幅，不代表可成交收益。情绪为每小时更新的演示分值，范围 -100 至 100，不是交易信号。
- vendor/charts.js 为 npm 包 lightweight-charts@5.0.9 的 dist/lightweight-charts.standalone.production.js 原件，Apache 2.0，见 vendor/LICENSE、vendor/NOTICE 和 https://www.tradingview.com/ 。
