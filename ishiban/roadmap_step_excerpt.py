"""Extract one roadmap step and its phase context from original Markdown."""

import dataclasses as dc
import re

_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+)$")
_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)(?:\.)?(?:\s|$)")
_TAB_STOP = 4
_ITEM = re.compile(r"^( {0,3}(?:[-+*]|[0-9]{1,9}[.)]))([ \t]+|$)")
_COMMENT = re.compile(r"^ {0,3}<!--")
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


def _item_column(line: str) -> int:
    """Measure the first content column of a top-level Markdown item.

    Returns
    -------
    int
        Two for a normal bullet, three for a single-digit ordered item,
        or zero for a line outside a list.
    """
    marker = _ITEM.match(line)
    if marker is None:
        return 0
    end = len(marker[1])
    column = len(marker[0].expandtabs(_TAB_STOP))
    if column - end > _TAB_STOP or marker.end() == len(line):
        return end + 1
    return column


def _is_prose(text: str) -> bool:
    """Identify lines that can continue a list paragraph without indentation.

    Returns
    -------
    bool
        False for a blank line, heading or fence.
    """
    return bool(text) and not (_HEADING.match(text) or _FENCE.match(text))


@dc.dataclass(slots=True)
class _Blocks:
    """Track only the outer list item and literal blocks that can hide headings."""

    fence: str | None = None
    comment: bool = False
    item: int = 0
    paragraph: bool = False

    def _in_item(self, line: str) -> bool:
        """Preserve the outer list across blank lines and lazy continuations.

        Returns
        -------
        bool
            Whether the line belongs to an item, including a nested heading.
        """
        text = line.lstrip(" \t")
        indent = len(line[: len(line) - len(text)].expandtabs(_TAB_STOP))
        was_prose = self.paragraph
        self.paragraph = _is_prose(text)
        if not text or 0 < self.item <= indent:
            return bool(self.item)
        column = _item_column(line)
        continues_prose = was_prose and self.paragraph
        if column or not continues_prose:
            self.item = column
        return bool(self.item)

    def at_root(self, line: str) -> bool:
        """Advance past one line of source.

        Returns
        -------
        bool
            Whether a heading on this line can delimit the excerpt.
        """
        if self.fence is not None:
            if _closes_fence(line, self.fence):
                self.fence = None
            return False
        if self.comment or _COMMENT.match(line):
            self.comment = "-->" not in line
            return False
        if self._in_item(line):
            return False
        marker = _FENCE.match(line)
        if marker:
            self.fence = marker[1]
            return False
        return True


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
    blocks = _Blocks()
    for index, line in enumerate(lines):
        if not blocks.at_root(line):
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
