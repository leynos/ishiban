"""Share the bounded GitHub tree query between roadmap and ExecPlan readers."""

import typing as typ

import msgspec

DIRECTORY_QUERY = """
query StudioDirectory($owner:String!, $name:String!, $expression:String!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner
    object(expression:$expression) {
      __typename
      ... on Tree { entries { name type mode } }
    }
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

    typename: typ.Literal["Blob", "Commit", "Tag", "Tree"] = msgspec.field(
        name="__typename", default="Tree"
    )
    entries: list[_Entry] | None = None

    def __post_init__(self) -> None:
        """Require entries when the fragment identifies a tree.

        Raises
        ------
        ValueError
            When a tree lacks entries or another object supplies them.
        """
        if self.typename == "Tree" and self.entries is None:
            message = "Tree directory response omitted entries."
            raise ValueError(message)
        if self.typename != "Tree" and self.entries is not None:
            message = "Non-tree directory response included entries."
            raise ValueError(message)
