# 进化流程：论文与代码对照

本文结合论文 *Harness²: Recursive Agent Harnessing for an Open World*（arXiv:2610.14224）
和本仓库代码，说明一次运行中 harness 是怎样被改进、经验是怎样积累的。第 6 节是一次真实运行的
完整记录（JobBench `bookkeeping_accounting_and_auditing_clerks`，k=2，并行模式，执行器、改进器和
评分模型都是混元 hy4-flash）。

文中的行号对应提交 `6ae564d`（当前 HEAD），代码改动后可能有偏移，以函数名为准。

## 1. 两层递归

| 论文概念 | 含义 | 代码 |
|---|---|---|
| 执行 harness H | 执行器运行时挂载的 c1..c8 组件树 | [`core/tree.py`](../harness2/core/tree.py)，布局由 `SurfaceSpec` 决定（`harness2/core/tree.py:49`） |
| 任务级递归 | 针对当前任务改进 H：Propose → Probe → Compose | [`core/recursion.py`](../harness2/core/recursion.py) |
| 改进 harness R | 指导改进器的经验库：被采纳的 harness + 经验 | [`core/library.py`](../harness2/core/library.py) |
| harnessing 级递归 | 每个任务结束后反思并更新 R | `harness2/core/selection.py:402` `reflect_adoption` + `harness2/core/library.py:224` `Library.add` |

**每个任务都从同一个初始 harness H0 出发**（`harness2/core/schedule.py:671`
读取 `adapter.base_harness()`），不会继承上一个任务的 harness。能跨任务传递的只有经验库：
改进器可以读、可以复制其中的组件，但必须用当前任务的证据重新核实。

> 实测：两个任务的 `harnesses/base/` 完全相同（4 个 always-on 文件共 643 字符，内容只有占位注释，
> 另有 4 个 README 占位符），任务 2 并没有从任务 1 的结果开始。

## 2. 调度：从一次运行到一个任务

```
run_sweep                       多个领域并发
└─ run_domain                   同一领域内按固定顺序依次执行任务，经验库随之向后传递
   └─ run_task                  一个任务
      ├─ base rollouts          k 次参考执行（两种模式共用）
      └─ _run_one_mode          对每个模式分别执行：
         ├─ run_parallel / run_sequential    任务级递归
         ├─ 选择                 k 选 1，匿名盲选
         └─ 反思 + 入库          harnessing 级递归
```

| 步骤 | 位置 | 说明 |
|---|---|---|
| CLI 入口 | `harness2/cli/run_sweep.py:131` `_main` → `harness2/cli/run_sweep.py:159` | 解析参数，调用 `schedule.run_sweep` |
| 构建任务流 | `harness2/core/schedule.py:804` `task_stream`，`harness2/core/schedule.py:130` `stream_order` | 按种子打乱的 (领域, 任务) 顺序 |
| 领域并发 | `harness2/core/schedule.py:848` `run_sweep`，`harness2/core/schedule.py:880` | 每个领域提交一个 `run_domain`，并发数由 `--workers` 决定 |
| 领域内串行 | `harness2/core/schedule.py:737` `run_domain` | 每个模式一个 `Library`（`harness2/core/schedule.py:754`）；执行第 i 个任务前用 `retain` 只保留前 i-1 个任务的条目（`harness2/core/schedule.py:769`），保证不会看到"未来"任务 |
| 单个任务 | `harness2/core/schedule.py:619` `run_task` | 见下文 |
| 命名空间 | `harness2/core/schedule.py:85` `Namespace`，`harness2/core/schedule.py:111` `ns` | `<bench>-<substrate>-<mode><k>[-s<seed>][-<tag>]`，如 `jb-oc-agg2` |

`run_task` 内部：

| 步骤 | 位置 |
|---|---|
| 工作目录放在 `agg` 命名空间下 | `harness2/core/schedule.py:659` |
| 断点续跑：已有 `summary.json` 且配置一致则跳过 | `harness2/core/schedule.py:665`，`harness2/core/schedule.py:380` `_resume` |
| k 次参考执行 `base1..k` | `harness2/core/schedule.py:673`–`harness2/core/schedule.py:679` `_roll_bases` |
| 所有 base 都没产出则整个任务失败 | `harness2/core/schedule.py:683` |
| 逐个模式执行 | `harness2/core/schedule.py:695` → `harness2/core/schedule.py:523` `_run_one_mode` |

## 3. 任务级递归：Propose → Probe → Compose

### 3.0 两种提案：INV 和 DOM 有什么区别

每一轮 Propose 都是**两个互不重叠的会话**在改同一份 `context/harness/`：k 个 INV、k 个 DOM
（`harness2/core/recursion.py:463`，顺序模式在 `harness2/core/recursion.py:616`）。
它们看到完全相同的证据（任务、base 轨迹、当前 harness、经验库），区别只在**分工**：

| | INV（invariant） | DOM（domain） |
|---|---|---|
| 管什么 | 智能体**怎么干活**：流程、工具使用、收尾 | **从业者知道什么**：交付物结构、权威来源、领域规则 |
| 典型落点 | `systemprompt.md` 的流程、`guardrails.md` 的操作规则、`tool_guidance.md`、`scripts/`、`sub_agents/` | `skills/`（默认）、`LongTermMEMORY.md` 的通用领域事实 |
| 判断标准 | 换了题材也成立的流程改进 | 只在这个职业/这类工作里成立的知识（但不应只对当前这一个案子成立） |
| 明确禁止 | 不写领域规则、必需章节、本案事实（adapt 模板 `harness2/core/prompts.py:347`，tts 模板 `harness2/core/prompts.py:516`） | 不诊断命令、重试、阅读顺序、输出路径、预算、脚本或 hook（adapt 模板 `harness2/core/prompts.py:372`，tts 模板 `harness2/core/prompts.py:542`） |

文件里有更精确的分界线。tts（JobBench 用的就是它，`harness2/benchmarks/jobbench.py:146`）
给 INV 的判断标准是一句话："如果你的编辑在题材变化后不再成立，它就属于对方"——
`harness2/core/prompts.py:526` 附近。adapt pack 则在两个模板的末尾各写一段
"另一个候选负责这部分，你只管自己的"。

为什么要拆成两份？论文的说法是让 INV 修跨领域会复发的缺陷、DOM 修当前领域的知识缺口；拆开之后，
Compose 阶段能分别知道"这条改动解决了流程问题"和"那条改动补上了领域知识"，归因比一个
大杂烩提案清楚得多（论文表 3 的 `w/o scoping` 消融：两份泛化提案只损失了 2.9/3.7 分，但归因和合并的依据
就没了）。

> 实测（任务 1）：`inv1` 只动了 `guardrails.md` 和 `tool_guidance.md`；`inv2` 写流程、操作规则和一个
> `scripts/verify_outputs.py`；`dom1`/`dom2` 写的是 `systemprompt.md` 的领域框架、`LongTermMEMORY.md`
> 和全部 skill。没有任何一个越界。到 Compose 时，`agg1` 把 dom1/dom2 的 6 个 skill 合并、把
> inv 的工具机制压到 3 条，两个维度的成果各自保留。

### 3.1 并行模式（论文 §2.2.2 Parallel Recursion）

`harness2/core/recursion.py:423` `run_parallel`

| 阶段 | 论文 | 位置 | 产出 |
|---|---|---|---|
| Propose | k 个 INV + k 个 DOM 候选，彼此独立 | `harness2/core/recursion.py:463`–`harness2/core/recursion.py:487` | `inv1, dom1, …, invk, domk` |
| Probe | 每个候选在同一任务上跑 1 次 | `harness2/core/recursion.py:495` `_roll_many` | 2k 条轨迹 |
| Compose | k 个独立组合会话，各自读取全部候选（pool） | `harness2/core/recursion.py:512`–`harness2/core/recursion.py:539` | `agg1..aggk` |
| 执行最终结果 | 每个组合结果跑 1 次 | `harness2/core/recursion.py:549` | k 个最终候选 |
| 预算校验 | R = 4k，P = 3k | `harness2/core/recursion.py:561`，`harness2/core/ledger.py:26`、`harness2/core/ledger.py:31`、`harness2/core/ledger.py:89` | |

> 实测（k=2）：`summary.json` 的 `ledger` 记录为 `R=8, expected_R=8, P=6, expected_P=6`，rollout
> 顺序为 `base1, base2, inv1, dom1, inv2, dom2, agg1, agg2`。

### 3.2 顺序模式（论文 §2.2.2 Sequential Recursion）

`harness2/core/recursion.py:565` `run_sequential`，主循环在 `harness2/core/recursion.py:600`：

1. 第 t 轮的起点是 `c{t-1}`，第一轮是 `base`（`harness2/core/recursion.py:606`）；
2. 基于当前检查点提出 `inv{t}` / `dom{t}`（`harness2/core/recursion.py:616`），并把之前所有轮次的历史作为 pool 一起提供；
3. 每个候选跑 1 次，然后组合出检查点 `c{t}`（`harness2/core/recursion.py:678`–`harness2/core/recursion.py:710`）并跑 1 次；
4. `c{t}` 成为下一轮的起点（`harness2/core/recursion.py:715`–`harness2/core/recursion.py:716`）。

最终候选是 `c1..ck`（`harness2/core/recursion.py:718`）。这里的检查点编号 `c1..ck` 和组件 c1..c8 无关。

### 3.3 一个阶段内部：`_run_stage`

提案、组合都走 `harness2/core/recursion.py:179` `_run_stage`：

1. **构建证据目录**：`harness2/core/context.py:105` `build`，落盘在
   `<task>/context/<label>/`。证据都以文件形式提供，不会为了塞进 prompt 而截断：

   ```
   task.md                  任务原文
   source/                  任务输入文件（如 bank_statement_dec2024.csv）
   rollouts/<label>.md      完整轨迹（实测每条 1,265–1,885 行）
   deliverables/<label>.md  交付物
   harness/                 待编辑的 c1..c8 树
   library/                 同领域之前任务的条目（库为空时整个目录不存在）
   pool/<label>/            候选 harness、harness.diff、rollout.md、produced.md（仅组合阶段）
   decisions/<label>.md     各提案会话的 notes（仅组合阶段）
   ```

   `MISSION.md` 由 `harness2/core/context.py:521` `mission` 生成，在会话工作区里
   写入（`harness2/core/proposer.py:245`），不保存在 `context/<label>/` 下；
   完整的 mission、回复和元数据保存在审计目录 `runs/<bench>/adapt/_audit/<namespace>/`
   （`harness2/cli/run_sweep.py:151`）。库目录只有在至少有一条
   `EXPERIENCE.md` 时才会交给会话（`harness2/core/library.py:161` `context_dir`，
   复制在 `harness2/core/context.py:164`）。
2. **调用改进器会话**：`harness2/core/recursion.py:241`，即 `harness2/core/proposer.py:117` `Proposer.call`。通道有两种：OpenCode（`harness2/core/proposer.py:244`）和 Claude CLI（`harness2/core/proposer.py:201`）。会话直接修改 `context/harness/` 里的文件，改完的磁盘内容就是提案，没改动的文件自动继承。
3. **校验**：`harness2/core/recursion.py:149` `_accept_tree`。依次执行：
   - 通用校验 `harness2/core/tree.py:441` `validate`，包括 skill 触发句（`harness2/core/tree.py:372`）、脚本引用（`harness2/core/tree.py:422`）、插件 hook（`harness2/core/tree.py:317`）；
   - 基准自己的 `adapter.validate_tree`（`harness2/core/spec.py:242`）；
   - 检查树中没有评分痕迹（`harness2/core/context.py:493`）。
4. **重试与回退**：总共尝试 `STAGE_ATTEMPTS = 2` 次（`harness2/core/recursion.py:36`）。校验报错会原样附在下一次的 mission 后面；如果仍然失败，就沿用 `fallback`（并行模式是 base，顺序模式是当前检查点），并记录这次回退。

> 实测：两个任务的 12 个阶段全部 `attempts: 1`，`fell_back` 和 `kept_base` 都为空，没有触发重试。

所有 prompt 都在 [`core/prompts.py`](../harness2/core/prompts.py)：

每个基准通过 `BenchPrompts.prompt_pack` 选一套措辞（`harness2/core/spec.py:103`）：
`adapt` 是默认，`tts` 给 JobBench 用。两套的**结构和段落语义相同**，只是文字不同，行号也各有一套。

| 角色 | 论文 | 构建函数 | 在 tts pack 下 | 共享段落 | 调用点 |
|---|---|---|---|---|---|
| 提案（INV / DOM） | Prompt 1 / 2 | `harness2/core/prompts.py:824` `propose`；INV 模板 `harness2/core/prompts.py:347` `_INV_TEMPLATE`、DOM 模板 `harness2/core/prompts.py:372` `_DOM_TEMPLATE` | `harness2/core/prompts.py:675` `_tts_propose`；`harness2/core/prompts.py:516` `_TTS_INV`、`harness2/core/prompts.py:542` `_TTS_DOM` | `ANSWER_FREE` `harness2/core/prompts.py:38`、`EVIDENCE_BOUNDARY` `harness2/core/prompts.py:56`、surface 表 `harness2/core/prompts.py:95` | 并行 `harness2/core/recursion.py:475`、顺序 `harness2/core/recursion.py:631` |
| 并行组合 | Prompt 3 | `harness2/core/prompts.py:893` `aggregate` | `harness2/core/prompts.py:711` `_tts_aggregate` | 同上 | `harness2/core/recursion.py:526` |
| 顺序组合 | Prompt 4 | `harness2/core/prompts.py:964` `compose_round` | 无独立 tts 版，k=1 时用 `aggregate`，否则用同一函数 | 同上 | `harness2/core/recursion.py:681`–`harness2/core/recursion.py:683` |
| 最终选择 | Prompt 5 | `harness2/core/prompts.py:1040` `select` | `harness2/core/prompts.py:774` `_tts_select` | `POOL_*_SELECT` `harness2/core/prompts.py:66`、`EVIDENCE_BOUNDARY_SELECT` `harness2/core/prompts.py:86` | `harness2/core/selection.py:312` |
| 经验反思 | Prompt 6 | `harness2/core/prompts.py:1105` `experience` | `_distil` 在 Prompt 6 后追加"WHAT HAPPENED"块 | `ANSWER_FREE` | `harness2/core/selection.py:468` |

"禁词"检查作用于所有 pack：`BenchPrompts` 拒绝含 benchmark/evaluation/grader/rubric/score 的文本
（`harness2/core/spec.py:121`），每个 prompt 结尾的 `ANSWER_FREE` 再对模型说一遍
"上下文里没有评分标准"。

## 4. 选择与反思

都在 `harness2/core/schedule.py:523` `_run_one_mode` 中依次调用。

**选择**（论文 §2.2.2 Final Selection）

- 候选池只包含 k 个最终候选（`agg1..k` 或 `c1..k`），不包含 base：`harness2/core/selection.py:93` `selection_pool`。
- k=1 时不调用选择器，直接交付：`harness2/core/schedule.py:562`，`harness2/core/selection.py:360` `trivial_selection`。
- k>1 时进行匿名盲选：`harness2/core/selection.py:268` `run_selection`。候选被重命名为 A/B/…（`harness2/core/selection.py:294`），只提供渲染后的交付物（`harness2/core/selection.py:305`），从回复的 ```` ```choice ```` 代码块中解析结果（`harness2/core/selection.py:33`）。

**反思**（论文 §2.3）

- `harness2/core/selection.py:402` `reflect_adoption`：把所有候选、base harness、组合决策和 `adoption.json` 放进 `reflection/` 目录，再做一次泄漏检查（`harness2/core/selection.py:444`–`harness2/core/selection.py:445`）。
  其中 `context/harness/` 是**被采纳的** harness，`base_harness/` 是 H0。
- `harness2/core/selection.py:454` `_distil` 把整个目录复制成 `<目录>.experience`（`harness2/core/selection.py:477`）交给会话，让改进器对每个修改过的组件输出 `<edits>` 判定，并输出最多一条 `<experience>`（cue / lesson / evidence / confidence）。`<edits>` 写回原目录的 `edits.md`。

> 注意：反思目录 `pool/<label>/harness.diff` 是相对 `context/harness/`（即被采纳的 harness）计算的
> （`harness2/core/context.py:306`），不是相对 H0。所以被采纳候选自己的 diff
> 一定为空。实测任务 2 的反思器据此写出"agg1 carried no edits at all (empty harness.diff)"，这句话的
> 意思是"agg1 与自己相同"，而不是"agg1 没改 H0"。prompt 要求对比的是 `base_harness/`。

**入库**

- `harness2/core/schedule.py:608`：只有当解析出的 cue、lesson、evidence 都**非空**时（`harness2/core/selection.py:500`，`harness2/core/library.py:90` `has_experience`）才写入经验库。反思器回复 `NO_ENTRY`、没有 `<experience>` 块或会话失败时，这个任务不留条目。
- `harness2/core/library.py:224` `add` 保存被采纳的完整 harness 树和 `EXPERIENCE.md`，然后调用 `harness2/core/library.py:328` `rebuild_index` 重建 `INDEX.md`。

> 实测发现的问题：检查只看"非空"，不看内容。任务 1 的反思器（hy4-flash）把 Prompt 6 输出格式里的
> 占位文本原样抄了回来——`cue: <the shape of situation this applies to>`、
> `lesson: <the transferable operation, naming the component>` 等——这些字符串非空，于是通过检查。
> 结果任务 1 的条目被写进了库：harness 树是真实的 agg1，但 `EXPERIENCE.md` 的"What each edit did"
> 和"Transferable lesson"两节全是模板占位符，`INDEX.md` 里的 cue 也是占位符。任务 2 的反思正常。
> 用较弱的模型做改进器时，这种情况值得在代码里拦截（例如拒绝形如 `<...>` 的字段值）。

## 5. 评分（独立于方法）

`harness2-judge`（`harness2/cli/judge.py:158`）在运行结束后读取每个任务的 selection 记录，**只给被选中的那份交付物打分**，结果写到命名空间目录下的 `judged.json`。方法代码从不导入 [`core/judge.py`](../harness2/core/judge.py)，`RunView`（`harness2/core/spec.py:177`）不带分数；面向改进器的文本中禁止出现评分相关词汇（`harness2/core/spec.py:121`），答案文件由各基准的 `leak_globs` 隐藏（如 `harness2/benchmarks/jobbench.py:518`），构建证据目录时也会检查（`harness2/core/context.py:399`）。评分失败记为 `None`，不计入分母。

## 6. 实测例子：JobBench bookkeeping 领域，两个任务，k=2 并行

### 6.1 运行配置与磁盘布局

```bash
HARNESS2_RUNS_DIR=.../runs/case-bkk \
harness2 --bench jb --k 2 --mode parallel \
  --only-domains bookkeeping_accounting_and_auditing_clerks
```

`config.json` 记录：执行器 `hunyuan/hy4-flash`，改进器 `hunyuan/hy4-flash`，评分 `hy4-flash`
（经转发服务 `http://127.0.0.1:8766/v1`），`seed: null`，任务顺序 task1 → task2。

```
runs/case-bkk/jb/
├─ adapt/jb-oc-agg2/                       命名空间（runs_root_for = <runs>/jb/adapt）
│  ├─ config.json                          本次运行的模型与任务选择，阻止不兼容的续跑
│  ├─ judged.json                          harness2-judge 的输出
│  └─ bookkeeping_accounting_and_auditing_clerks__task1/   任务目录（"/" 换成 "__"）
│     ├─ summary.json                      各阶段、账本、选择、经验的完整记录
│     ├─ harnesses/{base,inv1,dom1,inv2,dom2,agg1,agg2}/   每个阶段的 c1..c8 树
│     ├─ context/{inv1,dom1,inv2,dom2,agg1,agg2}/          每个改进会话看到的证据目录
│     ├─ selection/agg2/                   选择器的目录：task.md、source/、candidates/A.md、B.md、selection.json
│     └─ reflection/agg2/ 与 agg2.experience/   反思的证据目录及交给会话的副本；edits.md、adoption.json
├─ dataset/<domain>/<task>/model_output/<ns>__<domain>__<task>__<label>/   每次 rollout 的输出
└─ library/jb/k2-oc/agg/bookkeeping_accounting_and_auditing_clerks/        经验库（模式 agg）
   ├─ INDEX.md
   └─ harnesses/<task>/{harness/, EXPERIENCE.md}
```

`selection/agg2`、`reflection/agg2` 中的 `agg2` 是"模式 agg + k=2"（`f"{mode}{k}"`），不是阶段标签
`agg2`。经验库根目录由 [`cli/_common.py`](../harness2/cli/_common.py) `library_root_for` 和
`harness2/core/library.py:424` `root_for` 拼成 `<runs>/library/<bench>/k<k>-<substrate>/<mode>/<domain>/`，
所以路径里会出现两次 `jb`。

### 6.2 任务 1（经验库为空）

任务：Meridian Digital Solutions 的 Q1 2024 银行对账、差异调查，并根据 2024 年 IRS Schedule C 出报税
材料。工作目录里有总账、银行流水、科目表；AP 子账模板和 Schedule C PDF 需要从外部获取。

**① 参考执行**：`base1`、`base2` 都用 H0 跑完（轨迹分别 1,874 行和 1,885 行）。提案者在轨迹里找到的
问题包括：两次都用 `webfetch(format=text)` 抓 IRS 的 PDF，把大段原始 PDF 字节灌进上下文；
`base2` 只试了一个错误的 ExcelX 域名，拿到 503 后就宣布 AP 子账拿不到；`base1` 写公式时没存缓存值，
重新打开时关键单元格是空的；两次都直到运行后期才第一次写出交付物。

**② Propose**：4 个会话都是一次通过校验。

| 阶段 | 编辑（据 notes） | 树大小 |
|---|---|---|
| `inv1` | `guardrails.md` 3 条规则（外部源要先找到再说找不到、写入前核对控制总数、交付前用独立读取器复核）；`tool_guidance.md` 4 条（不要 text 模式抓 PDF、确认表格年份版本、遇 403 换浏览器 UA、openpyxl 缓存值） | 2,375 字符 |
| `dom1` | `systemprompt.md` 一行领域框架 + 4 个 skill 触发句；`LongTermMEMORY.md` 7 条通用记账事实；4 个 skill：`source-of-truth-triage`、`bank-reconciliation`、`vendor-payment-audit`、`schedule-c-mapping` | 10,587 字符 |
| `inv2` | `systemprompt.md` 四步流程；`guardrails.md` 5 条规则；新增 `scripts/verify_outputs.py` | 8,917 字符 |
| `dom2` | `guardrails.md` 6 个触发句；`LongTermMEMORY.md`；6 个 skill（含 `authoritative-source-acquisition`、`incomplete-ledger-reconciliation`、`vendor-ap-audit`、`reconciliation-workpaper-qc`） | 18,892 字符 |

**③ Probe**：4 个候选各跑一次。

**④ Compose**：`agg1`、`agg2` 互不可见，各自读 `pool/` 里 4 个候选及其轨迹，notes 按
`kept|revised|dropped -> 编辑 -> 证据` 的格式逐条记录决定。

- `agg1`（22,428 字符）：把 6 个触发句统一放进 `guardrails.md`，合并 dom1/dom2 的 skill 为 6 个
  （`source-of-truth-triage` 由 dom1 和 dom2 合并），`tool_guidance.md` 只保留 3 条工具机制，
  不保留 `verify_outputs.py`。
- `agg2`（18,287 字符）：保留 inv2 的 `scripts/verify_outputs.py`，去掉 `authoritative-source-acquisition`。
- 两者的 `similarity.mean_line_jaccard = 0.038`，几乎是两份完全不同的 harness。

`agg1` 最终的 `guardrails.md`：

```
When a supplied ledger conflicts with the task premise or another record, ..., load the `source-of-truth-triage` skill.
When reconciling a bank statement to the general ledger cash balance ..., load the `bank-reconciliation` skill.
When auditing vendor bank withdrawals against an accounts-payable subledger ..., load the `vendor-payment-audit` skill.
When mapping general-ledger expenses to IRS Schedule C lines ..., load the `schedule-c-mapping` skill.
When the task names an external source that is not in the working folder, load the `authoritative-source-acquisition` skill.
Before finalizing reconciliation, audit or tax deliverables, load the `reconciliation-workpaper-qc` skill.
```

**⑤ 选择**：`id_map = {A: agg2, B: agg1}`，选 B（即 `agg1`）。理由摘录：B 的银行滚动余额、调整分录、
双边调节表、Schedule C 跨文件都能对上；A 有跨文件不一致（如 line 26 的 51,000 与 CSV 的 56,861.39）、
Schedule C 用了收付实现制，并留有未解析的 "see EXC-..." 引用。

**⑥ 反思与入库**：反思器（hy4-flash）把 `<edits>` 和 `<experience>` 都写成了模板占位符（见第 4 节
的"实测发现的问题"）。因为字段非空，`Library.add` 仍然写入了条目：`harnesses/…task1/harness/` 是真实的
agg1 树（6 个 skill，3,333 字符 always-on 文本），`EXPERIENCE.md` 只有"Why this was chosen"一节有真实内容。

### 6.3 任务 2（经验库里有任务 1）

任务：Greenfield Landscaping 2024 年 12 月月结——银行与现金簿双边对账、差异清单、AP 调节、Schedule C
映射等，五个 sheet 的工作簿。与任务 1 是同一职业、同一类工作，但公司、期间、文件都不同。

- `run_domain` 先 `retain([task1])`，库里只有任务 1 的条目；每个改进会话的 `context/<label>/library/`
  下都能看到它。任务 2 仍从 H0 开始（`harnesses/base/` 与任务 1 相同）。
- **经验库被实际复用了**。按文本相似度把任务 2 各候选与库里任务 1 的 harness 对比：

  | 候选 | 6 个 skill 与库中同名 skill 的相似度 | 说明 |
  |---|---|---|
  | `dom1` | 0.93–1.00 | notes 原话："copied from the adopted task1 harness in context/library, whose experience record says it won on cross-file ties, AJEs, two-sided bridge, USD aging and Schedule C." |
  | `dom2` | 0.88–1.00 | 同样复制了 6 个 skill，再按本任务轨迹改写部分步骤 |
  | `inv1` / `inv2` | 无 skill | INV 只管流程和工具，各自只写了约 2,000 字符的 guardrails 和 tool guidance，没有复制库里的组件 |

  复用时也按本任务证据做了核实和修改，例如 `agg1` 的 `bank-reconciliation` 合并了 dom1 的"从第一行推
  期初余额"和 dom2 的"重复扣款 = 一笔费用 + 一笔应收""未解释差额只披露、不入账"。
- **Compose**：`agg1`（27,224 字符）与 `agg2`（26,279 字符）都保留了 6 个 skill，`mean_line_jaccard = 0.634`，
  比任务 1 的 0.038 高得多——两个独立的组合会话都以同一个库条目为起点，结果趋同。
- **选择**：`id_map = {A: agg1, B: agg2}`（与任务 1 的顺序相反，说明匿名 ID 确实打乱了），选 A（`agg1`）。
  理由：A 把银行余额和现金簿余额都调到同一个真实余额 $34,189.38，分录自平衡、没有倒挤；B 自己写明
  "does NOT tie"，留下 $9,907.45 差额，还把 $567 的贷款本金记成了 Schedule C line 16b 利息。
- **反思**：这次正常。`edits.md` 对 10 个组件逐一给出判定，其中 7 个是 `confounded`（同一候选同时改了多个
  组件，无法归因），1 个 `helped`，2 个 `no observed effect`。唯一 `helped` 的是 `tool_guidance.md` 中
  "不要 text 模式 webfetch PDF"这条规则，依据是 8 次 rollout 的一致对比：有这条规则（或加载了携带它的
  skill）的 5 次（agg1、agg2、inv1、inv2、dom1）都没有用 text 模式抓 PDF，没有的 3 次（base1、base2、dom2）都把原始 PDF 字节灌进了上下文。
  据此写出的经验：

  ```
  cue:    任务点名了一个不在工作目录里的二进制来源（官方表格、法规或手册 PDF）
  lesson: 在 tool_guidance.md 保留"不要 webfetch PDF/二进制 URL；下载到本地、用本地库解析、核对发行方/年份/版本"，
          并在 guardrails.md 保留加载 authoritative-source-acquisition skill 的触发句；两处不要同时删掉
  confidence: high（仅限这条窄规则）
  ```

  这正是论文 Prompt 6 所要求的风格：宁可标 `confounded`，也不编造归因；只把有执行对比支撑的窄规则写成经验。

### 6.4 结果

| | 任务 1 | 任务 2 |
|---|---|---|
| 账本 R / P | 8 / 6 | 8 / 6 |
| 回退 / 保持 base | 0 / 0 | 0 / 0 |
| 采纳 | `agg1` | `agg1` |
| 采纳的 harness | 6 个 skill，22,428 字符 | 6 个 skill，27,224 字符 |
| 经验条目 | 写入，但经验内容是占位符 | 写入，内容正常 |
| 评分（`judged.json`） | 34 / 88 = 38.6% | 6 / 52 = 11.5% |

- 评分模型与执行器、改进器都是 hy4-flash，分数只能作参考，不能和论文结果直接比较；只有两道题，也
  不能据此判断任务 2 是否因为经验库变好或变差（两道题难度不同，且没有对照组）。
- 所有 `usd` 都是 0：OpenCode 不知道混元的价格（见 [HUNYUAN.md](HUNYUAN.md)）。

想要看出经验库的作用，需要对同一组任务再跑一次不带经验库的对照（论文表 3 的 "w/o library"），
或者跑更长的任务流。

## 7. 其他配置下的差异

| 配置 | 区别 |
|---|---|
| `--k 1` | 只有 `base1`、`inv1`、`dom1`、`agg1`：4 次 rollout、3 个会话；不调用选择器（`trivial_selection`）。论文主表的结果就是这个配置 |
| `--mode sequential` | 每轮在上一检查点上改，上一检查点自己的 rollout 是本轮的 on-policy 证据；组合时可以恢复以前被否掉的改动，也可以原样回到更早的检查点；最后从 `c1..ck` 中选择 |
| `--mode parallel,sequential` | 两种模式共用同一组 `base1..k`；经验库按模式分开（`run_domain` 为每个模式建一个 `Library`） |
