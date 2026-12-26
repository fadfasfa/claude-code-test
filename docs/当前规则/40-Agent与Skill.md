# Agent 与 Skill

项目 `.agents/skills` 供 Codex 和反重力发现。能发现不等于获准执行，`openai.yaml` 不给其他客户端授权。Claude 专有工具、Plan 和本机配置见[客户端接口](../../.claude/README.md)。

- **工作树**：Codex 显式 [`$cleanup-worktrees`](../../.agents/skills/cleanup-worktrees/SKILL.md)，Claude 显式 [`/cleanup-worktrees`](../../.claude/skills/cleanup-worktrees/SKILL.md)，共用[一份合同](20-Git与高危操作.md#cleanup-worktrees-执行合同)。[旧命令](../../.claude/commands/cleanup-worktrees.md)只转发。只列工作树走[本地清单](20-Git与高危操作.md#worktree-路径与-codex-使用边界)，只看哪些能清才审计。普通收尾不触发。
- **run 采集**：只有维护现有来源、传输或解析，或评估其替代方案时，用 [Scrapling](../../.agents/skills/scrapling-web-scraping/SKILL.md)。查行为和修解析用[运行与验证](../../.agents/skills/scrapling-web-scraping/references/运行与验证.md)，选型才看[迁移条件](../../.agents/skills/scrapling-web-scraping/references/迁移判断.md)。普通检索、论文调研和通用工具比较不命中。

新增或扩展长期模块才查[准入规则](../参考资料/策略说明/module-admission.md)。不用插件开关默认派评审，不重建[旧编排](90-退役边界.md)或通用规划、TDD、审查、续做、自动发布 Skill。
