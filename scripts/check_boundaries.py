"""架构边界门禁（R1-3，R2.4 增第五项）。

四条规则失败即非零退出，第五条只报告（R2 起可 `--strict-size`）：

1. **SQL 调用点指纹白名单**：``application/`` 与 ``runtime/`` 里每一处直接 SQL 调用
   生成指纹 ``<相对路径>::<函数链>::<方法>::<语句类型>``，与
   ``docs/audit/gate-baseline.json`` 比对：**新增指纹即失败**，删除只提示。
   为什么不用行数：行数会因注释/换行漂移，也会掩盖"把 SQL 从 A 函数搬到 B 函数"。
2. **事件登记**：所有 ``emit("kind", ...)`` 字面量必须已在
   ``agent_workbench.events.catalog`` 登记；动态 emit 只允许显式白名单
   （当前仅 ``runtime/index_builder.py::IndexBuildCoordinator._emit``）。
3. **模块循环依赖 = 0**（SCC 大小 > 1 即失败）。
4. **状态单一写入者（R2.4）**：``runtime/execution_pipeline.py`` 出现
   ``repo.turns.*`` / ``repo.sessions.*`` 的 ``set_status/set_running/finish/update_status``
   即失败；状态写入必须回到 ``TurnLifecycle``。
5. **前后端能力对齐（R2-G）**：委托 ``scripts/check_feature_parity.py``——每条后端
   路由必须分类，面向用户的分类必须绑定真实 Flutter 入口，豁免必须写理由，已知缺口
   只减不增。
6. **文件规模报告**：``service.py`` / ``session_worker.py`` / ``manager.py`` 行数；
   R1 只打印，R2 退出标准才收紧。

用法::

    python scripts/check_boundaries.py                # 检查
    python scripts/check_boundaries.py --write-baseline   # 重建白名单（需评审）
    python scripts/check_boundaries.py --json         # 机器可读输出
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "agent_workbench"
BASELINE = REPO / "docs" / "audit" / "gate-baseline.json"

SQL_METHODS = {"execute", "executemany", "query", "scalar", "scalars", "scalar_one"}
ALLOWED_DYNAMIC_EMIT = {
    # ``IndexBuildCoordinator._emit(kind, ...)`` fans out the four harness_index_* kinds;
    # the caller label is the bare method name because the AST walker tracks functions only.
    ("runtime/index_builder.py", "_emit"),
    # ``OutboxMixin.drain_outbox`` republishes whatever kind was committed in the
    # event_outbox row; the kind is data, not a literal, so it cannot be registered
    # statically. Rows are only written by the same transaction as the business state.
    ("runtime/outbox.py", "drain_outbox"),
    # ``TaskPlanningService._emit(kind, payload, ...)`` fans out the registered
    # plan.* / stage.* / artifact.* / review.* / task.completed kinds; every kind
    # is validated against the planning/stage event sets at the call site.
    ("runtime/task_planning.py", "_emit"),
}
SIZE_TARGETS = {
    "application/service.py": 400,
    "runtime/session_worker.py": 500,
    "runtime/manager.py": 500,
}
SIZE_SOFT = {
    "application/service.py": 1837,
    "runtime/session_worker.py": 1183,
    "runtime/manager.py": 698,
}
# R2.4「单一写入者」：turn / session 状态只能由 TurnLifecycle 写，执行管线不得越权。
STATE_WRITER_FILES = ("runtime/execution_pipeline.py",)
STATE_OWNERS = {"turns", "sessions"}
STATE_METHODS = {"set_status", "set_running", "finish", "update_status"}

# A11「状态写入所有权」：群组 / 协作 / Task 的终态只能由各自的编排入口写
# （group_ops / collaboration_ops）。执行层（session_worker / execution_pipeline）
# 不得直接改这些表，否则又会出现"一处改了、别处不知道"的分裂事实。
GROUP_STATE_WRITERS = {
    "runtime/session_worker.py": (
        ("groups", ("update", "terminate", "delete")),
        ("collaborations", ("update_status",)),
        ("tasks", ("set_status", "update_progress")),
    ),
    "runtime/execution_pipeline.py": (
        ("groups", ("update", "terminate", "delete")),
        ("collaborations", ("update_status",)),
        ("tasks", ("set_status", "update_progress")),
    ),
}


@dataclass
class Report:
    sql_fingerprints: list[str] = field(default_factory=list)
    sql_sites: int = 0
    new_sql: list[str] = field(default_factory=list)
    removed_sql: list[str] = field(default_factory=list)
    event_kinds: set[str] = field(default_factory=set)
    unknown_events: list[str] = field(default_factory=list)
    dynamic_emits: list[str] = field(default_factory=list)
    cycles: list[list[str]] = field(default_factory=list)
    sizes: dict[str, int] = field(default_factory=dict)
    state_writes: list[str] = field(default_factory=list)
    parity: dict = field(default_factory=dict)
    parity_violations: list[str] = field(default_factory=list)


def scan_feature_parity() -> tuple[dict, list[str]]:
    """调用前后端能力对齐门禁（R2-G）。

    两个门禁共用一条命令：架构规则不该分成「记得跑」和「忘了跑」两套。
    """
    import importlib.util

    script = Path(__file__).resolve().parent / "check_feature_parity.py"
    spec = importlib.util.spec_from_file_location("check_feature_parity", script)
    module = importlib.util.module_from_spec(spec)
    # dataclass 解析字符串注解时要回查 sys.modules，先注册再执行。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    layout = module.Layout(REPO)
    report = module.evaluate(layout, REPO / "docs" / "audit" / "feature-parity.json")
    return module.to_json(report), list(report.violations)


def _sql_op(node: ast.AST) -> str:
    text = ""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        text = node.value
    elif isinstance(node, ast.JoinedStr):
        text = "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    head = text.lstrip().split(" ", 1)[0].upper() if text.strip() else ""
    if head in {"SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "PRAGMA", "CREATE", "DROP", "ALTER"}:
        return head.lower()
    return "raw"


def scan_sql() -> tuple[list[str], int]:
    fingerprints: list[str] = []
    sites = 0
    for layer in ("application", "runtime"):
        for path in sorted((SRC / layer).rglob("*.py")):
            rel = path.relative_to(SRC).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))

            class Visitor(ast.NodeVisitor):
                def __init__(self) -> None:
                    self.stack: list[str] = []

                def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                    self.stack.append(node.name)
                    self.generic_visit(node)
                    self.stack.pop()

                visit_AsyncFunctionDef = visit_FunctionDef

                def visit_Call(self, node: ast.Call) -> None:
                    nonlocal sites
                    func = node.func
                    if isinstance(func, ast.Attribute) and func.attr in SQL_METHODS:
                        sites += 1
                        fn = ".".join(self.stack) or "<module>"
                        arg = node.args[0] if node.args else None
                        op = _sql_op(arg) if arg is not None else "raw"
                        fingerprints.append(f"{rel}::{fn}::{func.attr}::{op}")
                    self.generic_visit(node)

            Visitor().visit(tree)
    return sorted(set(fingerprints)), sites


def scan_events() -> tuple[set[str], list[str], list[str]]:
    sys.path.insert(0, str(SRC))
    from agent_workbench.events.catalog import CATALOG

    kinds: set[str] = set()
    unknown: list[str] = []
    dynamic: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))

        class Visitor(ast.NodeVisitor):
            def __init__(self) -> None:
                self.stack: list[str] = []

            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Call(self, node: ast.Call) -> None:
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else (
                    func.id if isinstance(func, ast.Name) else ""
                )
                if name == "emit" and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        kinds.add(arg.value)
                        if arg.value not in CATALOG:
                            unknown.append(f"{rel}:{node.lineno} {arg.value}")
                    else:
                        caller = ".".join(self.stack) or "<module>"
                        if (rel, caller) not in ALLOWED_DYNAMIC_EMIT:
                            dynamic.append(f"{rel}:{node.lineno} caller={caller}")
                self.generic_visit(node)

        Visitor().visit(tree)
    return kinds, sorted(set(unknown)), sorted(dynamic)


def _module_name(path: Path) -> str:
    rel = path.relative_to(SRC).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(["agent_workbench", *parts])


def scan_cycles() -> list[list[str]]:
    graph: dict[str, set[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        mod = _module_name(path)
        edges: set[str] = set()
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("agent_workbench"):
                targets.append(node.module)
                for alias in node.names:
                    targets.append(f"{node.module}.{alias.name}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("agent_workbench"):
                        targets.append(alias.name)
            for target in targets:
                parts = target.split(".")
                while len(parts) > 1:
                    candidate = ".".join(parts)
                    if (SRC / Path(*parts[1:]).with_suffix(".py")).exists() or (
                        SRC / Path(*parts[1:]) / "__init__.py"
                    ).exists():
                        edges.add(candidate)
                        break
                    parts.pop()
        graph[mod] = edges

    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    idx: dict[str, int] = {}
    low: dict[str, int] = {}
    cycles: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index
        idx[node] = low[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in graph.get(node, ()):  # noqa: B007
            if nxt not in graph:
                continue
            if nxt not in idx:
                strongconnect(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], idx[nxt])
        if low[node] == idx[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                cycles.append(sorted(component))

    for mod in graph:
        if mod not in idx:
            strongconnect(mod)
    return cycles


def scan_sizes() -> dict[str, int]:
    out: dict[str, int] = {}
    for rel in SIZE_TARGETS:
        path = SRC / rel
        out[rel] = len(path.read_text(encoding="utf-8-sig").splitlines())
    return out


def scan_state_writes() -> list[str]:
    """R2.4：执行管线不得直接写 turn / session 状态。

    规则建模在调用形态上而不是行号或文本：``repo.turns.finish(...)``、
    ``host.repo.sessions.set_status(...)`` 一律违规，必须回到 lifecycle。
    """
    findings: list[str] = []
    for rel in STATE_WRITER_FILES:
        path = SRC / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute) or func.attr not in STATE_METHODS:
                continue
            if isinstance(func.value, ast.Attribute) and func.value.attr in STATE_OWNERS:
                findings.append(f"{rel}:{node.lineno} {ast.unparse(func)}")

    # A11：群组 / 协作 / Task 状态写入所有权。
    for rel, owners in GROUP_STATE_WRITERS.items():
        path = SRC / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute) or func.attr not in {
                method for _owner, methods in owners for method in methods
            }:
                continue
            if isinstance(func.value, ast.Attribute) and any(
                func.value.attr == owner for owner, _methods in owners
            ):
                findings.append(
                    f"{rel}:{node.lineno} group-state-owner {ast.unparse(func)}"
                )
    return sorted(findings)


def build_report() -> Report:
    report = Report()
    report.sql_fingerprints, report.sql_sites = scan_sql()
    report.event_kinds, report.unknown_events, report.dynamic_emits = scan_events()
    report.cycles = scan_cycles()
    report.sizes = scan_sizes()
    report.state_writes = scan_state_writes()
    report.parity, report.parity_violations = scan_feature_parity()
    if BASELINE.exists():
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        allowed = set(baseline.get("sql_fingerprints", []))
        report.new_sql = sorted(set(report.sql_fingerprints) - allowed)
        report.removed_sql = sorted(allowed - set(report.sql_fingerprints))
    else:
        report.new_sql = sorted(report.sql_fingerprints)
    return report


def _load_baseline(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_baseline(report: Report, *, allow_expand: bool = False) -> int:
    """Rewrite the whitelist, refusing any expansion unless explicitly allowed.

    A gate only holds while its whitelist cannot be widened silently: a new SQL
    call site has to be a reviewed design decision, not the side effect of a
    rebuild. ``size_baseline`` keeps the recorded reference instead of drifting
    to whatever the tree currently measures, so shrinking never loosens it.
    """

    def commit() -> str:
        try:
            return subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=False
            ).stdout.strip()
        except Exception:  # noqa: BLE001
            return ""

    old = _load_baseline(BASELINE)
    old_fps = set(old.get("sql_fingerprints") or [])
    added = sorted(set(report.sql_fingerprints) - old_fps) if old_fps else []
    if added and not allow_expand:
        print("baseline write refused: it would add SQL fingerprints")
        for item in added:
            print(f"  + {item}")
        print("move the statement into storage/, or rerun with --allow-expand after review")
        return 1

    size_baseline = {rel: int(value) for rel, value in (old.get("size_baseline") or {}).items()}
    for rel, value in report.sizes.items():
        size_baseline.setdefault(rel, value)

    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "note": "R1 gate baseline: SQL call-site fingerprints, not line counts",
        "commit": commit(),
        "sql_sites": report.sql_sites,
        "sql_fingerprints": report.sql_fingerprints,
        "event_kinds": sorted(report.event_kinds),
        "size_baseline": size_baseline,
    }
    BASELINE.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"baseline written: {BASELINE} ({len(report.sql_fingerprints)} fingerprints)")
    return 0


def configure(repo: Path | None = None, baseline: Path | None = None) -> None:
    """把扫描根与基线路径做成可注入的，测试用临时副本即可验证负例。"""
    global REPO, SRC, BASELINE
    if repo is not None:
        REPO = Path(repo).resolve()
        SRC = REPO / "src" / "agent_workbench"
    if baseline is not None:
        BASELINE = Path(baseline).resolve()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AgentWorkbench architecture boundary gate")
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument(
        "--allow-expand",
        action="store_true",
        help="允许 --write-baseline 增加 SQL 指纹（必须随评审说明一起提交）",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict-size", action="store_true")
    parser.add_argument("--root", type=Path, default=None, help="扫描根目录（默认仓库根）")
    parser.add_argument("--baseline", type=Path, default=None, help="白名单基线路径（默认 docs/audit/gate-baseline.json）")
    args = parser.parse_args(argv)
    configure(args.root, args.baseline)

    report = build_report()
    if args.write_baseline:
        refused = write_baseline(report, allow_expand=args.allow_expand)
        # A rebuild defines the new reference; comparing against the pre-write
        # report would immediately report its own expansion as a violation.
        return refused

    violations = 0
    if report.new_sql:
        violations += len(report.new_sql)
    if report.unknown_events:
        violations += len(report.unknown_events)
    if report.dynamic_emits:
        violations += len(report.dynamic_emits)
    if report.cycles:
        violations += len(report.cycles)
    if report.state_writes:
        violations += len(report.state_writes)
    if report.parity_violations:
        violations += len(report.parity_violations)
    if args.strict_size:
        for rel, cap in SIZE_TARGETS.items():
            if report.sizes.get(rel, 0) > cap:
                violations += 1

    if args.json:
        print(json.dumps(
            {
                "sql_sites": report.sql_sites,
                "sql_fingerprints": len(report.sql_fingerprints),
                "new_sql": report.new_sql,
                "removed_sql": report.removed_sql,
                "event_kinds": len(report.event_kinds),
                "unknown_events": report.unknown_events,
                "dynamic_emits": report.dynamic_emits,
                "cycles": report.cycles,
                "sizes": report.sizes,
                "state_writes": report.state_writes,
                "feature_parity": report.parity,
                "violations": violations,
            },
            ensure_ascii=False,
            indent=1,
        ))
    else:
        print(f"SQL sites: {report.sql_sites}  fingerprints: {len(report.sql_fingerprints)}")
        print(f"event kinds: {len(report.event_kinds)}  unregistered: {len(report.unknown_events)}")
        print(f"cycles: {len(report.cycles)}")
        for rel, lines in report.sizes.items():
            soft = SIZE_SOFT.get(rel)
            cap = SIZE_TARGETS.get(rel)
            state = "within R1 baseline" if lines <= (soft or lines) else "above R1 baseline"
            print(f"  size {rel}: {lines} lines (R1 baseline {soft}, R2 target {cap}) -> {state}")
        for item in report.new_sql:
            print(f"  NEW SQL: {item}")
        for item in report.unknown_events:
            print(f"  UNREGISTERED EVENT: {item}")
        for item in report.dynamic_emits:
            print(f"  DYNAMIC EVENT: {item}")
        for comp in report.cycles:
            print(f"  CYCLE: {' <-> '.join(comp)}")
        for item in report.state_writes:
            print(f"  STATE WRITE OUTSIDE LIFECYCLE: {item}")
        parity = report.parity or {}
        print(
            f"  feature parity: routes {parity.get('routes', 0)}  "
            f"missing entries {len(parity.get('missing_routes') or [])}  "
            f"known gaps {parity.get('known_gaps', 0)} detected / {parity.get('registered_gaps', 0)} registered  "
            f"exemptions {len(parity.get('exemptions') or [])}"
        )
        for item in report.parity_violations:
            print(f"  PARITY: {item}")
        if report.removed_sql:
            print(f"  removed since baseline (ok, baseline can be tightened): {len(report.removed_sql)}")
        print("RESULT:", "PASS" if violations == 0 else f"FAIL ({violations} violations)")
    return 0 if violations == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
