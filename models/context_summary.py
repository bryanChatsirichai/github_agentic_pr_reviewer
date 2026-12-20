"""ContextSummary: stats about a PR's diff, part of ``PRContext``."""

from pydantic import BaseModel


class ContextSummary(BaseModel):
    """Stats about the diff, computed once by ``build_context``."""

    #: Length of ``PRContext.diff`` in characters.
    diff_size: int
    #: In the order of ``PRContext.changed_files``.
    file_list: list[str]
