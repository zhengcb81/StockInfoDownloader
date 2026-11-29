# S6 P3-09 SID 发布接口与传输归属

发布基线 `e9c93d6aa41c3e46fb59a2db34c570263f916593`，GitHub 的 `StockInfoDownloader:v2-clean-rewrite`。原动作账簿与 SQLite 单 owner 已由上一个 P3-09 交付。继续使用本仓发布支线。

| 节点 | 施工与验收 |
|---|---|
| A | 从同一发布接口复现 Org ID 第二套 HTTP 与隐式配置退回。保留现有同 owner 的收据、日志和预算。 |
| B | 固定 PEP 621 的 src 包与 batch、provider adapter、feedback owner 三个命令，保留既有调用方式。通过纯代码／真实 transport／日志与存储 owner 的方向切边。 |
| C | 两平台离线套件，实体 wheel 从空目录运行并冷读真实失败，核对 P0 的中断与截断保护以及现有 CWP 消费入口。 |

## 当前交接

A/B/C 本地验收、独立复核、同版双平台托管和实际安装均通过，源码已并入远端 `v2-clean-rewrite`。当前版本和验收记录见 [progress.md](progress.md)。
