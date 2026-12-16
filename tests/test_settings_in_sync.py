"""The settings are listed in four places that must agree.

GitHub rejects a run whose caller passes a name the reusable workflow does not
declare, and a name missing from ``.env.example`` can't be found for local runs.
"""

from pathlib import Path

import pytest
import yaml
from dotenv import dotenv_values

ROOT = Path(__file__).parents[1]
SELF_REVIEW = ROOT / ".github/workflows/pr-review.yml"
REUSABLE = ROOT / ".github/workflows/pr-review-reusable.yml"
CALLER_TEMPLATE = ROOT / "templates/pr-review-caller.yml"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _env_names(path: Path) -> set[str]:
    """Every env var the workflow's review job sets, on the job or on a step."""
    job = _load(path)["jobs"]["review"]
    blocks = [job, *job["steps"]]
    return {name for block in blocks for name in block.get("env", {})}


@pytest.mark.parametrize("workflow", [SELF_REVIEW, REUSABLE], ids=lambda path: path.name)
def test_env_example_lists_exactly_what_the_workflow_sets(workflow) -> None:
    assert _env_names(workflow) == set(dotenv_values(ROOT / ".env.example"))


def test_the_reusable_workflow_declares_everything_the_template_passes() -> None:
    job = _load(CALLER_TEMPLATE)["jobs"]["review"]
    declared = _load(REUSABLE)[True]["workflow_call"]  # YAML reads the key `on` as True

    assert set(job["with"]) == set(declared["inputs"])
    assert set(job["secrets"]) == set(declared["secrets"])
