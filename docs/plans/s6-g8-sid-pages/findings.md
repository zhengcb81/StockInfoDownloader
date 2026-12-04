# 调查

- StockInfoDLSimple 本地共享上游 StockInfoDownloader 名称，发布分支 `v2-clean-rewrite`，本卡基线 `fb66bbe2cdbf1d01fcf3cf8ba7fd597599a38ed4`。
- G05 的真实触发面在发现层而非 adapter 层：`DisclosureCandidate` 不携带 secName，跨页同 ID 仅简称漂移在 adapter 层比较相等不会抛；真正整批失败的是 `parse_announcement` 行级 `schema_drift` 抛出与 `_discover_latest` 的 totals/completion 抛出。因此去重与跳行下沉到发现 owner（`_discover_window` + `merge_duplicate_records`），adapter 保留冲突防御（真异载荷仍抛 `schema_drift`）。
- 去重确定性按"与页序无关"设计：同 id 同 adjunct 同时间 → 显示字段（title/secName/orgId/adjunctType）取字典序最大；真冲突（adjunct 或时间不同）→ 按 `(announcement_time_ms, adjunct_url)` 取最新并记录两个变体。独审换页序验证此性质。
- `hasMore` 与 `totalpages`/total 矛盾是常态（既有合成夹具全部省略 hasMore）：`hasMore=false` 但已收 < total 且页未到尾 → 记诊断继续翻页；只有"已收完声明总量"或"尾页到达"或"空页"才终止。`total==0` 视为确认空（补诊断 if hasMore/totalpages 自相矛盾）。
- 预算/传输中断的分界：**读到过数据**（pages_read>0）→ 返还已见记录 + `coverage_reason`；第 1 页即失败 → 维持原类型化抛错契约（Requirement 5 与 CLI 预算失败语义、CWP budget_exceeded 观察不变）。
- 空窗口二分类用同窗口无类别探测查询：`total==0` → `no_announcements`（该公司在该窗口未发过任何公告），`>0` → `window_empty`。探测失败只记诊断，不虚构分类。LoadState 四成员枚举不动，分类走 `DiscoveryReport.window_state`。
- 重复页守卫在解析与计数之前拦截（签名 = 原始行 announcementId 串）：重复页不污染 covered_raw，`pages_read` 不含被拦截页。
- CWP 回环夹具（`tests/e2e/test_g4_latest_cli_offline.py` 的 loopback）`parse_qs` 不带 `keep_blank_values`，空 `category` 探测请求会落回主查询页——e2e 断言（all_future → window_empty）与该行为一致；验证脚本 handler 已用 `keep_blank_values=True` 修正。
- CLI discover 配置改读 `download.discovery_max_pages`（缺省 None = 翻完）；`download.max_pages=5` 保留给 legacy 浏览器翻页路径，互不影响。
- 本环境两个存量测试缺口（基线同样失败，与本卡无关）：`stockinfo_dl` 未以 wheel 安装导致 `test_packaged_boundaries.py::test_wire_models_import_without_transports_or_application` 及 `test_s6_report_period_titles.py` 需 `PYTHONPATH=src`；沙箱内原生子进程spawn 偶发 15-20s 超时使 `test_s6_native_feedback.py` 部分用例不稳定（基线复跑同样超时）。
- 本环境无 ruff/pytest 命令（`python -m ruff` 缺失）；`python -m compileall -q src` 通过。
