"""The ``curl`` stand-in for the release workflow tests.

It serves the PyPI JSON simple index, or one published file, from a directory
the test controls.
"""

import json
import os
import pathlib
import shutil

from tests.release_asset_provenance import sha256_hex
from tests.release_fake_state import FILES_URL, directory

_INDEX_URL = "https://pypi.org/simple/ishiban/"


def _next_status() -> str:
    """Return the next scripted index status; the last one repeats.

    Returns
    -------
    str
        The resolved string.
    """
    statuses = os.environ.get("FAKE_CURL_STATUSES", "200").split(",")
    counter = pathlib.Path(os.environ["FAKE_CALLS"]).with_suffix(".index-count")
    served = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    counter.write_text(str(served + 1), encoding="utf-8")
    return statuses[min(served, len(statuses) - 1)]


def _index_json() -> str:
    """Render the PyPI state as a PEP 691 JSON simple index.

    Returns
    -------
    str
        The resolved string.
    """
    files = [
        {
            "filename": path.name,
            "url": f"{FILES_URL}{path.name}",
            "hashes": {"sha256": sha256_hex(path.read_bytes())},
        }
        for path in sorted(directory("FAKE_PYPI_FILES").iterdir())
    ]
    return json.dumps({"name": "ishiban", "files": files})


def curl(args: list[str]) -> int:
    """Serve the index or one file, writing ``%{http_code}`` if asked.

    Returns
    -------
    int
        The selected number.
    """
    url, output = args[-1], pathlib.Path(args[args.index("--output") + 1])
    if url == _INDEX_URL:
        status = _next_status()
        output.write_text(_index_json() if status == "200" else "{}", encoding="utf-8")
        print(status, end="")
        # curl exits non-zero, still writing `000`, when nothing answered.
        return 7 if status == "000" else 0
    source = directory("FAKE_PYPI_FILES") / url.removeprefix(FILES_URL)
    if not source.exists():
        return 22
    shutil.copyfile(source, output)
    return 0
