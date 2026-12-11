"""Run the collector's worker probe against independently changed kernel configurations."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch


def worker_revisions(eval_module, tmp_path, change):
    source = Path(__file__).resolve().parents[2] / "configs/kernel"
    kernel = tmp_path / "kernel"
    shutil.copytree(source, kernel)

    def local_worker(project, service, *command):
        assert (project, service) == ("dev", "platform-worker")
        assert command[:-2] == ("uv", "run", "--project", "apps/platform-worker", "--no-sync", "python", "-c")
        assert command[-1] == "/app/configs/kernel"
        return subprocess.check_output([sys.executable, "-c", command[-2], str(kernel)], text=True)

    with patch.object(eval_module, "_docker", side_effect=local_worker):
        before = eval_module.worker_reviewer_revision("dev")
        if change == "prompt":
            path = kernel / "products/kernel_demo/prompts/language_literal_review.v1.md"
            with path.open("a", encoding="utf-8") as file:
                file.write("\nReturn uncertain for ambiguous clauses.\n")
        elif change == "schema":
            path = kernel / "schemas/language_literal_review_output.schema.json"
            schema = json.loads(path.read_text(encoding="utf-8"))
            schema["properties"]["decisions"]["maxItems"] -= 1
            path.write_text(json.dumps(schema), encoding="utf-8")
        after = eval_module.worker_reviewer_revision("dev")
    assert before and after and (before == after) == (change is None)
    return before, after
