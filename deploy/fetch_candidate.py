"""Download a reviewed GitHub Actions candidate and verify it before local use.

Requires authenticated gh read access. Does not run Docker, update a deployment,
install an automation or send local data to the workflow.
"""

import argparse
import json
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path

if __package__:
    from . import release_bundle as bundle
else:
    import release_bundle as bundle

REPO = "oyx319/keepwork-cloudops-agent"
ACTIONS = f"repos/{REPO}/actions"
LIMIT = 512 * 1024 * 1024


def gh(*args, output=subprocess.PIPE):
    # Signed redirect URLs and provider errors must not end up in local logs.
    result = subprocess.run(["gh", *args], stdout=output, stderr=subprocess.PIPE, timeout=300)
    if result.returncode:
        raise RuntimeError(
            "Cannot read this run. Check GitHub CLI access, connectivity and artifact retention."
        )
    return result.stdout


def metadata(run, artifacts, commit, number):
    image = bundle.revision(commit)
    if (
        run.get("head_sha") != commit
        or run.get("id") != number
        or run.get("name") != "CloudOps release"
        or run.get("path") != ".github/workflows/release.yml"
        or run.get("head_branch") not in {"main", "ci/cloudops-validation"}
        or run.get("event") != "push"
        or run.get("conclusion") != "success"
        or (run.get("head_repository") or {}).get("full_name") != REPO
        or (run.get("repository") or {}).get("full_name") != REPO
    ):
        raise ValueError("Only a successful CloudOps branch push for the exact commit is accepted")
    name = f"cloudops-linux-amd64-{commit}-{run['run_attempt']}"
    found = [
        a for a in artifacts["artifacts"] if a.get("name") == name and a.get("expired") is False
    ]
    if len(found) != 1:
        raise ValueError("Missing, expired or ambiguous candidate")
    artifact = found[0]
    if (
        type(artifact.get("id")) is not int
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", artifact.get("digest") or "")
        or not 0 < artifact.get("size_in_bytes", 0) <= LIMIT
    ):
        raise ValueError("Bad candidate metadata")
    return image, artifact


def manifest_hash(logs, image):
    matches = set(
        re.findall(re.escape("Built " + image + " manifest sha256 ") + r"([a-f0-9]{64})\b", logs)
    )
    if len(matches) != 1:
        raise ValueError("Expected exactly one matching manifest hash in the build log")
    return matches.pop()


def unpack(archive, root, artifact, commit, manifest):
    if (
        archive.stat().st_size != artifact["size_in_bytes"]
        or "sha256:" + bundle.sha(archive) != artifact["digest"]
    ):
        raise ValueError("GitHub artifact digest or size mismatch")
    expected = bundle.ALLOW | {"SHA256SUMS"}
    with zipfile.ZipFile(archive) as z:
        if (
            sorted(z.namelist()) != sorted(expected)
            or sum(i.file_size for i in z.infolist()) > LIMIT
            or any(
                i.flag_bits & 1
                or stat.S_ISLNK(i.external_attr >> 16)
                or i.is_dir()
                or (i.filename != "image.tar.gz" and i.file_size > 128 * 1024)
                for i in z.infolist()
            )
        ):
            raise ValueError("Unexpected archive layout")
        root.mkdir()
        for name in sorted(expected):
            with z.open(name) as src, (root / name).open("xb") as dest:
                shutil.copyfileobj(src, dest)
    return bundle.verify(root, commit, manifest)


def fetch(number, commit, dest):
    if number <= 0 or dest.exists():
        raise ValueError("Use a run ID and a new directory")
    bundle.revision(commit)
    base = f"{ACTIONS}/runs/{number}"
    run = json.loads(gh("api", base))
    image, artifact = metadata(run, json.loads(gh("api", base + "/artifacts")), commit, number)
    logs = gh(
        "run", "view", str(number), "--repo", REPO, "--attempt", str(run["run_attempt"]), "--log"
    ).decode("utf8", errors="replace")
    manifest = manifest_hash(logs, image)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        tmp = Path(temp)
        archive = tmp / "artifact.zip"
        with archive.open("xb") as f:
            gh("api", f"{ACTIONS}/artifacts/{artifact['id']}/zip", output=f)
        result = unpack(archive, tmp / "bundle", artifact, commit, manifest)
        (tmp / "bundle").rename(dest)
    print(f"Verified run {number}, artifact {artifact['id']}, image {result['image']}")
    print("Manifest SHA256", manifest)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=int)
    parser.add_argument("commit")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    fetch(args.run, args.commit, args.directory)
