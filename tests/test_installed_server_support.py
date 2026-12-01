"""The installed-server readiness probe tolerates a slow first response."""

import typing as typ

from tests import installed_server_support as support

if typ.TYPE_CHECKING:
    import pathlib
    import subprocess

    import pytest


class _RunningProcess:
    """A child that stays alive for the duration of the probe."""

    def poll(self) -> int | None:
        """Return ``None`` while the child is still running.

        Returns
        -------
        int | None
            ``None``, because the child has not exited.
        """
        return None


def test_a_timed_out_probe_is_retried(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stalled response must not abort a server that later becomes ready."""
    calls: list[str] = []

    def probe(_port: int, path: str) -> bytes:
        """Fail the first probe, then report readiness.

        Returns
        -------
        bytes
            The readiness body after the first attempt.

        Raises
        ------
        TimeoutError
            On the first probe, as a stalled response does.
        """
        calls.append(path)
        if len(calls) == 1:
            raise TimeoutError
        return b'{"status": "ok"}'

    process = typ.cast("subprocess.Popen[bytes]", _RunningProcess())
    monkeypatch.setattr(support, "url", probe)

    support.wait_for_ready(1, process, tmp_path)

    assert calls == ["/ready", "/ready"], "the probe must retry after a timeout"
