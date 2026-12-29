"""Share strict JSON input checks between the pure Studio composers."""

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


def string_value(value: object, *, name: str) -> str:
    """Return one string value or identify its invalid field.

    Returns
    -------
    str
        The unchanged string value.

    """
    if not isinstance(value, str):
        invalid_request_error(name, "must be a string.")
    return value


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


def boolean_value(value: object, *, name: str) -> bool:
    """Return one JSON boolean rather than accepting integer lookalikes.

    Returns
    -------
    bool
        The unchanged boolean value.

    """
    if not isinstance(value, bool):
        invalid_request_error(name, "must be a boolean.")
    return value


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
