"""Rehearse asset selection for every build, write only for a verified mainline tag."""

import argparse
import os
import re
import subprocess
from pathlib import Path

if __package__:
    from . import release_bundle as bundle
else:
    import release_bundle as bundle

REPO = "oyx319/keepwork-cloudops-agent"


def plan(tag, commit, root, manifest):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("Expected vMAJOR.MINOR.PATCH")
    bundle.verify(root, commit, manifest)
    files = [str(root / name) for name in sorted(bundle.ALLOW | {"SHA256SUMS"})]
    return [
        "gh",
        "release",
        "create",
        tag,
        *files,
        "--repo",
        REPO,
        "--verify-tag",
        "--generate-notes",
        "--title",
        "CloudOps " + tag,
    ]


def publish(tag, commit, root, manifest):
    expected = {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/tags/" + tag,
        "GITHUB_SHA": commit,
    }
    if any(os.environ.get(k) != v for k, v in expected.items()):
        raise ValueError("A release requires a matching tag push in the source repository")
    command = plan(tag, commit, root, manifest)
    local = subprocess.check_output(
        ["git", "rev-parse", "refs/tags/" + tag + "^{commit}"], text=True
    ).strip()
    if local != commit:
        raise ValueError("Tag does not match the verified commit")
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, "refs/remotes/origin/main"], check=True
    )
    subprocess.run(command, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["preview", "publish"])
    parser.add_argument("tag")
    parser.add_argument("commit")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--manifest", required=True)
    args = parser.parse_args()
    inputs = (args.tag, args.commit, args.directory, args.manifest)
    if args.action == "preview":
        command = plan(*inputs)
        print(
            "Rehearsal only. No tag or Release created. Selected assets:",
            ", ".join(command[4 : command.index("--repo")]),
        )
    else:
        publish(*inputs)
