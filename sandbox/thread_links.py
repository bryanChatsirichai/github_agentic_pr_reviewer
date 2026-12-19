"""Links to the bot's inline comments on a pull request."""

from clients.github import get_review_threads
from orchestrator.memory import resolve_bot_login
from orchestrator.threads import threads_by_finding


def comment_links(pr_url: str, pr_number: int) -> dict[str, str]:
    """Map each finding ID to the link of its inline comment."""
    threads = threads_by_finding(get_review_threads(pr_number), resolve_bot_login())
    return {
        finding_id: f"{pr_url}#discussion_r{thread['comments'][0]['id']}"
        for finding_id, thread in threads.items()
    }
