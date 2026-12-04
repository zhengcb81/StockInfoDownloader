# S6 G8 · SID-G02–G05 公告发现的完整与部分结果

发布基线 `v2-clean-rewrite@fb66bbe2`（正式分支），本卡工区 `C:/Temp/s6a/g8-sid-pages`，分支 `codex/s6-g8-sid-pages`。工作包定义见总控仓 `C:/Users/郑曾波/Projects/company-wiki/docs/plans/ecosystem-quality-audit-2026-11-27/harness_lanes/g8-sid-discovery.md`。

| 节点 | 施工与验收 |
|---|---|
| A | 六页公告离线重放（第 2 页重复 ID 异简称、总数 160→161 中途漂移、末页 1 坏行）＋“只有摘要”与“空窗口”两例，落在 `tests/unit/test_cninfo_api.py`、`tests/unit/test_company_wiki_adapter.py`。真实 adapter 与本仓 CLI 读取。 |
| B | `src/stockinfo_dl/` 发现/配置/响应适配：统一宽容分页引擎、按公告身份确定性去重、坏行跳过计数、`DiscoveryReport` 覆盖报告（范围/下一页/是否完整/原因）、空窗口二分类探测、`excluded_keywords` None/() 语义、latest 窗口 2→3 年可配置、`bounded_discovery_empty` 移除（零残留机检）。旧兼容入口（`discover_announcements` 2 元组、`filter_announcements`、adapter `discover()`）全部走同一逻辑并保留。 |
| C | 临时目录 CLI 公开调用验证：单页、六页、重复 ID、坏行、空窗口、实际预算停止、真实失败连接的日志定位。独审换页序/换简称/换窗口复查。命令、SHA、输出与独审写入本 PWF，普通推送开 PR 到 `v2-clean-rewrite`，两份 FF 可直接消费的离线结果与 PR 交 ROOT。 |

## 契约变更（须 ROOT/CWP 知悉）

1. **discover 新增报告入口**：`CninfoAnnouncementClient.discover_announcements_report()` 返回 `DiscoveryReport`；adapter 新增 `discover_with_coverage()`；CLI discover 响应新增 `coverage` 对象（additive，不影响既有键）。
2. **部分结果不再丢弃**：翻页到达上限、调用方预算耗尽、传输中断、上游重复同页时，已读到的有效公告随 `coverage_partial=true` + `coverage_reason` 返回（CLI 退出码 0）；**未见任何记录时**（第 1 页即失败）维持原类型化失败退出码 1。
3. **空窗口不再抛错**：latest 模式确认空返回 `()` + `confirmed_empty`，退出码 0；`window_state` 区分“窗口为空”（`window_empty`）与“该公司从未发过公告”（`no_announcements`，由无类别探测查询证明）。
4. **`excluded_keywords` 语义**：`None`（缺省）沿用默认排除“摘要”；显式传 `()` 或自定义元组完全接管（可读回年报摘要）。
5. **latest 窗口默认 2→3 年**，`latest_window_years` 可配置（client/adapter 构造参数）。
6. **行级坏记录跳过计数**（`skipped_records`），不再整批抛 `schema_drift`；跨页同 `announcementId` 确定性去重（仅显示字段漂移取确定性规范值；真冲突保留最新并记诊断，绝不静默覆盖）。

## 当前交接

本卡施工（A/B/C）、清单逐条复查、独审（APPROVED，minor 已修）与推送均已完成，**唯一遗留动作交 ROOT：创建 PR**。

- **ROOT 动作**：开 PR，base `v2-clean-rewrite` ← head `codex/s6-g8-sid-pages`（远端已推送，最新提交 `8450568`）。
  一键链接：`https://github.com/zhengcb81/StockInfoDownloader/pull/new/codex/s6-g8-sid-pages`
  标题建议："SID-G02..G05 公告发现完整/部分结果、确定性去重与空窗口放行"；正文要点见上方「契约变更」节与 [progress.md](progress.md)（测试/验证/独审结论、提交清单 `1208b1e8`→`8450568`）。
- **为何交 ROOT**：本机无 `gh` CLI；GitHub connector 授权后经 API 创建 PR 返回 `403 Resource not accessible by integration`——connector 令牌对本仓缺 pull-request 写权限（`pull_requests: write`）。要么 ROOT 点链接直开，要么先补权限再让本卡 agent 重试。
- **ROOT/CWP 知悉项**：上方「契约变更」6 条（尤其部分结果 exit 0 与空窗口 exit 0 两个退出码语义变化）；FF 可直接消费的两份离线结果随提交入库于 `handoff/`（SHA 见 progress.md）。
- 命令、SHA、输出、旧门禁反转映射表与清单复查记录见 [progress.md](progress.md)；实现决策（include_summaries 未实现、ADAPTER_VERSION 固定 1.3.0）同见该文件。
