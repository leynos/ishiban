"""The ``gh`` stand-in for the release workflow tests.

It serves the release view, upload, download, attestation verification and
asset deletion operations the checked-in workflow uses, against directory
state the test controls.
"""

import json
import os
import pathlib
import shutil
import sys
import typing as typ

from tests.release_asset_provenance import sha256_hex
from tests.release_fake_state import directory

_MIN_RELEASE_ARGUMENTS = 2
_MIN_ATTESTATION_ARGUMENTS = 3
_DELETE_ARGUMENTS = 4


def _asset_ids() -> dict[str, int]:
    """Return each current asset's ID, assigning stable, never-reused IDs.

    GitHub keeps a surviving asset's ID and gives a replacement a new one. The
    fake therefore stores a monotonic counter beside the registry and drops
    names whose files are gone, so a filename uploaded after deletion cannot
    inherit the deleted asset's identity.

    Returns
    -------
    dict[str, int]
        The asset ID per current asset name.
    """
    assets = directory("FAKE_GITHUB_ASSETS")
    registry = assets.parent / "github-asset-ids.json"
    recorded = (
        json.loads(registry.read_text(encoding="utf-8")) if registry.exists() else {}
    )
    next_id = int(recorded.pop("_next_id", max(recorded.values(), default=0) + 1))
    current = {path.name for path in assets.iterdir() if path.is_file()}
    recorded = {name: value for name, value in recorded.items() if name in current}
    for name in sorted(current):
        if name not in recorded:
            recorded[name] = next_id
            next_id += 1
    registry.write_text(json.dumps({"_next_id": next_id, **recorded}), encoding="utf-8")
    return recorded


def _forget_asset(name: str) -> None:
    """Drop ``name``'s recorded ID so a later upload receives a fresh one."""
    assets = directory("FAKE_GITHUB_ASSETS")
    registry = assets.parent / "github-asset-ids.json"
    if not registry.exists():
        return
    recorded = json.loads(registry.read_text(encoding="utf-8"))
    recorded.pop(name, None)
    registry.write_text(json.dumps(recorded), encoding="utf-8")


def _assets_json() -> str:
    """Render the release's assets as ``gh release view --json assets`` does.

    Returns
    -------
    str
        The JSON asset listing, including IDs, sizes, states and digests.
    """
    overrides = typ.cast(
        "dict[str, str]",
        json.loads(os.environ.get("FAKE_GITHUB_DIGEST_OVERRIDES", "{}")),
    )
    incomplete = set(os.environ.get("FAKE_GITHUB_INCOMPLETE", "").split(","))
    repository = os.environ.get("GITHUB_REPOSITORY", "leynos/ishiban")
    ids = _asset_ids()
    assets = [
        {
            # `gh release view` reports the GraphQL node ID in `id`; the REST
            # deletion endpoint needs the numeric ID carried by `apiUrl`.
            "id": f"RA_fake{ids[path.name]}",
            "apiUrl": (
                f"https://api.github.com/repos/{repository}/releases/assets/"
                f"{ids[path.name]}"
            ),
            "name": path.name,
            "size": 0 if path.name in incomplete else path.stat().st_size,
            "state": "open" if path.name in incomplete else "uploaded",
            "digest": None
            if path.name in incomplete
            else f"sha256:{overrides.get(path.name, sha256_hex(path.read_bytes()))}",
        }
        for path in sorted(directory("FAKE_GITHUB_ASSETS").iterdir())
    ]
    return json.dumps({"assets": assets})


def _gh_upload(files: list[str]) -> int:
    """Attach ``files``, refusing any name the release already holds.

    Returns
    -------
    int
        The selected number.
    """
    assets = directory("FAKE_GITHUB_ASSETS")
    if "--clobber" in files:
        print("the fake release refuses --clobber", file=sys.stderr)
        return 1
    for name in files:
        target = assets / pathlib.Path(name).name
        if target.exists():
            print(f"asset {target.name} already exists", file=sys.stderr)
            return 1
        shutil.copyfile(name, target)
    return 0


def _gh_download(args: list[str]) -> int:
    """Copy the asset ``--pattern`` names into ``--dir``.

    Returns
    -------
    int
        The selected number.
    """
    pattern = args[args.index("--pattern") + 1]
    target = pathlib.Path(args[args.index("--dir") + 1])
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(directory("FAKE_GITHUB_ASSETS") / pattern, target / pattern)
    return 0


def _option(args: list[str], name: str) -> str | None:
    """Return the value following one option, if both are present.

    Returns
    -------
    str | None
        The value produced by this helper.
    """
    try:
        position = args.index(name)
    except ValueError:
        return None
    return args[position + 1] if position + 1 < len(args) else None


def _record_for_digest(record: object, digest: str) -> dict[str, object] | None:
    """Return a record for ``digest``, if the decoded value is one.

    Returns
    -------
    dict[str, object] | None
        The mapped values.
    """
    match record:
        case {"sha256": str() as record_digest} if record_digest.lower() == digest:
            # JSON object keys are strings, though a pattern cannot express that.
            return typ.cast("dict[str, object]", record)
        case _:
            return None


def _attestations_for_digest(
    records_path: pathlib.Path, digest: str
) -> list[dict[str, object]]:
    """Read attestation records and keep entries for the asset digest.

    Returns
    -------
    list[dict[str, object]]
        The requested values.
    """
    document: object = json.loads(records_path.read_text(encoding="utf-8"))
    if not isinstance(document, list):
        return []
    matching: list[dict[str, object]] = []
    for value in document:
        record = _record_for_digest(value, digest)
        if record is not None:
            matching.append(record)
    return matching


def _matches_attestation_policy(
    record: dict[str, object],
    args: list[str],
) -> bool:
    """Return whether a record satisfies each requested identity constraint.

    The repository, signer workflow and source ref are always compared, so a
    verifier call that omits one cannot match a record that carries it. The
    source digest and predicate type are compared only when the verifier asks
    for them: ``draft-release`` relies on the omission of ``--source-digest``
    to keep an interrupted attempt for the same tag eligible.

    Returns
    -------
    bool
        Whether the record satisfies every constraint the call supplied.
    """
    if record.get("repository") != _option(args, "--repo"):
        return False
    if record.get("signer_workflow") != _option(args, "--signer-workflow"):
        return False
    if record.get("source_ref") != _option(args, "--source-ref"):
        return False
    for option, field in (
        ("--source-digest", "source_digest"),
        ("--predicate-type", "predicate_type"),
    ):
        requested = _option(args, option)
        if requested is not None and record.get(field) != requested:
            return False
    return (
        "--deny-self-hosted-runners" not in args or record.get("self_hosted") is False
    )


def _attestations_for_policy(
    records: list[dict[str, object]], args: list[str]
) -> list[dict[str, object]]:
    """Keep digest matches that satisfy the verifier's identity options.

    Returns
    -------
    list[dict[str, object]]
        The requested values.
    """
    return [record for record in records if _matches_attestation_policy(record, args)]


def _verification_output(records: list[dict[str, object]]) -> str:
    """Render matching records in the fake verifier's JSON output shape.

    Returns
    -------
    str
        The resolved string.
    """
    result = [
        {
            "verificationResult": {
                "statement": {
                    "subject": [
                        {
                            "name": record.get("subject_name"),
                            "digest": {"sha256": record["sha256"]},
                        }
                    ]
                }
            }
        }
        for record in records
    ]
    return json.dumps(result)


def _gh_attestation_verify(args: list[str]) -> int:
    """Verify fake digest records against the workflow's identity policy.

    Returns
    -------
    int
        The selected number.
    """
    if failure := os.environ.get("FAKE_ATTEST_FAIL"):
        print(failure, file=sys.stderr)
        return 1

    counter = pathlib.Path(os.environ["FAKE_CALLS"]).with_suffix(".attestation-count")
    attempt = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    counter.write_text(str(attempt + 1), encoding="utf-8")
    fail_count = int(os.environ.get("FAKE_ATTEST_FAIL_COUNT", "0"))
    if attempt < fail_count:
        print(f"controlled verifier failure on attempt {attempt + 1}", file=sys.stderr)
        return 1

    asset = pathlib.Path(args[2])
    digest = sha256_hex(asset.read_bytes())
    records_path = pathlib.Path(os.environ["FAKE_ATTESTATIONS"])
    digest_matches = _attestations_for_digest(records_path, digest)
    if not digest_matches:
        print(f"No attestations found for sha256 {digest}", file=sys.stderr)
        return 1

    verified = _attestations_for_policy(digest_matches, args)
    if not verified:
        print("No attestations satisfy the verification policy", file=sys.stderr)
        return 1

    print(_verification_output(verified))
    return 0


def _gh_api(args: list[str]) -> int:
    """Serve only the asset deletion the release workflow uses.

    Returns
    -------
    int
        Zero when the asset was removed, otherwise a failure status.
    """
    if args[:3] != ["api", "--method", "DELETE"] or len(args) != _DELETE_ARGUMENTS:
        return _unsupported_gh_operation(args)
    endpoint = args[3]
    marker = "/releases/assets/"
    if marker not in endpoint:
        return _unsupported_gh_operation(args)
    asset_id = int(endpoint.rsplit(marker, 1)[1])
    names = {identifier: name for name, identifier in _asset_ids().items()}
    name = names.get(asset_id)
    if name is None:
        print(f"no release asset with id {asset_id}", file=sys.stderr)
        return 1
    path = directory("FAKE_GITHUB_ASSETS") / name
    if not path.is_file():
        print(f"no release asset with id {asset_id}", file=sys.stderr)
        return 1
    path.unlink()
    _forget_asset(name)
    return 0


def _gh_release(args: list[str]) -> int:
    """Serve the supported release subcommands.

    Returns
    -------
    int
        The selected number.
    """
    command = args[1]
    if command == "view":
        print(_assets_json())
        return 0
    if command == "upload":
        return _gh_upload(args[3:])
    if command == "download":
        return _gh_download(args)
    if command in {"create", "edit"}:
        return 0
    return _unsupported_gh_operation(args[:2])


def _unsupported_gh_operation(args: list[str]) -> int:
    """Reject an operation the checked-in release workflow does not use.

    Returns
    -------
    int
        The selected number.
    """
    operation = " ".join(args)
    print(f"unsupported fake gh operation: {operation}", file=sys.stderr)
    return 2


def gh(args: list[str]) -> int:
    """Serve only the GitHub CLI operations the release workflow uses.

    Returns
    -------
    int
        The selected number.
    """
    if args == ["--version"]:
        print(f"gh version {os.environ.get('FAKE_GH_VERSION', '2.102.0')} (fake)")
        return 0
    if args and args[0] == "api":
        return _gh_api(args)
    if (
        args[:2] == ["attestation", "verify"]
        and len(args) >= _MIN_ATTESTATION_ARGUMENTS
    ):
        return _gh_attestation_verify(args)
    if len(args) < _MIN_RELEASE_ARGUMENTS or args[0] != "release":
        return _unsupported_gh_operation(args)
    return _gh_release(args)
