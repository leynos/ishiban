"""Choose default project references from a successful directory listing."""

import fnmatch

DOCUMENT_EXCLUSIONS = ("contents.md", "roadmap.md", "*-roadmap.md")
_DOCUMENT_SUFFIXES = (".md", ".json", ".html")


def _eligible(name: str) -> bool:
    """Reject nested, ambiguous or multiline paths before prompt interpolation.

    Returns
    -------
    bool
        Whether a direct filename such as design.md can seed a project.
    """
    if not name.isprintable() or name.strip() != name:
        return False
    if any(char in name for char in "/\\`"):
        return False
    folded = name.casefold()
    return folded.endswith(_DOCUMENT_SUFFIXES) and not any(
        fnmatch.fnmatchcase(folded, pattern) for pattern in DOCUMENT_EXCLUSIONS
    )


def default_documents(names: tuple[str, ...]) -> list[str]:
    """Select stable direct references, for example docs/design.md.

    Returns
    -------
    list
        Distinct eligible paths in deterministic order, preserving case.
    """
    return sorted({f"docs/{name}" for name in names if _eligible(name)})
