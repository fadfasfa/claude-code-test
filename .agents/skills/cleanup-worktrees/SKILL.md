---
name: cleanup-worktrees
description: 显式审计或清理 claudecode 已合并工作树、分支和失效的 origin 缓存；不用于普通收尾。
---

# 工作树审计与清理

核准仓库、对象和原参数，技能可见或其他客户端的参数不授权。没有清理授权时只审计；“只看”、`audit`、`--dry-run` 优先，不 fetch、不删除。
只列[本地清单](../../../docs/当前规则/20-Git与高危操作.md#worktree-路径与-codex-使用边界)不判合并。评估资格或清理才按[共享执行合同](../../../docs/当前规则/20-Git与高危操作.md#cleanup-worktrees-执行合同)逐项核证并报告。
