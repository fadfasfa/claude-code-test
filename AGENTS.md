# claudecode：Codex 入口

本仓是多工作区母仓，根层负责治理与工具，不是默认业务写入面。通过[工作区登记](docs/当前规则/10-工作区登记.md)定位所属项目及其本地入口，通过[文档索引](docs/index.md)选读专项规则。

- 开始任务先运行 `git status --short`。简报已有无关改动并绕开，不覆盖、不回滚、不暂存；只有与本轮拟改文件实际重叠时，才单独处理冲突。
- 不读取或修改凭据、token、auth、cookie、API key、proxy secret、`.env`、`auth.json`、`local.yaml`、`proxies.json`、`accounts.json`。Codex 出口、代理、账号池与路由维护不是普通仓库任务的一部分。
- 普通 Git 授权依用户级 `AGENTS.md`。本仓对用户当前轮明确要求修复已有开放 PR 的任务有一项窄例外：包含必要验证、commit 和向当前 PR 分支普通 push。动 Git 前读[本仓 Git 与高危操作](docs/当前规则/20-Git与高危操作.md)，按其中的触发条件、校验和停止规则执行；不据此扩大其他权限。
- 两端独立工作，使用各自原生入口。不恢复[已退役的 CC-CX 流程](docs/当前规则/90-退役边界.md)，不新增通用流程 skill、bridge、wrapper 或默认 reviewer 门禁。
- 修改后按[验证与审查](docs/当前规则/30-验证与审查.md)回报结果和未验证点。纯问答直接回答，不附无关操作回执。
