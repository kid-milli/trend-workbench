# 潮汐 · Pro（Tokyo ARM 部署快照）

这是已部署 Pro 看板的源码备份，不含运行数据。原 fork 和默认分支不作改动。

- `sidecar.py`：只在 `127.0.0.1:8793` 提供只读看板；**依赖另外运行的 Tide 行情 / 新闻 / 情绪服务**（`127.0.0.1:8787`，提供 `GET /api/snapshot`）。本快照不包含该上游服务及其历史库。
- HTML：BTC / ETH 的 K 线、画线与尺子、新闻情绪联动、熬鹰公开操作与 Hyperliquid Top 100 仓位净变化。
- Python 采集器：中文新闻、币安公开成交及仓位、Hyperliquid 公开成交与仓位对账。数据从本地重新积累，不包含线上已有数据。
- `tide-pro-collect.service`：ARM 的 systemd 用户服务模板。默认目录为 `~/tide-pro-collect`。需要 Python 3.12 与 `requirements.txt` 中依赖；如采用 venv，修改本地 unit 的 `ExecStart` 指向该 venv。保持仅监听回环地址。
- `TidePro.pyw`：Windows 入口（Python 3.11+ 和 WSL）。在 WSL 的本地 SSH 配置中设置 `tide-arm` 主机别名，并用现有授权密钥、可信主机指纹测试连接；双击入口即可。备份版不包含服务器地址、SSH 指纹或私钥。

未纳入 SQLite / WAL、排行榜缓存、历史成交样本、日志、安装包、私有配置或密钥。
