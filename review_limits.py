"""The numbers to tune after seeing real reviews, in one place.

They apply to every repo that uses this reviewer. Settings that differ per repo,
such as the model, are GitHub variables (see the README). Limits that only make
sense next to the code using them, such as text lengths, stay in that module.
"""

# --- The critic's loop (graph/review_graph.py) -----------------------------

#: How often the critic may run in one review. 1 turns the loop off: findings
#: it is uncertain about then go straight to the judge. Every extra run costs a
#: reviewer and a critic conversation, but only when a finding is uncertain.
MAX_REVIEW_ITERATIONS = 2

# --- Code lookups (agents/tool_loop.py) ------------------------------------

# A safety stop for a model that never stops asking, set high on purpose: lower
# them once the [tool] log lines show what real PRs need. They count for each
# agent run separately, and one review can have several.
#: Replies that ask for lookups. Each one sends the whole conversation again.
MAX_ROUNDS = 20
MAX_LOOKUPS = 100
MAX_SECONDS = 60 * 60

# --- Labels (orchestrator/judge.py) ----------------------------------------

# Reviewer confidence needed for each label when the critic could not settle a
# finding. The ``confidence`` rule in prompts/logic-reviewer.md names the same
# two numbers, so change both.
#: From here, a finding the critic gave no answer for is shown as an issue.
REPORT_THRESHOLD = 0.90
#: From here, an unproven finding is a suggestion; below, it is weak.
SUGGESTION_THRESHOLD = 0.70
