# 进化流程：论文与代码对照

本文结合论文 *Harness²: Recursive Agent Harnessing for an Open World*（arXiv:2610.14224）
和本仓库代码，说明一次运行中 harness 是怎样被改进、经验是怎样积累的，并给出一个小例子。
文中的行号对应提交 `90bd4d7`，代码改动后可能有偏移，以函数名为准。

## 1. 两层递归

| 论文概念 | 含义 | 代码 |
|---|---|---|
| 执行 harness H | 执行器运行时挂载的 c1..c8 组件树 | [`core/tree.py`](../harness2/core/tree.py)，布局由 `SurfaceSpec` 决定（[`tree.py:41`](../harness2/core/tree.py#L41)） |
| 任务级递归 | 针对当前任务改进 H：Propose → Probe → Compose | [`core/recursion.py`](../harness2/core/recursion.py) |
| 改进 harness R | 指导改进器的经验库：被采纳的 harness + 经验 | [`core/library.py`](../harness2/core/library.py) |
| harnessing 级递归 | 每个任务结束后反思并更新 R | [`selection.py:402`](../harness2/core/selection.py#L402) `reflect_adoption` + [`library.py:106`](../harness2/core/library.py#L106) `Library.add` |

**每个任务都从同一个初始 harness H0 出发**（[`schedule.py:671`](../harness2/core/schedule.py#L671)
读取 `adapter.base_harness()`），不会继承上一个任务的 harness。能跨任务传递的只有经验库：
改进器可以读、可以复制其中的组件，但必须用当前任务的证据重新核实。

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
| CLI 入口 | [`cli/run_sweep.py:131`](../harness2/cli/run_sweep.py#L131) `_main` → [`run_sweep.py:159`](../harness2/cli/run_sweep.py#L159) | 解析参数，调用 `schedule.run_sweep` |
| 构建任务流 | [`schedule.py:804`](../harness2/core/schedule.py#L804) `task_stream`，[`schedule.py:130`](../harness2/core/schedule.py#L130) `stream_order` | 按种子打乱的 (领域, 任务) 顺序 |
| 领域并发 | [`schedule.py:848`](../harness2/core/schedule.py#L848) `run_sweep`，[`schedule.py:880`](../harness2/core/schedule.py#L880) | 每个领域提交一个 `run_domain`，并发数由 `--workers` 决定 |
| 领域内串行 | [`schedule.py:737`](../harness2/core/schedule.py#L737) `run_domain` | 每个模式一个 `Library`（[`:754`](../harness2/core/schedule.py#L754)）；执行第 i 个任务前用 `retain` 只保留前 i-1 个任务的条目（[`:769`](../harness2/core/schedule.py#L769)），保证不会看到"未来"任务 |
| 单个任务 | [`schedule.py:619`](../harness2/core/schedule.py#L619) `run_task` | 见下文 |
| 命名空间 | [`schedule.py:85`](../harness2/core/schedule.py#L85) `Namespace`，[`schedule.py:111`](../harness2/core/schedule.py#L111) `ns` | `<bench>-<substrate>-<mode><k>[-s<seed>][-<tag>]`，如 `jb-oc-agg2` |

`run_task` 内部：

| 步骤 | 位置 |
|---|---|
| 工作目录放在 `agg` 命名空间下 | [`schedule.py:659`](../harness2/core/schedule.py#L659) |
| 断点续跑：已有 `summary.json` 且配置一致则跳过 | [`schedule.py:665`](../harness2/core/schedule.py#L665)，[`schedule.py:380`](../harness2/core/schedule.py#L380) `_resume` |
| k 次参考执行 `base1..k` | [`schedule.py:673`](../harness2/core/schedule.py#L673)–[`679`](../harness2/core/schedule.py#L679) `_roll_bases` |
| 所有 base 都没产出则整个任务失败 | [`schedule.py:683`](../harness2/core/schedule.py#L683) |
| 逐个模式执行 | [`schedule.py:695`](../harness2/core/schedule.py#L695) → [`schedule.py:523`](../harness2/core/schedule.py#L523) `_run_one_mode` |

## 3. 任务级递归：Propose → Probe → Compose

### 3.1 并行模式（论文 §2.2.2 Parallel Recursion）

[`recursion.py:354`](../harness2/core/recursion.py#L354) `run_parallel`

| 阶段 | 论文 | 位置 | 产出 |
|---|---|---|---|
| Propose | k 个 INV + k 个 DOM 候选，彼此独立 | [`recursion.py:379`](../harness2/core/recursion.py#L379)–[`398`](../harness2/core/recursion.py#L398) | `inv1, dom1, …, invk, domk` |
| Probe | 每个候选在同一任务上跑 1 次 | [`recursion.py:404`](../harness2/core/recursion.py#L404) `_roll_many` | 2k 条轨迹 |
| Compose | k 个独立组合会话，各自读取全部候选（pool） | [`recursion.py:415`](../harness2/core/recursion.py#L415)–[`438`](../harness2/core/recursion.py#L438) | `agg1..aggk` |
| 执行最终结果 | 每个组合结果跑 1 次 | [`recursion.py:447`](../harness2/core/recursion.py#L447) | k 个最终候选 |
| 预算校验 | R = 4k，P = 3k | [`recursion.py:459`](../harness2/core/recursion.py#L459)，[`ledger.py:26`](../harness2/core/ledger.py#L26)、[`:31`](../harness2/core/ledger.py#L31)、[`:89`](../harness2/core/ledger.py#L89) | |

### 3.2 顺序模式（论文 §2.2.2 Sequential Recursion）

[`recursion.py:463`](../harness2/core/recursion.py#L463) `run_sequential`，主循环在 [`recursion.py:489`](../harness2/core/recursion.py#L489)：

1. 第 t 轮的起点是 `c{t-1}`，第一轮是 `base`（[`:490`](../harness2/core/recursion.py#L490)）；
2. 基于当前检查点提出 `inv{t}` / `dom{t}`（[`:494`](../harness2/core/recursion.py#L494)），并把之前所有轮次的历史作为 pool 一起提供；
3. 每个候选跑 1 次，然后组合出检查点 `c{t}`（[`:545`](../harness2/core/recursion.py#L545)–[`568`](../harness2/core/recursion.py#L568)）并跑 1 次；
4. `c{t}` 成为下一轮的起点（[`:572`](../harness2/core/recursion.py#L572)–[`573`](../harness2/core/recursion.py#L573)）。

最终候选是 `c1..ck`（[`:575`](../harness2/core/recursion.py#L575)）。这里的检查点编号 `c1..ck` 和组件 c1..c8 无关。

### 3.3 一个阶段内部：`_run_stage`

提案、组合都走 [`recursion.py:141`](../harness2/core/recursion.py#L141) `_run_stage`：

1. **构建证据目录**：[`context.py:105`](../harness2/core/context.py#L105) `build`。证据都以文件形式提供，不会为了塞进 prompt 而截断：

   ```
   context/task.md                  任务原文
   context/rollouts/<label>.md      完整轨迹
   context/deliverables/<label>.md  交付物
   context/harness/                 待编辑的 c1..c8 树
   context/library/INDEX.md         同领域之前任务的条目
   context/pool/<label>/            候选 harness 及其 rollout（组合、选择时）
   MISSION.md                       任务说明
   ```

   `MISSION.md` 由 [`context.py:521`](../harness2/core/context.py#L521) `mission` 生成。
2. **调用改进器会话**：[`recursion.py:189`](../harness2/core/recursion.py#L189)，即 [`proposer.py:117`](../harness2/core/proposer.py#L117) `Proposer.call`。通道有两种：OpenCode（[`proposer.py:244`](../harness2/core/proposer.py#L244)）和 Claude CLI（[`proposer.py:201`](../harness2/core/proposer.py#L201)）。会话直接修改 `context/harness/` 里的文件，改完的磁盘内容就是提案，没改动的文件自动继承。
3. **校验**：[`recursion.py:114`](../harness2/core/recursion.py#L114) `_accept_tree`。依次执行：
   - 通用校验 [`tree.py:336`](../harness2/core/tree.py#L336) `validate`，包括 skill 触发句（[`tree.py:267`](../harness2/core/tree.py#L267)）、脚本引用（[`tree.py:317`](../harness2/core/tree.py#L317)）、插件 hook（[`tree.py:216`](../harness2/core/tree.py#L216)）；
   - 基准自己的 `adapter.validate_tree`（[`spec.py:242`](../harness2/core/spec.py#L242)）；
   - 检查树中没有评分痕迹（[`context.py:493`](../harness2/core/context.py#L493)）。
4. **重试与回退**：总共尝试 `STAGE_ATTEMPTS = 2` 次（[`recursion.py:36`](../harness2/core/recursion.py#L36)）。校验报错会原样附在下一次的 mission 后面；如果仍然失败，就沿用 `fallback`（并行模式是 base，顺序模式是当前检查点），并记录这次回退。

所有 prompt 都在 [`core/prompts.py`](../harness2/core/prompts.py)：

| 角色 | 论文 | 函数 |
|---|---|---|
| 提案（INV / DOM） | Prompt 1 / 2 | [`prompts.py:824`](../harness2/core/prompts.py#L824) `propose`，模板 [`:347`](../harness2/core/prompts.py#L347) `_INV_TEMPLATE`、[`:372`](../harness2/core/prompts.py#L372) `_DOM_TEMPLATE` |
| 并行组合 | Prompt 3 | [`prompts.py:893`](../harness2/core/prompts.py#L893) `aggregate` |
| 顺序组合 | Prompt 4 | [`prompts.py:964`](../harness2/core/prompts.py#L964) `compose_round` |
| 最终选择 | Prompt 5 | [`prompts.py:1040`](../harness2/core/prompts.py#L1040) `select` |
| 经验反思 | Prompt 6 | [`prompts.py:1105`](../harness2/core/prompts.py#L1105) `experience` |

## 4. 选择与反思

都在 [`schedule.py:523`](../harness2/core/schedule.py#L523) `_run_one_mode` 中依次调用。

**选择**（论文 §2.2.2 Final Selection）

- 候选池只包含 k 个最终候选（`agg1..k` 或 `c1..k`），不包含 base：[`selection.py:93`](../harness2/core/selection.py#L93) `selection_pool`。
- k=1 时不调用选择器，直接交付：[`schedule.py:562`](../harness2/core/schedule.py#L562)，[`selection.py:360`](../harness2/core/selection.py#L360) `trivial_selection`。
- k>1 时进行匿名盲选：[`selection.py:268`](../harness2/core/selection.py#L268) `run_selection`。候选被重命名为 A/B/…（[`:294`](../harness2/core/selection.py#L294)），只提供渲染后的交付物（[`:305`](../harness2/core/selection.py#L305)），从回复的 ```` ```choice ```` 代码块中解析结果（[`:33`](../harness2/core/selection.py#L33)）。

**反思**（论文 §2.3）

- [`selection.py:402`](../harness2/core/selection.py#L402) `reflect_adoption`：把所有候选、base harness、组合决策和 `adoption.json` 放进 `reflection/` 目录，再做一次泄漏检查（[`:444`](../harness2/core/selection.py#L444)–[`445`](../harness2/core/selection.py#L445)）。
- [`selection.py:454`](../harness2/core/selection.py#L454) `_distil` 让改进器对每个修改过的组件输出 `<edits>` 判定，并输出最多一条 `<experience>`（cue / lesson / evidence / confidence）。

**入库**

- [`schedule.py:608`](../harness2/core/schedule.py#L608)：只有当反思给出了完整的 cue、lesson、evidence 时（[`library.py:43`](../harness2/core/library.py#L43) `has_experience`）才写入经验库。反思器回复 `NO_ENTRY` 时，这个任务不留条目。
- [`library.py:106`](../harness2/core/library.py#L106) `add` 保存被采纳的完整 harness 树和 `EXPERIENCE.md`，然后调用 [`library.py:154`](../harness2/core/library.py#L154) `rebuild_index` 重建 `INDEX.md`。

## 5. 评分（独立于方法）

`harness2-judge`（[`cli/judge.py:158`](../harness2/cli/judge.py#L158)）在运行结束后读取每个任务的 selection 记录，**只给被选中的那份交付物打分**。方法代码从不导入 [`core/judge.py`](../harness2/core/judge.py)，`RunView`（[`spec.py:177`](../harness2/core/spec.py#L177)）不带分数；面向改进器的文本中禁止出现评分相关词汇（[`spec.py:121`](../harness2/core/spec.py#L121)），答案文件由各基准的 `leak_globs` 隐藏（如 [`jobbench.py:518`](../harness2/benchmarks/jobbench.py#L518)），构建证据目录时也会检查（[`context.py:399`](../harness2/core/context.py#L399)）。评分失败记为 `None`，不计入分母。

## 6. 例子：JobBench 一个领域、两个任务、k=2 并行

命令：

```bash
harness2 --bench jb --k 2 --mode parallel --only-domains producers --max-tasks 2
```

命名空间为 `jb-oc-agg2`。假设任务顺序是 `t1` → `t2`。

### 任务 t1（经验库为空）

**① 参考执行**（`schedule.py:673`）：用 H0 跑 `base1`、`base2`。

- `base1`：写出了预算备忘录，但没把排期表和预算表对账，有两个数字对不上。
- `base2`：同样没对账，而且写完 xlsx 后没有重新打开，有个公式单元格显示为空。

**② Propose**（`recursion.py:379`）：4 个会话并行，读同一份 `context/`。

- `inv1`（管怎么干活）：新增 `scripts/verify_outputs.py` 重新打开输出文件、检查公式值，并在 `guardrails.md` 加一句"交付前必须运行它"。
- `dom1`（管领域知识）：新增 `skills/budget_reconcile/SKILL.md`，说明排期、场地、人工、预算几张表怎么对账。但它忘了写触发句，`tree.validate` 报错说 skill 没有被 always-on 文本引用。第二次尝试补上
  ``When reconciling budget files, load the `budget_reconcile` skill.`` 后通过。
- `inv2`：只改了 `tool_descriptions/tool_guidance.md`，说明怎么读带千分位的数字。
- `dom2`：认为证据不足，回复 `KEEP_BASE`。

**③ Probe**（`recursion.py:404`）：4 个候选各跑一次。`inv1` 的 rollout 确实重新打开了文件，发现了空单元格；`dom1` 的数字对上了，但漏了一节。

**④ Compose**（`recursion.py:419`）：`agg1`、`agg2` 互相看不到对方，各自读 `context/pool/` 里的 4 个候选。

- `agg1` 合并了 `inv1` 和 `dom1`，notes 中写道：
  `kept -> verify_outputs.py -> base1/base2 都没有重新打开输出（2/2）`
- `agg2` 只采用了 `dom1`。
- 两个组合结果各跑一次（`recursion.py:447`）。

到这里 rollout 共 2 + 4 + 2 = **8 = 4k**，改进会话共 4 + 2 = **6 = 3k**。

**⑤ 选择**（`selection.py:268`）：`agg1`、`agg2` 的交付物被匿名成 A/B 并打乱顺序。选择器依次比较交付完整性、形状是否符合要求、能否对照源材料核实、内部一致性等，最终选中 `agg1` 的输出。

**⑥ 反思与入库**（`selection.py:402`，`schedule.py:608`）：

```
<edits>
component: scripts/verify_outputs.py
candidates: inv1, agg1
change: 新增脚本，重新打开 xlsx 并检查公式值
observed: inv1 的 rollout 发现了 base1/base2 都漏掉的空公式单元格
verdict: helped
...
</edits>
<experience>
cue: 交付物是由多个输入文件汇总出的数字表格
lesson: 在 scripts/ 中提供一个重新打开输出、检查公式值的脚本，并在 guardrails 中要求交付前运行
evidence: verify_outputs.py 一行；inv1 与 base1/base2 的对比
confidence: medium，只有一次 rollout
</experience>
```

`Library.add` 写入 `<library>/agg/producers/harnesses/t1/`（harness 树和 `EXPERIENCE.md`），并重建 `INDEX.md`。

### 任务 t2

- `run_domain` 先调用 `retain([t1])`（`schedule.py:769`），经验库里只有 t1 的条目。
- t2 **仍从 H0 开始**，但 `context/library/INDEX.md` 列出了 t1。`inv1` 读到这条经验后，可以把 `verify_outputs.py` 复制进 `context/harness/`。t1 中的具体工作区事实（列映射、阈值等）在 t2 里只能当作假设，需要用 t2 的轨迹重新核实。
- 后续流程与 t1 相同。

### 运行结束后

```bash
harness2-judge  --bench jb --k 2 --mode parallel   # 只给被选中的交付物打分
harness2-report --bench jb --k 2 --mode parallel
```

## 7. 其他配置下的差异

| 配置 | 区别 |
|---|---|
| `--k 1` | 只有 `base1`、`inv1`、`dom1`、`agg1`：4 次 rollout、3 个会话；不调用选择器（`trivial_selection`）。论文主表的结果就是这个配置 |
| `--mode sequential` | 每轮在上一检查点上改，上一检查点自己的 rollout 是本轮的 on-policy 证据；组合时可以恢复以前被否掉的改动，也可以原样回到更早的检查点；最后从 `c1..ck` 中选择 |
| `--mode parallel,sequential` | 两种模式共用同一组 `base1..k`；经验库按模式分开（`run_domain` 为每个模式建一个 `Library`） |
