"""Extract one roadmap step and its phase context from original Markdown."""

import dataclasses as dc
import re

_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+)$")
_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)(?:\.)?(?:\s|$)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


@dc.dataclass(frozen=True, slots=True)
class Heading:
    """Record the position of a root heading, for example phase 2."""

    line: int
    level: int
    number: str | None


def _closes_fence(line: str, fence: str) -> bool:
    """Test a matching fence marker without interpreting its content.

    Returns
    -------
    bool
        Whether the candidate closes the active fence.
    """
    marker = _FENCE.fullmatch(line.rstrip(" \t"))
    return marker is not None and marker.group(1).startswith(fence)


def _after_fence(line: str, fence: str) -> str | None:
    """Keep a fence active until its matching closing marker.

    Returns
    -------
    str | None
        Active marker, or none once closed.
    """
    return None if _closes_fence(line, fence) else fence


def _source_heading(index: int, line: str) -> Heading | None:
    """Parse one eligible root line into a heading.

    Returns
    -------
    Heading | None
        Heading when the source line starts one.
    """
    match = _HEADING.match(line)
    if match is None:
        return None
    number = _NUMBER.match(match.group(2))
    return Heading(index, len(match.group(1)), number.group(1) if number else None)


def _headings(lines: list[str]) -> list[Heading]:
    """Ignore code examples when locating root section boundaries.

    Returns
    -------
    list[Heading]
        Numbered and unnumbered source headings outside fences.
    """
    found: list[Heading] = []
    fence: str | None = None
    for index, line in enumerate(lines):
        marker = _FENCE.match(line)
        if fence is not None:
            fence = _after_fence(line, fence)
            continue
        if marker:
            fence = marker.group(1)
            continue
        heading = _source_heading(index, line)
        if heading is not None:
            found.append(heading)
    return found


def _next_boundary(headings: list[Heading], start: Heading, length: int) -> int:
    """Find the first sibling or ancestor heading after a section.

    Returns
    -------
    int
        Exclusive end line, or the source length.
    """
    return next(
        (
            item.line
            for item in headings
            if item.line > start.line and item.level <= start.level
        ),
        length,
    )


def _inside_phase(item: Heading, phase: Heading, end: int) -> bool:
    """Test whether a heading belongs to the selected phase.

    Returns
    -------
    bool
        Whether its line lies strictly within the phase boundaries.
    """
    return phase.line < item.line < end


def _step_candidates(
    headings: list[Heading], phase: Heading, end: int, number: str
) -> list[Heading]:
    """Find numbered child headings within one phase.

    Returns
    -------
    list[Heading]
        All matches, so duplicate numbering can be rejected.
    """
    return [
        item
        for item in headings
        if _inside_phase(item, phase, end)
        and item.number == number
        and item.level > phase.level
    ]


def _selected_headings(
    headings: list[Heading], phase_number: str, step_number: str, length: int
) -> tuple[Heading, Heading, Heading] | None:
    """Find unique parent, step and first sibling for the selected anchor.

    Returns
    -------
    tuple[Heading, Heading, Heading] | None
        Verified source boundaries, or none for an ambiguous selector.
    """
    phases = [item for item in headings if item.number == phase_number]
    if len(phases) != 1:
        return None
    phase = phases[0]
    phase_end = _next_boundary(headings, phase, length)
    steps = _step_candidates(headings, phase, phase_end, step_number)
    if len(steps) != 1:
        return None
    step = steps[0]
    first_step = next(
        (
            item
            for item in headings
            if _inside_phase(item, phase, phase_end) and item.level == step.level
        ),
        None,
    )
    return (phase, step, first_step) if first_step is not None else None


def step_excerpt(markdown: str, phase_number: str, step_number: str) -> str | None:
    r"""Return one complete source step with its parent phase introduction.

    For example, ``step_excerpt('## 2. Phase\nIntro\n### 2.1. Step', '2',
    '2.1')`` returns both headings and the phase introduction. A missing or
    ambiguous selector returns ``None`` rather than adjacent source text.

    Returns
    -------
    str | None
        Exact section source without neighbouring steps, if verified.
    """
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    headings = _headings(lines)
    selected = _selected_headings(headings, phase_number, step_number, len(lines))
    if selected is None:
        return None
    phase, step, first_step = selected
    introduction = "\n".join(lines[phase.line : first_step.line]).rstrip()
    section = "\n".join(
        lines[step.line : _next_boundary(headings, step, len(lines))]
    ).rstrip()
    return "\n\n".join(filter(None, (introduction, section)))
