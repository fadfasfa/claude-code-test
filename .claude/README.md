# Claude Code 本地接口

Claude Code 的仓库入口见 [CLAUDE.md](../CLAUDE.md)。本页只说明 Claude Code 的原生权限和目录。

- 项目默认 `settings.json` 是 `plan` + `Read`；不默认开放 `Bash`、`Write`、`Edit` 或 `MultiEdit`。Anthropic first-party Plan 可用宿主认可的只读探查；不得用 shell、重定向或解释器间接写盘。严格 Plan 可按需委托只读 `Explore` / `Plan`，不派 `Agent(general-purpose)`，不把代理消息当成实施批准。
- GLM 或其他兼容 provider 用 `claude --permission-mode plan --settings .claude/settings.plan.json`：禁止 shell 和仓库写入。Windows 沙箱不可用也不把 Bash 当只读替代。
- 需求基线获批后，系统分配的 `~/.claude/plans/*.md` 是 Plan 阶段唯一写入例外。完整修订、保留历史，默认不提交；VS Code 未显示时用 `Ctrl+G` 或路径审查。仓内 `plans/` 只是本机草稿目录，不是原生计划路径。
- Plan Review UI 或明确文字批准后，用 `claude --permission-mode acceptEdits --settings .claude/settings.implement.json` 进入显式实施。仅有草稿或需求基线批准不算实施授权。
- `worktrees/` 只是本地临时 review 工作区；不作为长期主控 worktree。skill 与旧命令兼容入口见 [Agent 与 Skill](../docs/当前规则/40-Agent与Skill.md)。
