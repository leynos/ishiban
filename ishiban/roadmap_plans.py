"""Decide which branches and files identify one roadmap task's ExecPlan."""

import re
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Mapsplice numbers each component with a u32, which has up to ten digits.
TASK_NUMBER = re.compile(r"[0-9]{1,10}(?:\.[0-9]{1,10}){2,6}")
MAX_TASK_BRANCHES = 3
_MAIN = "main"
# The lookahead keeps each component whole: "1-2-3rd" identifies 1.2, not 1.2.3.
_IDENTIFIER = re.compile(r"[0-9]+(?:[-.][0-9]+)*(?=-|\Z)")


def _identifies(name: str, number: str) -> bool:
    """Match the whole leading task identifier, not merely a prefix of it.

    For example, ``1-2-3-fix`` identifies 1.2.3, while ``1-2-3-4-plan``
    identifies its subtask 1.2.3.4.

    Returns
    -------
    bool
        Whether the final path component identifies this task.
    """
    base = name.rsplit("/", 1)[-1].removeprefix("roadmap-").removesuffix(".md")
    found = _IDENTIFIER.match(base)
    return found is not None and re.split(r"[-.]", found[0]) == number.split(".")


def plan_branches(
    names: cabc.Iterable[str], number: str, *, has_main: bool
) -> tuple[str, ...]:
    """Prefer matching task branches and always reserve a slot for main.

    Returns
    -------
    tuple of str
        Up to three distinct task branches by name, then main when present.
    """
    matches = sorted({name for name in names if _identifies(name, number)})
    return (*matches[:MAX_TASK_BRANCHES], *((_MAIN,) if has_main else ()))


def plan_filename(names: cabc.Iterable[str], number: str) -> str | None:
    """Find the first Markdown file for a task among one directory's files.

    Returns
    -------
    str or None
        For example ``1-2-3-fix.md``, or None without a match.
    """
    return next(
        (name for name in names if name.endswith(".md") and _identifies(name, number)),
        None,
    )
