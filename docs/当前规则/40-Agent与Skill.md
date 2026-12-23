# Agent 与 Skill

Codex 与反重力均可发现本仓 `.agents/skills`。发现只说明可读取指导，`agents/openai.yaml` 不是跨端权限开关；清理在任何宿主都须有明确请求与对象。各端独立执行，不借插件开关扩大用户授权或自动触发 reviewer。Claude 专属权限、Plan / 实施入口和本机目录见 [Claude Code 本地接口](../../.claude/README.md)；默认不改用户级配置、代理、账号池或认证。

| 能力 | 活动入口与触发 |
| :--- | :--- |
| worktree 审计 / 清理 | 共享入口（Codex 显式 [`$cleanup-worktrees`](../../.agents/skills/cleanup-worktrees/SKILL.md)），Claude 显式 [`/cleanup-worktrees`](../../.claude/skills/cleanup-worktrees/SKILL.md)。两个入口共用 [执行合同](20-Git与高危操作.md#cleanup-worktrees-执行合同)，不保留双份步骤。旧 [Claude command](../../.claude/commands/cleanup-worktrees.md) 只保留兼容转发，不另授工具权限。自然语言明确只审计时，可以按合同直接只读检查，不触发清理。 |
| Scrapling transport | 共享 [`scrapling-web-scraping`](../../.agents/skills/scrapling-web-scraping/SKILL.md)，只用于本仓 `run` 的生产 transport、来源链路或替换方案评估。普通网页查询和多来源研究不命中。维护时按需查看[现行接口](../../.agents/skills/scrapling-web-scraping/references/运行与验证.md)，只在比较替代品时查看[迁移条件](../../.agents/skills/scrapling-web-scraping/references/迁移判断.md)。 |

现役 skill 只记录会影响决策的仓内知识或安全边界。仅新增或扩展长期模块时按 [准入规则](../参考资料/策略说明/module-admission.md)；通用需求澄清、编码纪律和自检走客户端原生能力。不要恢复 [旧 CC-CX 编排与退役入口](90-退役边界.md)，也不新增通用的 brainstorming、TDD、review、planning、task resume 或自动 PR shipping 流程 skill。
