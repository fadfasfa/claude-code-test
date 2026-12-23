---
name: cleanup-worktrees
description: 显式调用时审计或清理 claudecode 仓已合并的 Git worktree、分支和 stale origin 缓存；不用于普通交付收尾。
---

# Cleanup worktrees · 显式任务

先以本端授权和实际仓库为准。出现在可用技能清单、读到旧工作树记录、其他客户端提供参数均不代表用户要求清理。

从 `claudecode` 仓根解析 [共享执行合同](../../../docs/当前规则/20-Git与高危操作.md#cleanup-worktrees-执行合同)，依合同处理本轮明确指定的范围和模式。保留用户给的参数；审计意图（包括 `audit`、`--dry-run`、`只看`）先于清理默认值。没有清理授权时只审计。不要从问答或普通交付自动进入清理。
