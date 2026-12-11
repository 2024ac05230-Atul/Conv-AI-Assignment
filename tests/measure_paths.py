"""Measure observed Python 3.13 bytecode decision paths without third-party tools."""
import dis
from collections import defaultdict
from pathlib import Path
import sys
import tempfile
from types import CodeType
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from servicemate import evidence, release_checks
from servicemate.evaluate import evaluate

SOURCE = ROOT / "servicemate"
EVENT = sys.monitoring.events.BRANCH


def source_decisions(code):
    for instruction in dis.get_instructions(code):
        if instruction.opname.startswith(("POP_JUMP", "JUMP_IF")) or instruction.opname == "FOR_ITER":
            yield (code.co_qualname, code.co_firstlineno, instruction.offset), instruction.positions.lineno
    for constant in code.co_consts:
        if isinstance(constant, CodeType):
            yield from source_decisions(constant)


def main():
    observed = defaultdict(set)

    def observe(code, offset, dest):
        if code.co_filename.startswith(str(SOURCE)):
            observed[(Path(code.co_filename).name, code.co_qualname, code.co_firstlineno, offset)].add(dest)

    tool_id = 4
    sys.monitoring.use_tool_id(tool_id, "servicemate-paths")
    sys.monitoring.register_callback(tool_id, EVENT, observe)
    sys.monitoring.set_events(tool_id, EVENT)
    try:
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
        if not unittest.TextTestRunner().run(suite).wasSuccessful():
            return 1
        with tempfile.TemporaryDirectory() as tmp:
            for mode, expected in (("offline", 0), ("baseline", 1)):
                path = Path(tmp)
                result = evaluate(ROOT / "data/test_plan.json", path / f"{mode}.jsonl",
                                  path / f"{mode}.json", planner_mode=mode)
                if result != expected:
                    return 1
            for module in (evidence, release_checks):
                with patch("sys.argv", [module.__name__, "--output", str(path / module.__name__)]):
                    module.main()
    finally:
        sys.monitoring.set_events(tool_id, 0)
        sys.monitoring.free_tool_id(tool_id)

    print("\nModule | Two-way decisions | Both observed | One observed | Neither observed")
    for file in sorted(SOURCE.glob("*.py")):
        code = compile(file.read_text(encoding="utf-8"), str(file), "exec", dont_inherit=True)
        decisions = list(source_decisions(code))
        if not decisions:
            continue
        counts = defaultdict(int)
        for key, lineno in decisions:
            counts[min(2, len(observed[(file.name, *key)]))] += 1
        print(f"{file.name} | {len(decisions)} | {counts[2]} | {counts[1]} | {counts[0]}")
    print("Python 3.13 conditional jumps and loop iterations only. Exception edges and subprocess coverage are excluded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
