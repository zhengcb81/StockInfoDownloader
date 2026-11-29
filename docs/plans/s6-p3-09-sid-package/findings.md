# 调查

- StockInfoDLSimple 在本地共享上游 StockInfoDownloader 名称。发布分支是 `v2-clean-rewrite`。
- CWP 已使用共享 stdlib CNINFO 请求和同一实际预算，但普通 batch 的 Org ID 路径自行发 Requests POST，网络行为和来源验证不一致。
- 仍须保留 `main.py`、`python -m src.company_wiki_adapter_cli`、`python -m src.feedback_owner` 的真实调用。新发行入口必须可从不包含检出的目录启用。
- 公告标题处理有两类根因：限定 20xx 丢掉归档资料，其次把所有未识别的季度一律写成 Q3。现从明确的四位年度和季度文本提取，未注明的季度保持 UNKNOWN。
- CWP 适配器解析配置后传入实际页数。旧五页回环夹具曾设成 1，代码因硬写 5 才勉强通过。回环测试现在明确约定的五页路径，也另验只允许请求一页的配置。
- 传输拆分不能把上游 wire 测试移到无效包装。三条正式入口来自物理 wheel，旧 `src` 入口仍用于历史调用。只包含 provider 及其实际依赖的源树夹具继续拒绝浏览器路径。
- 投递与运行回执各有实际拥有者。移植已绑定身份的 SQLite 层保持原动作原数据，投递层、主流程和查回分开。既有的测试文件锁、强停和恢复用例仍执行。
- 在真正没有 Playwright 的 Linux 环境，导入普通 batch 时原浏览器注解会在导入期求值并报 `NameError`。将类型注解延迟到使用端。实体 wheel 检查明确阻断 Playwright 导入后加载真实 batch，再运行原失败冷读。
- WSL 从 Windows 挂载路径运行全套曾超时。后续从冻结 Git tree 解包到 Linux 原生临时盘，并把已有测试依赖放在本次虚拟环境。官方测试入口会清理 HOME，不能借用户目录的 pytest。测试机、下载目标和生产配置保持独立。
