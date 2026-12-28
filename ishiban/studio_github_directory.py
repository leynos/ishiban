"""Share the bounded GitHub tree query between roadmap and ExecPlan readers."""

import msgspec

DIRECTORY_QUERY = """
query StudioDirectory($owner:String!, $name:String!, $expression:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    object(expression:$expression) { ... on Tree { entries { name type mode } } }
  }
  rateLimit { remaining resetAt cost }
}
"""


class _Entry(msgspec.Struct):
    """A direct child of the requested directory."""

    name: str
    type: str
    mode: int | None = None


class Directory(msgspec.Struct):
    """The directory listing without file contents."""

    entries: list[_Entry]
