# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Parallel and sequential task-level recursion.

Each mode schedules 4k rollouts and 3k improvement stages, including shared base
executions. Invalid proposals receive one retry before inheriting the current harness.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from .. import config
from . import context, prompts
from . import tree as harness_tree
from .ledger import Ledger
from .proposer import Proposer, ProposerError
from .spec import BenchmarkAdapter, RunView, resolve_prompts

STAGE_ATTEMPTS = 2
TRANSPORT_ATTEMPTS = config.TRANSPORT_ATTEMPTS
PHASE_WIDTH = config.PHASE_WIDTH


@dataclass
class Stage:
    """
    An improvement stage, including retries, its harness, and decision notes.
    字段	含义
    label	阶段名称，例如 inv1、dom1、agg1、c1
    dim	改进维度，例如 INV、DOM、AGG
    tree	改进后的 Harness 文件树
    kept_base	是否没有改变原始 Harness
    fell_back	是否因为失败而回退到原 Harness
    error	错误信息
    usd	该阶段消耗的费用
    attempts	实际 Proposer 调用次数或尝试次数
    cached	是否所有调用都命中缓存
    notes	Proposer 给出的改进说明
    execution_failed	Proposer 调用是否发生执行级失败

    这里要区分：
    - kept_base=True：Proposer 正常返回，但没有实际修改 Harness。
    - fell_back=True：Proposer 修改失败或产物无效，程序使用 fallback Harness。
    """

    label: str
    dim: str
    tree: harness_tree.Tree
    kept_base: bool = False
    fell_back: bool = False

    error: str = ""
    usd: float = 0.0
    attempts: int = 0
    cached: bool = False
    notes: str = ""
    execution_failed: bool = False


@dataclass
class ModeResult:
    """
    字段	含义
    mode	agg 或 seq
    task_id	当前任务 ID
    k	改进轮数/聚合数量
    stages	所有改进阶段
    trees	每个 Stage 对应的 Harness
    rollouts	每个 Harness 的执行结果
    finals	最终 Harness 的标签
    ledger	实验记录
    similarity	最终 Harness 之间的多样性
    errors	整体错误
    """
    mode: str
    task_id: str
    k: int
    stages: list[Stage] = field(default_factory=list)
    trees: dict[str, harness_tree.Tree] = field(default_factory=dict)
    rollouts: dict[str, RunView] = field(default_factory=dict)
    finals: list[str] = field(default_factory=list)
    ledger: Ledger | None = None
    similarity: dict | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (
            bool(self.finals)
            and not self.errors
            and not any(stage.execution_failed for stage in self.stages)
        )

    @property
    def fell_back(self) -> list[str]:
        return [s.label for s in self.stages if s.fell_back]

    def to_dict(self) -> dict:
        """
        将整个实验结果转成 Python 字典，方便后续写入 JSON/JSONL。
        其中会记录每个 Stage 的成本、调用次数、错误、改进说明，以及最终多样性和 Ledger 信息。
        """
        return {
            "mode": self.mode,
            "task_id": self.task_id,
            "k": self.k,
            "finals": self.finals,
            "ok": self.ok,
            "fell_back": self.fell_back,
            "kept_base": [s.label for s in self.stages if s.kept_base],
            "stages": [
                {
                    "label": s.label,
                    "dim": s.dim,
                    "fell_back": s.fell_back,
                    "kept_base": s.kept_base,
                    "execution_failed": s.execution_failed,
                    "attempts": s.attempts,
                    "usd": s.usd,
                    "cached": s.cached,
                    "notes": s.notes,
                    "error": (s.error or "")[:400],
                }
                for s in self.stages
            ],
            "similarity": self.similarity,
            "ledger": self.ledger.to_dict() if self.ledger else None,
            "errors": self.errors,
        }


def _accept_tree(
    surface,
    adapter: BenchmarkAdapter,
    new: harness_tree.Tree,
    fallback: harness_tree.Tree,
    label: str,
) -> tuple[bool, str]:
    """
    Repair then validate a proposed tree: (kept_base, "") if accepted, else the error.
    检查 Proposer 提交的新 Harness 是否可以接受。决定 Proposer 提出的 Harness 修改是否真正进入后续实验。
    """
    triggered = harness_tree.autotrigger(surface, new)
    if triggered:
        print(f"  [{label}] auto-triggered skill(s): {', '.join(triggered)}", flush=True)
    changed = harness_tree.diff_summary(surface, fallback, new)
    kept = not (changed["added"] or changed["removed"] or changed["modified"])
    try:
        harness_tree.validate(
            surface,
            new,
            allow_subagents=adapter.spec.allow_subagents,
            reserved_scripts=harness_tree.RESERVED_SCRIPTS | adapter.spec.reserved_scripts,
        )
        adapter.validate_tree(new)
        context.assert_tree_has_no_grader_verdicts(new)
    except ValueError as exc:
        return kept, str(exc)
    return kept, ""


def _run_stage(
    *,
    label: str,
    dim: str,
    job: str,
    fallback: harness_tree.Tree,
    adapter: BenchmarkAdapter,
    prop: Proposer,
    ctx_dir: Path,
    task_id: str,
    rollouts: Sequence[RunView],
    harness_dir: Path | None,
    library_dir: Path | None,
    pool: Sequence[tuple[str, Path, RunView | None]] = (),
    decisions: dict[str, str] | None = None,
) -> Stage:
    """
    Build evidence, propose an edit, and retry an invalid proposal once.
    执行一次完整的 Harness 改进任务。
    收集证据 → 构建上下文 → 让 LLM 修改 Harness → 检查结果 → 失败重试 → 返回 Stage。
    """
    surface = adapter.substrate.surface()

    try:
        # 把已有信息组织成 Proposer 可以理解的上下文。
        # 包括：
        # - 当前任务信息。
        # - 历史 Rollout。
        # - 当前 Harness。
        # - 其他候选 Harness。
        # - Skill Library。
        # - 历史改进决策。
        tree = context.build(
            ctx_dir / label,
            adapter,
            task_id,
            rollouts,
            harness_dir=harness_dir,
            library_dir=library_dir,
            pool=pool,
            decisions=decisions,
        )
        # 根据任务目标构建具体的 Prompt
        mission = context.mission(tree, job=job)
    except Exception as exc:
        return Stage(
            label=label,
            dim=dim,
            tree=dict(fallback),
            fell_back=True,
            error=f"could not build evidence: {type(exc).__name__}: {exc}"[:400],
            attempts=0,
        )

    err = ""
    spent_usd = 0.0
    spent_calls = 0
    all_cached = True
    execution_failed = False
    for attempt in range(1, STAGE_ATTEMPTS + 1):
        # 允许 STAGE_ATTEMPTS 次 Stage 级尝试。
        try:
            reply = prop.call(
                mission
                + (
                    f"\n\n# YOUR PREVIOUS ATTEMPT WAS REJECTED\n\n{err}\n\n"
                    f"Fix it in `context/harness/` and reply again."
                    if err
                    else ""
                ),
                tree.root,
                f"{label}.a{attempt}",
                harvest="context/harness",
                max_attempts=TRANSPORT_ATTEMPTS,
            )
        except ProposerError as exc:
            err = str(exc)
            execution_failed = True
            spent_calls += exc.attempts or TRANSPORT_ATTEMPTS
            spent_usd += exc.cost_usd
            all_cached = False
            break
        spent_usd += reply.cost_usd
        spent_calls += 0 if reply.cached else max(1, reply.attempts)
        all_cached = all_cached and reply.cached

        # 检查返回内容
        if reply.workspace is None:
            err = (
                "the harness directory did not come back from the session; edit the files "
                "in `context/harness/` in place"
            )
            continue
        rejected: list[str] = []
        new = harness_tree.read_tree(surface, reply.workspace, rejected=rejected)
        if not new:
            err = "`context/harness/` came back empty -- edit the files, do not delete them all"
            continue
        if rejected:
            err = (
                "these files are off the editable surface and were not applied: "
                + ", ".join(sorted(rejected)[:6])
                + ". Component names must be lowercase letters, digits, `_` or `-` "
                f"(e.g. `{surface.skill_dir}/doc_review/SKILL.md`, "
                f"`scripts/check_totals.py`)."
            )
            # The retry reads a fresh copy of `context/`, so it must hold this attempt's edits.
            harness_tree.write_tree(surface, new, tree.root / "harness")
            continue

        # 验证 Harness
        kept, err = _accept_tree(surface, adapter, new, fallback, label)
        if err:
            harness_tree.write_tree(surface, new, tree.root / "harness")
            continue
        notes = re.search(r"<notes>(.*?)</notes>", reply.text, re.S)
        return Stage(
            label=label,
            dim=dim,
            tree=new,
            kept_base=kept,
            usd=spent_usd,
            attempts=spent_calls,
            cached=all_cached,
            notes=notes.group(1).strip() if notes else reply.text.strip(),
        )

    # 返回 Stage
    return Stage(
        label=label,
        dim=dim,
        tree=dict(fallback),
        fell_back=True,
        error=err[:400],
        usd=spent_usd,
        attempts=spent_calls,
        cached=all_cached,
        execution_failed=execution_failed,
    )


def _record_sessions(ledger: Ledger, stages: Sequence[Stage]) -> None:
    """
    Record stages in stable order after their concurrent phase finishes.
    把一批 Stage 的 Proposer 调用信息记录到 Ledger。
    """
    for stage in stages:
        ledger.session(stage.label, stage.usd, cached=stage.cached, attempts=stage.attempts)


def _roll(
    adapter: BenchmarkAdapter,
    ledger: Ledger,
    task_id: str,
    label: str,
    tree: harness_tree.Tree | None,
    run_id_of: Callable[[str], str],
    work_dir: Path,
    *,
    record: bool = True,
) -> RunView:
    """
    Materialise a harness and roll it once. A dead rollout is recorded, never raised.
    使用指定 Harness 执行一次 Benchmark 任务。Rollout 失败也会被记录，而不会直接终止整个 AGG / SEQ 实验。
    """
    hdir = None
    if tree is not None:
        hdir = harness_tree.write_tree(
            adapter.substrate.surface(), tree, work_dir / "harnesses" / label
        )
    run_id = run_id_of(label)
    try:
        rd = adapter.execute(task_id, hdir, run_id)
        exists = Path(rd).exists()
        rv = RunView(
            label=label,
            run_id=run_id,
            run_dir=rd,
            ok=exists,
            delivered=exists and adapter.delivered(rd),
            error="" if exists else "adapter returned a missing run directory",
        )
    except Exception as exc:
        rv = RunView(
            label=label,
            run_id=run_id,
            run_dir=work_dir / "missing",
            ok=False,
            delivered=False,
            error=f"{type(exc).__name__}: {exc}",
        )
    if record:
        ledger.rollout(label)
    return rv


def _roll_many(
    adapter: BenchmarkAdapter,
    ledger: Ledger,
    task_id: str,
    items: Sequence[tuple[str, harness_tree.Tree]],
    run_id_of,
    work_dir: Path,
    *,
    width: int,
) -> dict[str, RunView]:
    """
    Roll independent harnesses concurrently, then record them in the caller's order.

    The ledger is written after the pool drains, so a concurrent run records the same sequence
    of labels as a serial one.
    并行执行 items 重多个 Harness 的 Rollout。
    items = [
    ("inv1", tree1),
    ("dom1", tree2),
    ("inv2", tree3),
    ("dom2", tree4),
    ]
    """
    out: dict[str, RunView] = {}
    if not items:
        return out
    n = max(1, min(len(items), width))
    if n == 1:
        for label, tree in items:
            out[label] = _roll(
                adapter, ledger, task_id, label, tree, run_id_of, work_dir, record=True
            )
        return out
    with ThreadPoolExecutor(max_workers=n) as pool:
        got = list(
            pool.map(
                lambda it: _roll(
                    adapter, ledger, task_id, it[0], it[1], run_id_of, work_dir, record=False
                ),
                items,
            )
        )
    for (label, _tree), rv in zip(items, got):
        ledger.rollout(label)
        out[label] = rv
    return out


def run_parallel(
    task_id: str,
    k: int,
    base: Sequence[RunView],
    *,
    adapter: BenchmarkAdapter,
    prop: Proposer,
    work_dir: Path,
    run_id_of: Callable[[str], str],
    base_tree: harness_tree.Tree,
    library_dir: Path | None = None,
    propose_workers: int = PHASE_WIDTH,
    rollout_workers: int = PHASE_WIDTH,
) -> ModeResult:
    """
    WIDTH: 2k iid candidates from shared evidence, then k INDEPENDENT compositions.
    从同一份初始证据中，独立生成 2k 个候选 Harness，再分别组合，生成 k 个最终 Harness。
    """
    # 初始化
    surface = adapter.substrate.surface()
    ledger = Ledger(mode="agg", task_id=task_id, k=k)
    # 创建 Ledger
    for r in base:
        ledger.rollout(r.label)
    # 把初始 Rollout 记录进去
    result = ModeResult(mode="agg", task_id=task_id, k=k, ledger=ledger)
    result.rollouts.update({r.label: r for r in base})
    ctx_dir = work_dir / "context"
    benchmark_prompts = resolve_prompts(adapter, task_id)
    # 创建结果对象 把初始 Harness 写入工作目录。
    base_dir = harness_tree.write_tree(surface, base_tree, work_dir / "harnesses" / "base")

    # 生成 2k 个独立改进方案
    # 如果 k=2：
    # specs = [
    #     ("inv1", "INV", 1),
    #     ("dom1", "DOM", 1),
    #     ("inv2", "INV", 2),
    #     ("dom2", "DOM", 2),
    # ]
    specs = [(f"{d.lower()}{i}", d, i) for i in range(1, k + 1) for d in ("INV", "DOM")]

    # fallback=base_tree
    # rollouts=base
    # harness_dir=base_dir
    # 所有初始候选都是基于相同的 Base Harness 和 Base Rollouts 独立提出的。
    with ThreadPoolExecutor(max_workers=min(len(specs), propose_workers)) as pool_x:
        stages = list(
            pool_x.map(
                lambda s: _run_stage(
                    label=s[0],
                    dim=s[1],
                    job=prompts.propose(benchmark_prompts, s[1], surface, k=k, index=s[2]),
                    fallback=base_tree,
                    adapter=adapter,
                    prop=prop,
                    ctx_dir=ctx_dir,
                    task_id=task_id,
                    rollouts=base,
                    harness_dir=base_dir,
                    library_dir=library_dir,
                ),
                specs,
            )
        )
    _record_sessions(ledger, stages)
    for stage in stages:
        result.stages.append(stage)
        result.trees[stage.label] = stage.tree

    # 把刚才生成的 2k 个 Harness 全部执行一次。
    result.rollouts.update(
        _roll_many(
            adapter,
            ledger,
            task_id,
            [(stage.label, stage.tree) for stage in stages],
            run_id_of,
            work_dir,
            width=rollout_workers,
        )
    )

    # 收集候选证据
    # 将每个候选 Harness 的：
    # - 名称。
    # - Harness 路径。
    # - Rollout 结果。
    # 组合成一个候选池。
    pool_ev = [
        (stage.label, work_dir / "harnesses" / stage.label, result.rollouts.get(stage.label))
        for stage in stages
    ]

    # 生成 k 个聚合 Harness
    # agg1 和 agg2 都可以看到相同的候选池，但它们分别调用 Proposer 独立生成，不是 agg2 基于 agg1 继续修改。
    agg_specs = [f"agg{i}" for i in range(1, k + 1)]
    with ThreadPoolExecutor(max_workers=min(len(agg_specs), propose_workers)) as pool_x:
        aggs = list(
            pool_x.map(
                lambda lbl: _run_stage(
                    label=lbl,
                    dim="AGG",
                    job=prompts.aggregate(benchmark_prompts, surface, k=k, index=int(lbl[3:])),
                    fallback=base_tree,
                    adapter=adapter,
                    prop=prop,
                    ctx_dir=ctx_dir,
                    task_id=task_id,
                    rollouts=base,
                    harness_dir=base_dir,
                    library_dir=library_dir,
                    pool=pool_ev,
                    decisions={stage.label: stage.notes or stage.error for stage in stages},
                ),
                agg_specs,
            )
        )
    _record_sessions(ledger, aggs)
    for stage in aggs:
        result.stages.append(stage)
        result.trees[stage.label] = stage.tree
        result.finals.append(stage.label)

    # 最终的 agg1、agg2 会再分别执行一次 Rollout。
    result.rollouts.update(
        _roll_many(
            adapter,
            ledger,
            task_id,
            [(stage.label, stage.tree) for stage in aggs],
            run_id_of,
            work_dir,
            width=rollout_workers,
        )
    )

    result.similarity = harness_tree.diversity({s.label: s.tree for s in aggs})
    ledger.assert_identity()
    return result


def run_sequential(
    task_id: str,
    k: int,
    base: Sequence[RunView],
    *,
    adapter: BenchmarkAdapter,
    prop: Proposer,
    work_dir: Path,
    run_id_of: Callable[[str], str],
    base_tree: harness_tree.Tree,
    library_dir: Path | None = None,
    propose_workers: int = 2,
    rollout_workers: int = PHASE_WIDTH,
) -> ModeResult:
    """
    DEPTH: k nested passes over the same shared base evidence.
    顺序递归。
    SEQ 的 Harness 会不断继承上一轮的改进，而不是每轮都从 Base Harness 重新开始。
    """
    surface = adapter.substrate.surface()
    ledger = Ledger(mode="seq", task_id=task_id, k=k)
    for r in base:
        ledger.rollout(r.label)
    result = ModeResult(mode="seq", task_id=task_id, k=k, ledger=ledger)
    result.rollouts.update({r.label: r for r in base})
    ctx_dir = work_dir / "context"
    benchmark_prompts = resolve_prompts(adapter, task_id)

    # 初始化当前 Harness
    # current_harness：当前正在使用的 Harness。
    # history：之前所有候选 Harness 和 Rollout 的记录。
    current_harness = dict(base_tree)
    history: list[tuple[str, Path, RunView | None]] = []

    # 递归循环
    for t in range(1, k + 1):
        # 首先确定当前 Harness 的名称：
        # 轮次	当前输入 Harness
        # 第 1 轮	base
        # 第 2 轮	c1
        # 第 3 轮	c2
        current_label = f"c{t - 1}" if t > 1 else "base"
        current_dir = harness_tree.write_tree(
            surface, current_harness, work_dir / "harnesses" / current_label
        )

        # 提出 INV 和 DOM 两个改进方案
        # specs = [
        #     (f"inv{t}", "INV"),
        #     (f"dom{t}", "DOM")
        # ]
        specs = [(f"inv{t}", "INV"), (f"dom{t}", "DOM")]

        # fallback=current_harness
        # harness_dir=current_dir
        # pool=list(history)
        # 与 AGG 不同：
        # - fallback 是当前轮的 Harness。
        # - Proposer 看到的是当前轮 Harness。
        # - Proposer 还可以看到历史候选池。
        with ThreadPoolExecutor(max_workers=min(2, propose_workers)) as pool_x:
            stages = list(
                pool_x.map(
                    lambda s: _run_stage(
                        label=s[0],
                        dim=s[1],
                        job=prompts.propose(
                            benchmark_prompts,
                            s[1],
                            surface,
                            k=k,
                            index=t,
                            round_t=(t if k > 1 else None),
                        ),
                        fallback=current_harness,
                        adapter=adapter,
                        prop=prop,
                        ctx_dir=ctx_dir,
                        task_id=task_id,
                        rollouts=base,
                        harness_dir=current_dir,
                        library_dir=library_dir,
                        pool=list(history),
                        decisions={
                            stage.label: stage.notes or stage.error for stage in result.stages
                        },
                    ),
                    specs,
                )
            )
        _record_sessions(ledger, stages)
        for stage in stages:
            result.stages.append(stage)
            result.trees[stage.label] = stage.tree

        # 分别执行 INV 和 DOM 修改后的 Harness。
        result.rollouts.update(
            _roll_many(
                adapter,
                ledger,
                task_id,
                [(stage.label, stage.tree) for stage in stages],
                run_id_of,
                work_dir,
                width=rollout_workers,
            )
        )

        # 将历史候选和本轮候选合并。
        round_pool = list(history) + [
            (stage.label, work_dir / "harnesses" / stage.label, result.rollouts.get(stage.label))
            for stage in stages
        ]
        ck = f"c{t}"

        comp_job = (
            prompts.aggregate(benchmark_prompts, surface, k=1, index=1)
            if k == 1
            else prompts.compose_round(benchmark_prompts, surface, t=t, k=k)
        )

        # 它会让 Proposer 根据：
        # 1. 当前 Harness。
        # 2. 本轮 INV 改进方案。
        # 3. 本轮 DOM 改进方案。
        # 4. 历史所有候选 Harness。
        # 5. 历史 Rollout 结果。
        # 6. 历史改进决策。
        # 生成一个新的组合 Harness。
        comp = _run_stage(
            label=ck,
            dim="COMPOSE",
            job=comp_job,
            fallback=current_harness,
            adapter=adapter,
            prop=prop,
            ctx_dir=ctx_dir,
            task_id=task_id,
            rollouts=base,
            harness_dir=current_dir,
            library_dir=library_dir,
            pool=round_pool,
            decisions={stage.label: stage.notes or stage.error for stage in result.stages},
        )
        _record_sessions(ledger, [comp])
        result.stages.append(comp)
        result.trees[ck] = comp.tree
        # 执行新的组合 Harness Rollout
        result.rollouts[ck] = _roll(adapter, ledger, task_id, ck, comp.tree, run_id_of, work_dir)

        history = round_pool + [(ck, work_dir / "harnesses" / ck, result.rollouts[ck])]
        current_harness = comp.tree

    result.finals = [f"c{index}" for index in range(1, k + 1)]
    ledger.assert_identity()
    return result


def run_mode(mode: str, *a, **kw) -> ModeResult:
    """Dispatch on the on-disk mode token: "agg" (parallel) or "seq" (sequential)."""
    if mode == "agg":
        return run_parallel(*a, **kw)
    if mode == "seq":
        return run_sequential(*a, **kw)
    raise ValueError(
        f"unknown mode {mode!r}; the method has exactly two: "
        f"'agg' (parallel) and 'seq' (sequential)"
    )
