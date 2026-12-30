"""Share strict JSON input checks between the pure Studio composers."""

import functools
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class InvalidRequestError(ValueError):
    """Describe an invalid caller value while preserving the ValueError contract."""

    def __init__(self, field: str, reason: str) -> None:
        """Build one safe validation message from a field and its rule."""
        super().__init__(f"{field} {reason}")


def invalid_request_error(field: str, reason: str) -> typ.NoReturn:
    """Raise one typed ``ValueError`` for a caller validation failure.

    Raises
    ------
    InvalidRequestError
        A field-specific validation message.
    """
    raise InvalidRequestError(field, reason)


def shell_quote(value: str) -> str:
    """Quote one literal POSIX shell argument for copied commands.

    For example, an apostrophe stays literal when the copied shell parses it.

    Returns
    -------
    str
        A shell word that restores the original text.
    """
    if "\0" in value:
        invalid_request_error("shell argument", "cannot contain NUL.")
    return "'" + value.replace("'", "'\\''") + "'"


def object_fields(
    value: object,
    *,
    name: str,
    allowed: cabc.Collection[str],
    required: cabc.Collection[str],
) -> dict[str, object]:
    """Check one closed JSON object and return its string-keyed values.

    Returns
    -------
    dict[str, object]
        A shallow copy of the checked object.

    """
    if not isinstance(value, dict):
        invalid_request_error(name, "must be an object.")
    frame: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            invalid_request_error(name, "must use string keys.")
        frame[key] = item
    keys = set(frame)
    if extra := keys - set(allowed):
        fields = ", ".join(sorted(extra))
        invalid_request_error(name, f"has unsupported fields: {fields}.")
    if missing := set(required) - keys:
        fields = ", ".join(sorted(missing))
        invalid_request_error(name, f"is missing fields: {fields}.")
    return frame


def _scalar[T: (str, bool)](
    expected: type[T], reason: str, value: object, *, name: str
) -> T:
    """Validate a named composer field without coercing JSON values.

    Returns
    -------
    T
        The supplied string or boolean after checking its type.
    """
    if not isinstance(value, expected):
        invalid_request_error(name, reason)
    return value


string_value = functools.partial(_scalar, str, "must be a string.")
boolean_value = functools.partial(_scalar, bool, "must be a boolean.")


def optional_string(
    frame: dict[str, object], key: str, *, allow_null: bool = False
) -> str | None:
    """Read an absent optional string, rejecting null unless permitted.

    Returns
    -------
    str or None
        The string value, or ``None`` when absent or explicitly nullable.

    """
    if key not in frame:
        return None
    value = frame[key]
    if value is None and allow_null:
        return None
    return string_value(value, name=key)


def string_list(value: object, *, name: str) -> tuple[str, ...]:
    """Return a tuple after checking each item in a JSON string array.

    Returns
    -------
    tuple[str, ...]
        The validated items in their original order.

    """
    if not isinstance(value, list):
        invalid_request_error(name, "must be an array of strings.")
    values: list[str] = []
    for item in value:
        if not isinstance(item, str):
            invalid_request_error(name, "must be an array of strings.")
        values.append(item)
    return tuple(values)
