"""Verify strict XDG Base Directory resolution for state, config, and cache."""

import dataclasses as dc
import pathlib

import cyclopts
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ishiban.xdg_paths import (
    DirectorySelector,
    select_cache_directory,
    select_config_directory,
    select_state_directory,
)

COMMAND_CHAIN = ("collect",)


@dc.dataclass(frozen=True, slots=True)
class _ResolverCase:
    """Bundle one XDG root's variable, fallback segments, flag, and selector."""

    env_var: str
    fallback_parts: tuple[str, ...]
    flag_name: str
    resolver: DirectorySelector


_CASES: list[_ResolverCase] = [
    _ResolverCase(
        "XDG_STATE_HOME",
        (".local", "state"),
        "--state-directory",
        select_state_directory,
    ),
    _ResolverCase(
        "XDG_CONFIG_HOME",
        (".config",),
        "--config-directory",
        select_config_directory,
    ),
    _ResolverCase(
        "XDG_CACHE_HOME",
        (".cache",),
        "--cache-directory",
        select_cache_directory,
    ),
]


@pytest.mark.parametrize("case", _CASES, ids=["state", "config", "cache"])
def test_absolute_xdg_env_wins_without_creating_directory(
    tmp_path: pathlib.Path,
    case: _ResolverCase,
) -> None:
    """An absolute XDG environment variable selects <root>/ishiban lazily."""
    root = tmp_path / "custom-xdg"
    selected = case.resolver(
        None,
        environ={case.env_var: str(root), "HOME": str(tmp_path / "home")},
        command_chain=COMMAND_CHAIN,
    )
    assert selected == root / "ishiban", (
        "Valid absolute XDG environment values must select <root>/ishiban."
    )
    assert not selected.exists(), "Resolution must not create directories."


@pytest.mark.parametrize("case", _CASES, ids=["state", "config", "cache"])
@pytest.mark.parametrize(
    "bad_value",
    [None, "", "relative/dir", "~/.xdg"],
    ids=["unset", "empty", "relative", "tilde"],
)
def test_invalid_or_missing_xdg_falls_back_to_home(
    tmp_path: pathlib.Path,
    case: _ResolverCase,
    bad_value: str | None,
) -> None:
    """Missing, empty, or relative XDG values fall back under HOME."""
    home = tmp_path / "home"
    environ = {"HOME": str(home)}
    if bad_value is not None:
        environ[case.env_var] = bad_value
    selected = case.resolver(None, environ=environ, command_chain=COMMAND_CHAIN)
    assert selected == home.joinpath(*case.fallback_parts, "ishiban"), (
        "Fallback must follow the XDG Base Directory Specification."
    )


@pytest.mark.parametrize("case", _CASES, ids=["state", "config", "cache"])
def test_explicit_override_is_returned_unchanged(case: _ResolverCase) -> None:
    """Explicit CLI paths bypass environment lookup without normalization."""
    explicit = pathlib.Path("relative/override")
    selected = case.resolver(explicit, environ={}, command_chain=COMMAND_CHAIN)
    assert selected == explicit, "Explicit overrides must be returned verbatim."


@pytest.mark.parametrize("case", _CASES, ids=["state", "config", "cache"])
def test_unusable_home_raises_validation_error_with_remedy(
    case: _ResolverCase,
) -> None:
    """Relative or empty HOME raises a Cyclopts error naming the XDG variable."""
    with pytest.raises(cyclopts.ValidationError) as exc_info:
        case.resolver(None, environ={"HOME": "relative"}, command_chain=COMMAND_CHAIN)
    message = str(exc_info.value)
    assert case.env_var in message, "The diagnostic must name the XDG variable."
    assert case.flag_name in message, "The diagnostic must name the CLI override."


@settings(max_examples=40, deadline=None)
@given(
    segment=st.text(
        alphabet=st.characters(
            whitelist_categories=("Ll", "Lu", "Nd"), whitelist_characters="-_"
        ),
        min_size=1,
        max_size=12,
    ),
    is_relative=st.booleans(),
)
def test_config_directory_property_respects_absolute_only_rule(
    segment: str,
    *,
    is_relative: bool,
) -> None:
    """Only absolute XDG_CONFIG_HOME overrides the HOME/.config fallback."""
    home = pathlib.Path("/srv/ishiban-prop-home")
    raw = f"{segment}/nested" if is_relative else f"/srv/xdg-{segment}"
    selected = select_config_directory(
        None,
        environ={"XDG_CONFIG_HOME": raw, "HOME": str(home)},
        command_chain=COMMAND_CHAIN,
    )
    expected = (
        home / ".config" / "ishiban" if is_relative else pathlib.Path(raw) / "ishiban"
    )
    assert selected == expected, (
        "Absolute XDG_CONFIG_HOME must win and relative values must fall back."
    )
