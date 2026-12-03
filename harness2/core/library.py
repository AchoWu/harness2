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

"""The per-domain experience library R: what earlier tasks in this domain produced.

    <root>/<run-tag>/<mode>/<domain>/INDEX.md
    <root>/<run-tag>/<mode>/<domain>/harnesses/<task>/harness/<rel>   the full adopted tree
    <root>/<run-tag>/<mode>/<domain>/harnesses/<task>/EXPERIENCE.md   why picked + lesson

`<mode>` is the on-disk recursion token, `agg` or `seq`. Retrieval is by construction: a
domain's directory only ever holds same-domain entries. The whole tree is carried, never a
summary. Roots are scoped per run and mode, so each sweep starts every domain empty.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import context
from . import tree as harness_tree
from .tree import SurfaceSpec

"""
将 Task A 最终采用的 Harness 保存下来。
保存为什么选择这个 Harness。
提取可以迁移到其他任务的经验。
Task B 开始时，将之前同领域的经验库提供给优化器。
优化器可以查看之前的完整 Harness，而不只是经验摘要。
Task B 完成后，将它的最优 Harness 继续加入经验库。

<root>/
    <run-tag>/
        <mode>/ (agg or seq 模式)
            <domain>/
                INDEX.md (当前领域的经验索引)
                harnesses/ (存放历史任务)
                    <task>/
                        harness/ (历史任务完整 Harness 文件树)
                            ...
                        EXPERIENCE.md (保存选择理由和经验教训)

例：
experience/
    benchmark_a/
        k5-agg/
            coding/
                INDEX.md
                harnesses/
                    task_001/
                        harness/
                            skills/
                            scripts/
                            hooks/
                        EXPERIENCE.md
                    task_002/
                        harness/
                            skills/
                            scripts/
                        EXPERIENCE.md

            math/
                INDEX.md
                harnesses/
                    task_003/
                        harness/
                        EXPERIENCE.md
coding 任务只会访问 coding 经验库，math 任务只会访问 math 经验库。
"""


def slug(task_id: str) -> str:
    return task_id.replace("/", "__")


def has_experience(experience: dict | None) -> bool:
    """
    检查经验数据是否完整、有效。
    experience = {
    "cue": "任务涉及复杂的文件操作",
    "lesson": "增加文件系统检查技能",
    "evidence": "测试结果显示成功率提升"
    }
    """
    return isinstance(experience, dict) and all(
        isinstance(experience.get(key), str) and experience[key].strip()
        for key in ("cue", "lesson", "evidence")
    )


def domain_dir(domain: str) -> str:
    """One directory name for a domain, never a path: only separators and the whitespace
    around them collapse, so a domain without one maps to itself.
    """
    return re.sub(r"\s*[/\\]\s*", "__", domain).strip() or "unknown"


@dataclass
class Library:
    """
    One (run, domain) library: read before each task, appended after.
    某个运行环境下、某个 domain 的经验库。
    root	当前经验库的根目录
    domain	当前任务所属领域
    surface	Harness 文件树的结构定义
    """

    root: Path
    domain: str
    surface: SurfaceSpec

    @property
    def dir(self) -> Path:
        """
        获取当前 domain 对应的经验库目录。
        root = Path("/data/experience/run1")
        domain = "coding/python"
        library.dir 返回 /data/experience/run1/coding__python
        """
        return Path(self.root) / domain_dir(self.domain)

    @property
    def index(self) -> Path:
        """
        获取当前经验库的索引文件路径。
        /data/experience/run1/coding__python/INDEX.md
        """
        return self.dir / "INDEX.md"

    def entry_dir(self, task_id: str) -> Path:
        """
        获取某个历史任务对应的经验目录。
        library.entry_dir("python/task_001") 返回 /data/experience/run1/coding__python/harnesses/python__task_001
        目录下存放
        python__task_001/
            harness/
            EXPERIENCE.md
        """
        return self.dir / "harnesses" / slug(task_id)

    def exists(self) -> bool:
        """
        检查当前领域的经验库 INDEX.md 是否存在。
        """
        return self.index.is_file()

    def context_dir(self) -> Path | None:
        """
        The directory handed to an improver session, or None when this domain is empty.
        判断当前 domain 是否已经有可供优化器使用的历史经验，并返回经验库目录。
        要求 INDEX.md 且至少存在一个 EXPERIENCE.md
        """
        return self.dir if self.exists() and any(self.dir.rglob("EXPERIENCE.md")) else None

    def entries(self) -> list[str]:
        """
        获取当前经验库中所有已经保存的历史任务 ID。
        执行逻辑：
        1. 找到 harnesses/ 目录。
        2. 遍历目录下的所有内容。
        3. 只保留目录。
        4. 获取目录名称。
        5. 排序后返回。
        例如
        harnesses/
            task_001/
            task_002/
            task_003/
        返回
        ["task_001", "task_002", "task_003"]
        """
        d = self.dir / "harnesses"
        return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []

    def tree_of(self, task_id: str) -> harness_tree.Tree:
        """
        读取某个历史任务保存的完整 Harness 文件树。
        """
        return harness_tree.read_tree(self.surface, self.entry_dir(task_id) / "harness")

    def forget(self, task_ids: Sequence[str]) -> None:
        """
        Drop the entries for these tasks and rebuild INDEX.md; unknown tasks are ignored.
        删除指定任务的历史经验，并重新生成索引。
        library.forget(["task_001", "task_002"])
        执行过程：
        1. 定位 task_001 对应的经验目录。
        2. 如果目录存在，则递归删除。
        3. 定位 task_002 对应的经验目录。
        4. 如果目录存在，则递归删除。
        5. 如果至少删除了一个任务，则重建 INDEX.md。
        """
        removed = False
        for tid in task_ids:
            d = self.entry_dir(tid)
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
                removed = True
        if removed:
            self.rebuild_index()

    def retain(self, task_ids: Sequence[str]) -> None:
        """
        Keep only the entries preceding the current task in this stream.
        只保留指定的历史任务，删除其他所有任务。
        """
        keep = {slug(task_id) for task_id in task_ids}
        self.forget([entry for entry in self.entries() if entry not in keep])

    def add(
        self,
        task_id: str,
        harness: harness_tree.Tree,
        *,
        why: str = "",
        label: str = "",
        run_id: str = "",
        experience: dict | None = None,
    ) -> Path | None:
        """Store one adopted harness plus why it was adopted, and rebuild INDEX.md from disk.

        The tree is checked for grader verdicts before anything is written.

        将一个最终采用的 Harness 保存到经验库，同时保存它的采用理由和可迁移经验。
        task_id	当前任务 ID
        harness	最终采用的 Harness 文件树
        why	为什么选择这个 Harness
        label	被采用的候选版本标签
        run_id	对应的运行 ID
        experience	结构化经验

        add() 一次完成三件事情：
        1. 保存完整 Harness。
        2. 保存为什么采用它，以及可以迁移的经验。
        3. 更新经验库索引。
        其中 experience 预期类似：
        experience = {
            "cue": "任务需要处理复杂的多文件依赖关系",
            "lesson": "增加文件依赖分析技能可以提高任务成功率",
            "evidence": "该版本在评估中取得了更高的成功率",
            "edits": "新增 dependency_analysis skill",
            "confidence": "high"
        }
        """

        # 检查经验是否完整
        # 如果 cue、lesson、evidence 不完整，直接放弃写入。
        # 这意味着：即使 Harness 本身有效，只要经验信息不完整，也不会进入经验库。
        if not has_experience(experience):
            return None

        # 检查 Harness 是否包含 Grader Verdict。它会检查 Harness 文件树中是否包含 grader 的判分结果或相关 verdict。
        context.assert_tree_has_no_grader_verdicts(harness)
        # 对经验内容和采用理由也做同样的检查。
        # 这样做的目的，是防止将评估器的判分信息泄漏到后续任务中。
        # 例如，历史任务中可能包含：
        # The grader says the correct answer is 42.
        # 如果把这种信息直接带到其他任务中，就可能产生数据泄漏。
        # 因此，作者在写入前增加了防泄漏检查。
        context.assert_tree_has_no_grader_verdicts({"EXPERIENCE.md": str(experience) + why})

        # 创建目标目录
        d = self.entry_dir(task_id)
        shutil.rmtree(d / "harness", ignore_errors=True)
        (d / "harness").mkdir(parents=True, exist_ok=True)
        # 写入完整 Harness。stubs=False 保存完整 Harness，而不是只保存 Harness 的结构摘要。
        harness_tree.write_tree(self.surface, harness, d / "harness", stubs=False)

        # 生成 EXPERIENCE.md
        # 例：
        # # task_001
        #
        # - adopted: `candidate_03` (run `run_001`)
        # - components: 2 skills, 1 scripts; 1200 always-on chars
        #
        # ## Why this was chosen
        #
        # 该版本在多轮评估中表现最好。
        #
        # ## What each edit did
        #
        # 新增 dependency_analysis skill。
        #
        # ## Transferable lesson
        # - **cue**: 任务涉及复杂文件依赖
        # - **lesson**: 增加依赖分析技能
        # - **evidence**: 评估成功率提高
        # - **confidence**: high
        exp = experience or {}
        lines = [
            f"# {task_id}",
            "",
            f"- adopted: `{label}`" + (f"  (run `{run_id}`)" if run_id else ""),
            f"- components: {_inventory(self.surface, harness)}",
            "",
        ]
        if why.strip():
            lines += ["## Why this was chosen", why.strip(), ""]
        if exp.get("edits"):
            lines += ["## What each edit did", str(exp["edits"]).strip(), ""]
        if exp.get("lesson"):
            lines += ["## Transferable lesson"]
            lines += [
                f"- **{f}**: {str(exp[f]).strip()}"
                for f in ("cue", "lesson", "evidence", "confidence")
                if exp.get(f)
            ]
            lines += [""]
        # 重建索引。最后写入 EXPERIENCE.md，并更新整个领域的 INDEX.md。
        (d / "EXPERIENCE.md").write_text("\n".join(lines), encoding="utf-8")
        self.rebuild_index()
        return d

    def rebuild_index(self) -> Path:
        """
        Regenerate INDEX.md from what is on disk.

        根据磁盘上实际存在的经验条目，重新生成 INDEX.md。
        INDEX.md 不存放完整的经验，而是充当导航目录。
        优化器可以先看 INDEX.md，再根据当前任务的需求选择相关历史任务，读取 EXPERIENCE.md 和完整 Harness

        INDEX.md
        # Library — coding
        Each entry is an earlier task in THIS domain ...

        ## harnesses/task_001/
        - harness: harnesses/task_001/harness/ — 2 skills, 1 scripts; 1200 always-on chars
        - why: harnesses/task_001/EXPERIENCE.md
        - cue: 任务涉及复杂文件依赖

        ## harnesses/task_002/
        - harness: harnesses/task_002/harness/ — 1 skills, 2 scripts; 800 always-on chars
        - why: harnesses/task_002/EXPERIENCE.md
        - cue: 任务涉及 API 调用
        """
        rows = [
            f"# Library — {self.domain}",
            "",
            "Each entry is an earlier task in THIS domain whose harness was chosen, stored "
            "with its FULL component tree and why it was picked. Browse this index, then "
            "open the entries that look relevant to the matter in front of you.",
            "",
        ]
        names = self.entries()
        if not names:
            rows.append("_(empty — this is the first task in this domain)_")
        for name in names:
            ed = self.dir / "harnesses" / name
            cue = _field(ed / "EXPERIENCE.md", "cue")
            tree = harness_tree.read_tree(self.surface, ed / "harness")
            rows += [
                f"## `harnesses/{name}/`",
                f"- harness: `harnesses/{name}/harness/` — {_inventory(self.surface, tree)}",
                f"- why:     `harnesses/{name}/EXPERIENCE.md`",
            ]
            if cue:
                rows.append(f"- cue:     {cue}")
            rows.append("")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index.write_text("\n".join(rows), encoding="utf-8")
        return self.index


def _inventory(surface: SurfaceSpec, tree: harness_tree.Tree) -> str:
    """
    A one-line census of the components actually in this harness.
    统计一个 Harness 中包含哪些类型的组件。
    {
    "skills": 2,
    "sub_agents": 1,
    "scripts": 2,
    "plugins": 1,
    "hooks": 1
    }
    然后统计 Always-on 内容的字符数量。Always-on 内容可以理解为每次 Agent 执行时都会被加载的 Harness 指令或配置文本。
    2 skills, 1 sub_agents, 2 scripts, 1 plugins, 1 hooks; 1,200 always-on chars
    """
    st: dict[str, int] = {"skills": 0, "sub_agents": 0, "scripts": 0}
    skill_prefix = surface.skill_dir + "/"
    plugin_prefix = None if surface.plugin_dir is None else surface.plugin_dir + "/"
    hooks_file = surface.hooks_file
    for rel in tree:
        if rel.startswith(skill_prefix) and rel.endswith("SKILL.md"):
            st["skills"] += 1
        elif rel.startswith("sub_agents/"):
            st["sub_agents"] += 1
        elif rel.startswith("scripts/"):
            st["scripts"] += 1
        elif plugin_prefix is not None and rel.startswith(plugin_prefix):
            st["plugins"] = st.get("plugins", 0) + 1
        elif rel == hooks_file:
            st["hooks"] = st.get("hooks", 0) + 1
    on = len(harness_tree.always_on_text(surface, tree))
    bits = [f"{v} {k}" for k, v in st.items() if v] or ["always-on edits only"]
    return f"{', '.join(bits)}; {on:,} always-on chars"


def _field(path: Path, name: str) -> str:
    """
    从 EXPERIENCE.md 中提取指定字段。
    """
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(f"- **{name}**:"):
            return line.split(":", 1)[1].strip()
    return ""


def root_for(base: Path | str, *, benchmark: str, k: int, variant: str = "", tag: str = "") -> Path:
    """Per-run library root `<base>/<benchmark>/k<k>-<variant>`; an explicit `tag` opts into
    sharing one library across runs.
    根据 benchmark、k、variant 和 tag 确定经验库的根目录。
    """
    if tag:
        return Path(base) / benchmark / tag
    parts = [f"k{int(k)}"] + ([variant] if variant else [])
    return Path(base) / benchmark / "-".join(parts)
