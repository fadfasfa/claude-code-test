# Git 与高危操作

本文件只维护 `claudecode` 仓库特有的保护资产、工作树路径、PR 修复、清理和发布边界。Codex 的普通分支、工作树、提交与普通推送授权语义以用户级 `AGENTS.md` 为唯一通用事实源；Claude Code 继续使用自己的用户级授权规则，本次 Codex 适配不扩大其权限。

## 本仓 Git 基线

- 开始任务、保护无关脏改、精确暂存和完成后复核分别由根 `AGENTS.md` 与 `docs/当前规则/30-验证与审查.md` 约束，本文件不复述。
- 普通推送授权不包含 PR、merge、tag、release、force push、rebase、历史重写、remote 变更、远端分支删除或任何清理动作。
- 已登记的本地私有工作区与分支不得因普通提交或推送授权进入 public remote。

## 本机推送保护

- 仓内 [pre-push 检查](../../.githooks/pre-push)是源码。正常 `git push` 运行安装在有效 Git hooks 目录的已验证副本，不从当前分支动态执行源码。用 `git rev-parse --git-path hooks/pre-push` 定位本机入口并用 SHA-256 核对与源码一致；检出脚本或通过单测不等于本机 hook 已启用。更新源码并验证后，同步本机副本；不需要更改 `core.hooksPath`。
- 检查新增、修改和先加后删但仍将传出的 `QuantProject/` 提交。新分支只排除实际推送目标已公布、且本机可解析的提交尖端所覆盖的历史；未能确认的历史不视作远端已有。不用旧 remote-tracking refs 代替目标远端。
- 改动 hook 后使用本地裸远端从正常 Git 入口验收；不以真实推送作为验证。hook 不替代提交范围和授权检查。

## PR 修复后的推送规则

- 当前轮用户明确要求修复已有开放 PR 的审查意见、requested changes、CI/check failure 或等价 PR 修复闭环时，任务默认包含必要 commit 和普通 `git push` 到当前 PR 分支；不需要用户另写 `push` / `推送`。
- 修复前必须确认当前分支对应唯一 open PR，且当前分支等于该 PR 的真实 `headRefName`。不匹配时停止，不得新建替代修复分支；允许把已存在的真实 PR head 分支绑定到新的 linked worktree。
- PR 只读审查使用 GitHub API、`FETCH_HEAD` 或不落持久分支的临时 ref；禁止用 `git fetch origin pull/<编号>/head:pr-<编号>` 或等价命令留下 `pr-<编号>` 本地分支。
- 触发条件必须是已有开放 PR 的修复闭环。普通“修复”“完成”“整理”“收尾”“验证”“本地 review”或“创建 PR”不构成 push 授权。
- 用户明确要求“只改不提交”“不推送”“只验证”或“只审查”时，以用户限制为准，不执行 commit 或 push。
- 推送前必须完成软检查：当前分支能对应唯一 open PR，且 PR head 分支等于当前分支；已运行最小有效验证和本地自审；准备推送前 staged 为空、无 tracked 未提交改动；既有 unrelated untracked 只报告，不暂存。
- 遇到以下任一情况必须停止并报告，不推送：不在 PR 分支、找不到唯一 open PR、PR head 不匹配；当前分支 behind 或 diverged，需要 rebase、merge 或 force 才能推送；验证失败、触碰未授权保护范围，或 commit 会混入无关改动。
- PR 修复后的推送授权只允许普通 `git push` 当前 PR 分支，不包含 PR merge、tag、release、force push、amend、rebase、历史重写、remote 变更或删除远端分支。

## 高危资产

- `run/**` 中的原始数据、不可重建资产和当前脏树。
- `QuantProject/**` 本地私有工作区，默认不发布到 public remote。
- `docs/当前规则/10-工作区登记.md` 中登记的其他本地私有工作区、分支和长期工作树；包括象棋 `codex/feat/xiangqi-local` 与 detached `xiangqi-screen-review`，默认不发布、不合并、不清理。
- 任何业务工作区内未授权修改。
- `auth.json`、token、cookie、API key、`.env`、`local.yaml`、`proxies.json`。
- 用户级 `.claude`、`.codex` 和 KB 仓库，除非用户明确纳入范围。

## 需要单独授权的高危操作

- PR 创建或更新、merge、amend、tag、release、force push、remote 变更、远端分支删除和历史重写；普通 `git push` 按用户级 `AGENTS.md` 的一次授权语义执行。
- discard / 清理类操作：`git reset --hard`、`git clean -fdx`、`git restore`、覆盖式 checkout、批量删除、批量移动、不可逆清理。
- 跨工作区重构、批量格式化、迁移生成物或删除运行态目录。
- 修改凭据、登录态、proxy、账号池或全局配置。

## 执行规则

- 破坏性命令必须由用户当前轮明确点名动作与目标；授权已经明确时按范围执行并验证，不再增加业务层确认。
- 删除、覆盖、移动前必须确认目标路径。
- 需要备份时先确认成功；备份失败停止依赖它的风险操作，允许只读诊断及不依赖该备份的工作。
- 不通过修改 ACL、绕过沙箱或写入未授权路径来补救失败备份。
- 即使人工选择高权限 profile，也不得绕过本仓高危资产规则。

## Worktree 路径与 Codex 使用边界

- Codex 通过命令行新建的 worktree 使用 `C:\Users\apple\worktrees\codex`，目录名包含仓库名与任务主题；新分支沿用用户级 `AGENTS.md` 的 `codex/` 命名。
- Claude Code worktree root：`C:\Users\apple\_worktrees\cc`。
- cleanup-only legacy worktree root：`C:\Users\apple\worktrees\claudecode-*`。该 root 只用于清理历史平铺 worktree，不作为新建 worktree 目标。
- Codex App 已创建的 worktree 保持原路径并优先复用，不为了统一目录而移动或重建。已有分支若绑定工作树，Codex 直接进入该工作树；没有绑定时可安全签出，不创建替代分支。
- Codex 发现同一任务已有分支或 worktree 且身份吻合时优先复用；自动命名碰撞时选择安全替代名称，用户指定目标与现有内容冲突时才停止询问，不覆盖。
- Codex 新建的 worktree 默认基于已提交内容，不默默迁移未提交改动、运行数据、依赖目录或凭据；任务依赖这些内容时明确报告缺口。
- Codex 完成任务后不自动合并、删除分支或清理 worktree。短期分支不设强制寿命；登记为本地私有或长期保留的分支和 worktree 不进入普通收尾清理。

## cleanup-worktrees 执行合同

这是 Codex 和 Claude 两端唯一的执行步骤。保留调用参数；`--repo PATH` 只能指向经核实的本仓或本仓 worktree，`--base REF` 必须可与远端 base 证据核对，不能降低合并判定或绕开保护；不能确认时只报告问题。

### 先读边界

- 操作前核对[工作区登记](10-工作区登记.md)的私有/保护范围，使用本页的 worktree 约定，按[验证与审查](30-验证与审查.md)交付结果。
- managed roots：`C:\Users\apple\worktrees\codex`、`C:\Users\apple\_worktrees\cc`。
- cleanup-only legacy root：`C:\Users\apple\worktrees\claudecode-*`；只清理历史平铺 worktree，不作为新建目标。
- transient review root：仓库内 `.claude/worktrees/agent-*`。
- protected branch：`main`、`master`、`develop`、`dev`、`release/*`、`hotfix/*`、`prod/*`。

### 审计与合并判定

1. 运行 `git status --short --untracked-files=all`、`git worktree list --porcelain`、`git for-each-ref --format='%(refname:short) %(upstream:short) %(upstream:track)' refs/heads/`。
2. 解析 `origin/HEAD` 对应 base branch。默认清理模式可定向刷新：`git fetch --no-tags origin refs/heads/<base_branch>:refs/remotes/origin/<base_branch>`；审计模式不得 fetch。审计模式下远端 base 与本机不同时只标记 `base-stale-needs-fetch` / `needs-fetch-for-cleanup`。清理模式 fetch 失败时标记 `fetch-failed-skip`，保留依赖该 base 证据的候选，不把旧缓存当成现行合并证据。
3. 对每个候选解析固定 `candidate_oid`。先运行 `git merge-base --is-ancestor <candidate_oid> <base>`，并用 `git rev-list --left-right --count <base>...<candidate_oid>` 验证 ahead=0；通过时记为祖先合并。
4. 非祖先候选才调用 `gh pr list --state merged --head <branch> --limit 100 --json number,state,mergedAt,mergeCommit,headRefName,headRefOid,baseRefName`。只保留同时满足以下条件的记录：
   - 返回记录唯一，`state=MERGED` 且 `mergedAt` 非空；
   - `baseRefName` 等于解析后的 base branch，`headRefName` 等于候选分支；
   - `headRefOid` 等于固定的 `candidate_oid`；
   - `mergeCommit.oid` 非空，且 `git merge-base --is-ancestor <mergeCommit.oid> <base>` 成功。
5. 全部通过时记为 `squash-merged-pr` 并记录 PR 编号。不得使用 patch-id、文件 diff 相似度或提交标题猜测 squash 状态。
6. `gh` 不可用、未认证、查询失败或字段缺失时记为 `pr-metadata-unavailable`；多条记录满足时记为 `ambiguous-merged-pr`；head OID 不一致时记为 `pr-head-oid-mismatch`；merge commit 未进入 base 时记为 `merge-commit-not-in-base`。这些结果均保持候选不变。

### 工作树与 ignored 内容

- 路径必须在允许 root 内，且非 locked、bare、protected/current worktree。
- 先用 `git status --short --untracked-files=all` 判断硬干净状态；tracked、staged 或 `??` untracked 任一存在即阻断。
- 再用 `git status --short --untracked-files=all --ignored=matching` 记录 ignored 摘要。普通 runtime/cache/log/data 的 `!!` 输出只报告，不单独阻断。
- 摘要会折叠整段 ignored 目录，不能用于证明目录内无凭据。必须在每个候选工作树执行 `git ls-files --others --ignored --exclude-standard -z`，按 NUL 分隔完整路径名（不得按行拆分或解释 Git 引号转义），仅检查名称与元数据，不读取文件内容。
- `ls-files -z` 仍可能把嵌套 Git 仓库折叠成目录项。任一项带尾斜杠、为空、元数据显示为目录或重解析点，或无法确认是可访问的叶文件时，记为 `ignored-enumeration-incomplete` 并保留整个候选工作树和分支；只检查该项名称和元数据，不递归进入嵌套仓库补查，不以目录名称未命中敏感词为由放行。
- 完整路径名命中凭据或登录态时跳过，包括嵌套目录中的 `.env` / `.env.*`、`auth.json`、`local.yaml`、`proxies.json`、`accounts.json`、credential/secret/token/cookie/storage-state 类文件，以及 `sms-monitor/config.json*`、`sms-monitor/private-import.txt*`。安全查询非零退出、NUL 输出无法完整解析或无法枚举时记为 `ignored-enumeration-failed`，保留候选；摘要没有命中不构成放行证据。
- Skill 不自动丢弃 dirty 内容。只有用户当前轮精确授权具体路径后，才可丢弃该路径并从第一步重新完整审计。

### 清理与审计模式

- `audit`、`audit worktrees`、`--dry-run`、`--audit`、`只审计`、`只看` 或 `列清单` 只输出审计结果，不 fetch、不删除。其余请求只有明确授权清理才进入下面步骤；启动模式不是对脏改或真实远端的额外授权。
- 对通过审计的硬干净 worktree，只执行普通 `git worktree remove <path>`。
- 祖先合并分支仍用 `git branch -d <branch>`。
- 已验证的 squash 分支仅在 worktree 移除成功且分支不再绑定其他 worktree 后，执行 `git update-ref -d refs/heads/<branch> <candidate_oid>`。expected-old-OID 不匹配时记为 `ref-changed-before-delete` 并保留分支。
- stale `origin/*` 只有在 `git ls-remote --heads origin` 成功、远端真实不存在且祖先或 squash 合并证据通过后，才逐项执行 `git branch -dr origin/<branch>`。
- `--no-prune` 跳过 stale `origin/*` 本机缓存清理。

### 禁止事项

- 不使用 `git worktree remove --force`、`branch -D`、无 expected-old-OID 的 `git update-ref -d`、`git fetch --prune`、`git remote prune origin`、未限定 remote/ref 的 prune、`git clean` 或 `reset --hard`。
- 不删除 GitHub 上真实存在的远端分支，不调用或恢复已退役的清理脚本。
- 不读取或修改凭据、token、cookie、API key、proxy secret、`.env`、`auth.json`、`local.yaml`、`proxies.json`、`accounts.json`。

### 输出

- 默认清理模式输出 `removed worktrees`、`deleted local branches`、`deleted stale origin refs`、`skipped`。
- 审计模式或异常降级时输出候选表，区分“祖先合并”和“GitHub 已验证 squash 合并”，并报告 PR 编号、结论和原因码。
- 收尾说明是否定向 fetch、是否移除 worktree、是否删除本地分支或 stale `origin/*`、是否 stage/commit/push。

## Commit 和 PR 语言

- commit message 格式：`<中文type>(<可选 scope>): <中文描述>`。
- type 字典固定为：`修复`、`新增`、`文档`、`重构`、`杂项`、`试探`、`测试`。
- scope 可选；优先用中文模块名，原始目录名或包名可读性更高时保留英文。
- 首行不超过 72 字符，结尾不加句号。
- 正文与首行之间空一行；正文使用陈述句，必要时分行列出关键事实，不使用 emoji。
- PR 标题与该 PR 主 commit 首行一致，即中文 conventional 格式。
- PR 正文使用三段中文小标题，顺序固定：`## 总结`、`## 验证`、`## 剩余风险`。
- 三段内容均使用陈述短句；无内容时写“无”，不留空标题。
- 不向仓库添加 `.github/pull_request_template.md`，避免影响非 agent 创建的 PR。
- GitHub Web UI 自动生成的 `Merge pull request #N from ...` commit 不改写。
- `git revert` / `git cherry-pick` 默认生成的 `Revert "..."` / `(cherry picked from ...)` 前缀保留英文；如手工补充说明，说明部分用中文。
- 第三方自动化产生的英文 commit 与 PR 不在本规则约束内；agent 不主动改写其历史。
- 用户当前轮明确要求英文 commit 或沿用上游英文模板时，该指令仅对该轮生效。
