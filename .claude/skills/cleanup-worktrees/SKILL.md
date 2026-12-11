---
name: cleanup-worktrees
description: 显式调用时审计或清理 claudecode 仓已合并的 Git worktree、分支和 stale origin 缓存。
argument-hint: "[audit|--dry-run] [--no-prune] [--repo PATH] [--base REF]"
disable-model-invocation: true
---

# Cleanup worktrees · Claude Code

本次参数：`$ARGUMENTS`。从 `claudecode` 仓根解析 [共享执行合同](../../../docs/当前规则/20-Git与高危操作.md#cleanup-worktrees-执行合同)，依合同处理本轮明确指定的范围和模式。审计意图（包括 `audit`、`--dry-run`、`只看`）先于清理默认值；没有清理授权时只审计。仍遵循当前 Claude Code 权限模式，工具不可用就报告。
