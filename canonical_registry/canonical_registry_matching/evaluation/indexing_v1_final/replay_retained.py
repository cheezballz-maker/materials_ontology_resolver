"""Replay frozen persistence/pipeline controls with isolated evidence outputs."""
import argparse
import json
from pathlib import Path
import shutil
import sys

OUT = Path(__file__).resolve().parent
BASE = OUT.parents[2]
SCRIPTS = {
    "association": ("controlled_identity_reuse", "evaluate.py"),
    "unified": ("unified_substance_resolution", "evaluate_pipeline.py"),
    "creation": ("canonical_substance_creation", "evaluate.py"),
    "nsc001": ("canonical_registry_matching", "run_regressions.py"),
    "nsc002": ("canonical_registry_matching", "run_regressions.py"),
}
parser = argparse.ArgumentParser()
parser.add_argument("suite", choices=SCRIPTS)
args = parser.parse_args()
folder, filename = SCRIPTS[args.suite]
target = OUT / "retained" / args.suite
target.mkdir(parents=True, exist_ok=True)
for name in ("evaluation", "fixtures", "examples"):
    (target / name).mkdir(exist_ok=True)
shutil.copytree(BASE / folder / "controls", target / "controls", dirs_exist_ok=True)
sys.path[:0] = [str(BASE / folder), str(BASE), str(BASE.parent)]
file = BASE / folder / filename
code = file.read_text().replace(
    "H=Path(__file__).resolve().parent;B=H.parent", "H=NEW_OUT;B=BASE", 1
)
assert "H=NEW_OUT;B=BASE" in code
context = {"__file__": str(file), "__name__": "isolated_retained_replay", "NEW_OUT": target, "BASE": BASE}
exec(compile(code, str(file), "exec"), context)
if args.suite.startswith("nsc"):
    context["run"](args.suite)
else:
    context["main"]()
    artifact = "end_to_end_results.json" if args.suite == "unified" else "benchmark_results.json"
    result = json.loads((target / "evaluation" / artifact).read_text())
    assert result["passed"] == result["total"]
    print(args.suite, result["passed"], "controls passed")
