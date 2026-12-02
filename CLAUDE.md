# CLAUDE.md

本文件为 Claude Code (claude.ai/code) 在本仓库中工作时提供指引。

## 项目简介

Harness²（"harness2"）是一个关于**递归式智能体 harness 优化**的研究框架：在模型权重不变的前提下，通过 Propose–Probe–Compose 针对每个任务改进智能体外围的 *harness*（system prompt、guardrails、memory、tool guidance、subagents、skills、scripts、plugins，即"c1..c8 组件树"），并把被采纳的 harness 和经验教训存入按领域划分的经验库，供后续任务使用。支持三个基准：JobBench `jb`、LAB `lab`、WorkBuddy-Bench `wb`；两种执行器：OpenCode `oc`、Codex `cx`。

对应论文 *Harness²: Recursive Agent Harnessing for an Open World*（arXiv:2610.14224）。论文术语与代码的对应：**任务级递归**（task-level recursion，Propose–Probe–Compose）= `core/recursion.py`；**harnessing 级递归**（更新"改进 harness"，即经验库）= `core/selection.py` 的反思 + `core/library.py`；**INV / DOM** = 每轮的两个限定范围的提案：INV 管智能体"怎么干活"（流程、工具使用、收尾），DOM 管"从业者知道什么"（领域知识、交付物结构）。

## 常用命令

目标平台是 **Linux + Python 3.12**（包本身允许 3.12–3.13）。部分代码依赖 3.11+ 标准库（`tomllib`）和 POSIX 路径（`/tmp`），因此在旧版 Python 或 Windows 上测试会失败。

```bash
uv venv --python 3.12 .venv && source .venv/bin/activate
uv pip install -e '.[render]'            # 使用 Codex/Vertex bridge（harness2-bridge）时再加上 ,bridge

# 测试（标准库 unittest，不是 pytest）
python -m unittest discover -s tests
python -m unittest tests.test_workflow
python -m unittest tests.test_workflow.WorkflowTests.<test_name>

# Lint（配置见 pyproject.toml：行宽 100，规则 E4/E7/E9/F/I；排除 third_party/ 和 dependencies/）
ruff check .

# 离线端到端演示：真实的递归与经验库代码 + 确定性编辑器，无需任何凭据
harness2-demo --output runs/demo --k 2
```

基准流程（会调用模型，**会产生费用**：每个任务 = 4k 次执行器 rollout + 3k 次改进器会话）：

```bash
harness2-setup lab                       # 把固定版本的上游仓库克隆到 dependencies/，并应用 third_party/patches
harness2-check --bench lab               # 离线就绪检查，不调用模型
harness2 --bench lab --k 1 --mode parallel --only-domains antitrust-competition --max-tasks 1 [--dry-run]
harness2-judge  --bench lab --k 1 --mode parallel
harness2-report --bench lab --k 1 --mode parallel
```

`--mode` 可以写逗号列表（`parallel,sequential`），两种模式共用同一组 base rollout。`harness2` 加 `--dry-run` 只打印任务流和命名空间，不创建 proposer、不触碰执行器。judge 和 report 必须使用与 run 相同的基准、`--substrate`、`--subset`（仅 wb：office|web|code）、`--k`、`--mode` 和 `--seed`。`scripts/run_{lab,jobbench,workbuddy}.sh` 会依次执行 check→run→judge→report（环境变量：`SUBSTRATE`、`K`、`MODE`、`SUBSET`）。重复执行同一条命令即可断点续跑。

配置来自 `.env`（参见 `.env.example`；shell 中已设置的变量优先）：`HARNESS2_SOLVER_MODEL`（OpenCode 的 `provider/model` 格式）、`HARNESS2_IMPROVER_MODEL`、`HARNESS2_JUDGE_MODEL`（裸模型 ID）、`HARNESS2_JUDGE_BASE_URL` / `HARNESS2_JUDGE_API_KEY`（OpenAI 兼容的评分端点）、`HARNESS2_RUNS_DIR`、`HARNESS2_CODEX_*`、`HARNESS2_HUNYUAN_*`。所有设置和依赖版本都在 `harness2/config.py` 中。更完整的说明见 `docs/SETUP.md`、`docs/BENCHMARKS.md`、`docs/EXPERIMENTS.md`；进化流程与论文的逐行对照见 `docs/WORKFLOW.md`。

### 混元模型（本 fork 新增）

模型 ID 以 `hunyuan/` 开头时（如 `HARNESS2_SOLVER_MODEL=hunyuan/hy4-flash`），请求经过本地转发服务 `harness2-hunyuan`（`harness2/cli/hunyuan.py`）发往混元网关。转发服务会补上网关需要的 `llm-prx-key` / `llm-prx-model` 请求头，运行实验前必须在后台运行（默认端口 8766）。`bash requirements.sh [jb|lab|wb]` 会一次完成安装、`harness2-setup`、（重新）启动转发服务和 `harness2-check`；它要求先激活一个非 base 的 conda 环境（Python 3.12/3.13），用 `pip` 而不是上面的 `uv venv` 流程安装。网关地址和密钥放在 `.env` 的 `HARNESS2_HUNYUAN_URL` / `HARNESS2_HUNYUAN_KEY`。`config.py` 在导入时把 OpenCode 的提供商配置写进 `OPENCODE_CONFIG_CONTENT`，所有 OpenCode 子进程都会继承。支持执行器（OpenCode）、改进器和 JobBench 评分；不支持 Codex、WorkBuddy 和 LAB 评分。详见 `docs/HUNYUAN.md`。

## 架构

三个维度严格分离（见 `harness2/core/spec.py`）：

- **方法**：`harness2/core/`，与基准和执行器都无关。
- **执行器（substrate）**：`harness2/substrate/`（接口在 `base.py`；实现为 `opencode.py`、`codex.py`）。每个执行器负责自己的 `SurfaceSpec`（c1..c8 在磁盘上的位置、上限、校验器）、安装模式、CLI 约定和轨迹渲染。不同部署间的差异以值的形式放在 `Install.extras` 中，而不是写成子类。
- **基准**：`harness2/benchmarks/` 中的适配器，实现 `spec.py` 里的 `BenchmarkAdapter` 协议并提供一个 `BenchSpec` 值。`harness2/demo.py` 是一个最小的参考适配器。

核心流程：

- `cli/run_sweep.py` → `core/schedule.py`：`run_sweep` → `run_domain` → `run_task`。不同领域并发运行（`--workers`）；同一领域内的任务按带种子的固定顺序依次运行，因为每个任务都会读取同领域之前任务的经验库条目。`schedule.ns()` / `Namespace` 是**唯一**构建和匹配运行命名空间的地方，格式为 `<bench>-<substrate>-<mode><k>[-s<seed>][-<tag>]`；磁盘上的 mode 记为 `agg`（parallel）或 `seq`（sequential）。
- `core/recursion.py`：`run_parallel` / `run_sequential`。两种模式消耗相同的预算（R=4k 次 rollout，P=3k 个改进阶段，由 `core/ledger.py` 记账）。无效的提案会带着校验错误重试一次，仍失败则沿用当前 harness。阶段标签：`base1..k`（参考 rollout，存放在 `agg` 命名空间下，两种模式共用）、`inv{i}` / `dom{i}`（提案及其 probe）、并行模式的 `agg{i}` 和顺序模式的 `c{t}`（组合结果，即最终候选）。注意顺序模式的检查点 `c1..ck` 与组件 `c1..c8` 是两回事。
- `core/proposer.py`：改进器会话（OpenCode 或 Claude CLI 通道，见 `ChannelSpec`）在隔离的工作区中运行。`core/context.py` 负责构建该工作区：证据（任务、完整轨迹、交付物、harness 树、经验库）以**文件**形式提供，prompt 只是一个简短的 `MISSION.md` 指针，内容不会为塞进 prompt 而被截断。
- `core/tree.py`：读取、校验、写入、对比 c1..c8 树，由 `SurfaceSpec` 参数化。编辑约定是"省略即继承"：提案只输出改动过的文件。
- `core/selection.py`：对最终输出做盲选（匿名化）并进行反思；`core/library.py` 按领域保存被采纳的完整树和 `EXPERIENCE.md`，作用域限定在单次运行和单个模式内。
- `core/runmark.py`：完成标记，记录 harness 的指纹（以及可选的任务输入指纹），确保续跑时不会复用其他配置产生的 rollout。
- `core/judge.py` / `cli/judge.py` / `cli/report.py`：评分**只在**选择完成之后进行，且只针对被选中的那次运行。`cli/_common.py` 定义了 run_sweep 写入、judge/report 读取的磁盘约定。

### 必须保持的不变量

- **方法代码不能接触答案。** `RunView` 永远不带分数；方法代码不导入 `core/judge.py`。`BenchPrompts` 会拒绝包含 "benchmark"、"evaluation"、"grader"、"rubric"、"score" 的文本：prompt 描述的是工作本身，而不是怎么衡量它。适配器在向改进器展示任务前会去掉评分标准（例如 LAB 的 `_task_json`）；`leak_globs` 用于隐藏答案文件。
- **评分失败记为 `None`，不是 0**，并且不计入分母；重新评分失败时，不能覆盖已有的有效评分记录。
- 所有 prompt 都在 `core/prompts.py` 中，且各基准共用同一套；基准相关的文本只通过 `BenchPrompts` 的字段传入，执行器相关的文本只通过 surface 区块传入。
- 子进程拿到的是清洗过的环境变量（`config.SCRUB_ENV` / `scrub_env`），每个子进程只保留它自己调用模型所需的凭据。
- `adapter.validate_tree` 的报错会原样反馈给改进器作为重试依据，因此要写成可操作的说明，并一次列出所有问题。

## 仓库目录说明

- `third_party/` 存放运行器覆盖文件（`jb_runner`、`lab_runner`、`wb_runner`）和 `patches/*.diff`，由 `harness2/install.py` 应用到上游仓库。这些文件的哈希记录在 `dependencies/ASSETS.json` 中，修改后用 `python scripts/check_provenance.py` 校验。
- `dependencies/` 由 `harness2-setup` 生成（除 README/PINNED/ASSETS 外均被 gitignore）。每个基准在自己的仓库目录里有独立的 `.venv`，程序会自动选用，不要手动激活。
- `tests/fixtures/` 以 `.txt` 形式收录了上游的评分代码，并附有 `PROVENANCE.json`。
- 输出写到 `runs/`（或 `HARNESS2_RUNS_DIR`）。更换模型或任务选择时请使用新的输出目录；已保存的配置会阻止不兼容的续跑。
- 源文件带有 Apache-2.0 Google LLC 许可证头，新文件也要加上。
