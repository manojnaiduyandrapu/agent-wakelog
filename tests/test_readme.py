import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_the_table_matches_the_saved_results():
    command = [sys.executable, "experiments/planted_faults.py", "--table"]
    made = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    readme = (ROOT / "README.md").read_text()
    assert readme.split("<!-- faults -->\n")[1].split("<!-- /faults -->")[0] == made


def test_the_dashboard_only_asks_for_names_that_exist():
    from agent_wakelog import names

    known = {v for v in vars(names).values() if isinstance(v, str)}
    dashboard = json.loads((ROOT / "grafana" / "dashboard.json").read_text())
    queries = " ".join(t["query"] for p in dashboard["panels"] for t in p["targets"])
    words = queries.replace("(", " ").replace(")", " ").replace(",", " ").split()
    used = {w.removeprefix("span.") for w in words if w.startswith("span.")}
    assert used and used <= known
