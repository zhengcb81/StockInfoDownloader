# S6 P3-09 SID 发布接口与传输归属

## 2026-12-05 · 本仓验证与发布入口（SSOT 精简版）

> **全局规则单一事实源（SSOT）**：整仓一卡（1 仓 1 PR）、分级独审（纯 `REMOVE` 免独审 / 单仓 `RELAX` 最多 1 轮 P0/P1 独审）、免切旧版录 RED、废弃审批一刀切（死守落盘历史数据）、PR 即回执（免四件套与事后文档 PR）、开发快检 + 合并前 1 次双平台全量及 4 条底线，统一遵循 [S6 总控执行规则（SSOT）](https://github.com/zhengcb81/company-wiki/blob/master/docs/plans/ecosystem-quality-audit-2026-11-27/priority-and-dispatch-20261202.md#模块提交与批次发布)。本仓只维护下方特有入口，不再复制粘贴总规。

- **开发快检与定向**：`python .github/scripts/ci_scope.py test --base <最近已验基线>`（默认 smoke：`tests/unit/test_provider_error_contract.py`；PR 补测用 `S6-Tests:`）。
- **核心公开入口与接缝**：已安装 CLI 与供应商适配公开合同（分页/期次/原尝试冷读）；CWP 契约变动跑 `tests/e2e/test_g4_latest_cli_offline.py`（固定 `G4_CWP_REPO`、`G4_CWP_COMMIT`）。
- **合并前双平台全量（1 次）**：目标主线为 `v2-clean-rewrite`，仅在最终冻结时推送 `codex/release/**` 触发 [`ci.yml`](../../../.github/workflows/ci.yml)（Python 3.12 Windows + Ubuntu + 实体 wheel 空目录安装；同输入回执复用）。

发布基线 `e9c93d6aa41c3e46fb59a2db34c570263f916593`，GitHub 的 `StockInfoDownloader:v2-clean-rewrite`。原动作账簿与 SQLite 单 owner 已由上一个 P3-09 交付。继续使用本仓发布支线。

| 节点 | 施工与验收 |
|---|---|
| A | 从同一发布接口复现 Org ID 第二套 HTTP 与隐式配置退回。保留现有同 owner 的收据、日志和预算。 |
| B | 固定 PEP 621 的 src 包与 batch、provider adapter、feedback owner 三个命令，保留既有调用方式。通过纯代码／真实 transport／日志与存储 owner 的方向切边。 |
| C | 两平台离线套件，实体 wheel 从空目录运行并冷读真实失败，核对 P0 的中断与截断保护以及现有 CWP 消费入口。 |

## 当前交接

A/B/C 本地验收、独立复核、同版双平台托管和实际安装均通过，源码已并入远端 `v2-clean-rewrite`。当前版本和验收记录见 [progress.md](progress.md)。

## SID-G02–G05

公告发现切片已正式并线。精确候选、覆盖证明、边界场景与 CWP 组合验收见 [发现切片](../s6-g8-sid-pages/task_plan.md#验收与发布)。
