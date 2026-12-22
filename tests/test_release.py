"""Offline tests for the same chain used to recover GitHub release candidates."""

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy import fetch_candidate as fetch
from deploy import publish
from deploy import release_bundle as bundle
from deploy.image_identity import check_loaded

SHA = "1" * 40
IMAGE = bundle.revision(SHA)
TAG = "v1.0.0"


def as_bytes(obj):
    return json.dumps(obj, sort_keys=True).encode()


def build_fixture(root, index=True, wrong_label=False, wrong_tag=False, corrupt=False):
    root.mkdir()
    blobs = {}

    def blob(data, **meta):
        content = data if isinstance(data, bytes) else as_bytes(data)
        digest = hashlib.sha256(content).hexdigest()
        blobs["blobs/sha256/" + digest] = content
        return {"digest": "sha256:" + digest, "size": len(content), **meta}

    layer = blob(b"isolated fixture")
    diff = [layer["digest"]]
    config = blob(
        {
            "os": "linux",
            "architecture": "amd64",
            "rootfs": {"diff_ids": diff},
            "config": {
                "Labels": {"org.opencontainers.image.revision": "other" if wrong_label else SHA}
            },
        }
    )
    image = blob(
        {"config": config, "layers": [layer]}, platform={"os": "linux", "architecture": "amd64"}
    )
    top = blob({"manifests": [image]}) if index else image
    top["annotations"] = {"io.containerd.image.name": "docker.io/library/" + IMAGE}

    def path(d):
        return "blobs/sha256/" + d["digest"][7:]

    blobs["manifest.json"] = as_bytes(
        [
            {
                "Config": path(config),
                "Layers": [path(layer)],
                "RepoTags": ["unreviewed:latest" if wrong_tag else IMAGE],
            }
        ]
    )
    blobs["index.json"] = as_bytes({"manifests": [top]})
    if corrupt:
        blobs[path(layer)] = b"corrupted content"
    with tarfile.open(root / "image.tar.gz", "w:gz") as t:
        for name, value in blobs.items():
            member = tarfile.TarInfo(name)
            member.size = len(value)
            t.addfile(member, io.BytesIO(value))
    ident = top["digest"] if index else config["digest"]
    (root / "release.json").write_bytes(as_bytes({"image": IMAGE, "digest": ident, "commit": SHA}))
    for name in ["pc.example.json", "compose.pc.yaml"]:
        shutil.copyfile(Path("deploy") / name, root / name)
    (root / "SHA256SUMS").write_bytes(
        "".join(f"{bundle.sha(root / name)}  {name}\n" for name in sorted(bundle.ALLOW)).encode()
    )
    return bundle.sha(root / "SHA256SUMS")


@pytest.mark.parametrize("index", [True, False])
def test_docker_store_identity_includes_config_and_all_layers(tmp_path, index):
    root = tmp_path / "build"
    manifest = build_fixture(root, index)
    info = bundle.verify(root, SHA, manifest)
    record = {
        "Os": "linux",
        "Architecture": "amd64",
        "RootFS": {"Layers": info["diff_ids"]},
        "Config": {"Labels": {"org.opencontainers.image.revision": SHA}},
        "Id": info["config_digest"],
    }
    check_loaded(info, record)
    check_loaded(info, {**record, "Id": info["digest"]})
    for bad in [
        {"Id": "sha256:" + "f" * 64},
        {"Config": {}},
        {"Architecture": "arm64"},
        {"RootFS": {"Layers": []}},
    ]:
        with pytest.raises(ValueError):
            check_loaded(info, {**record, **bad})


@pytest.mark.parametrize("bad", ["corrupt", "wrong_tag", "wrong_label"])
def test_invalid_layer_tag_or_label_never_reaches_docker(tmp_path, bad, monkeypatch):
    root = tmp_path / "build"
    manifest = build_fixture(root, **{bad: True})
    docker = Mock()
    monkeypatch.setattr(subprocess, "run", docker)
    with pytest.raises(ValueError):
        bundle.restore(root, SHA, manifest)
    docker.assert_not_called()


def test_reject_changed_files_and_mismatched_revisions(tmp_path):
    root = tmp_path / "build"
    manifest = build_fixture(root)
    with pytest.raises(ValueError):
        bundle.verify(root, "2" * 40, manifest)
    with pytest.raises(ValueError):
        bundle.verify(root, SHA, "0" * 64)
    (root / "extra").write_text("unexpected")
    with pytest.raises(ValueError):
        bundle.verify(root, SHA, manifest)
    (root / "extra").unlink()
    (root / "pc.example.json").write_text("{}")
    with pytest.raises(ValueError):
        bundle.verify(root, SHA, manifest)


def test_publish_gate_and_preview_share_exact_file_list(tmp_path, monkeypatch):
    root = tmp_path / "build"
    manifest = build_fixture(root)
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: SHA)
    for tag in ["latest", "v1.0", "v1.0.0-alpha", "v1.2.3 x"]:
        with pytest.raises(ValueError):
            publish.plan(tag, SHA, root, manifest)
    command = publish.plan(TAG, SHA, root, manifest)
    assert set(command[4 : command.index("--repo")]) == {str(x) for x in root.iterdir()}
    monkeypatch.setenv("GITHUB_REPOSITORY", publish.REPO)
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    with pytest.raises(ValueError):
        publish.publish(TAG, SHA, root, manifest)
    run.assert_not_called()
    monkeypatch.setenv("GITHUB_REF", "refs/tags/" + TAG)
    run.side_effect = subprocess.CalledProcessError(1, "git")
    with pytest.raises(subprocess.CalledProcessError):
        publish.publish(TAG, SHA, root, manifest)
    assert run.call_count == 1 and run.call_args.args[0][0] == "git"
    run.reset_mock(side_effect=True)
    publish.publish(TAG, SHA, root, manifest)
    assert run.call_args_list[0].args[0] == [
        "git",
        "merge-base",
        "--is-ancestor",
        SHA,
        "refs/remotes/origin/main",
    ]
    assert run.call_args_list[1].args[0] == command and "--verify-tag" in command


def test_fetch_rejects_untrusted_run_or_archive(tmp_path):
    run = {
        "name": "CloudOps release",
        "head_sha": SHA,
        "head_branch": "main",
        "id": 5,
        "event": "push",
        "path": ".github/workflows/release.yml",
        "head_repository": {"full_name": fetch.REPO},
        "repository": {"full_name": fetch.REPO},
        "run_attempt": 1,
        "conclusion": "success",
    }
    root = tmp_path / "build"
    manifest = build_fixture(root)
    archive = tmp_path / "candidate.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for x in root.iterdir():
            z.write(x, x.name)

    def artifact():
        return {
            "id": 2,
            "name": f"cloudops-linux-amd64-{SHA}-1",
            "expired": False,
            "digest": "sha256:" + bundle.sha(archive),
            "size_in_bytes": archive.stat().st_size,
        }

    data = {"artifacts": [artifact()]}
    for change in [
        {"event": "pull_request"},
        {"head_branch": "another"},
        {"head_repository": None},
        {"head_sha": "0" * 40},
        {"conclusion": "failure"},
        {"run_attempt": 2},
    ]:
        with pytest.raises(ValueError):
            fetch.metadata({**run, **change}, data, SHA, 5)
    _, entry = fetch.metadata(run, data, SHA, 5)
    log = f"Built {IMAGE} manifest sha256 {manifest}"
    assert fetch.manifest_hash(log, IMAGE) == manifest
    with pytest.raises(ValueError):
        fetch.manifest_hash(log + "\n" + log.replace(manifest, "c" * 64), IMAGE)
    fetch.unpack(archive, tmp_path / "good", entry, SHA, manifest)
    with zipfile.ZipFile(archive, "a") as z:
        z.writestr("../outside", "unexpected")
    for value in [entry, artifact()]:
        with pytest.raises(ValueError):
            fetch.unpack(archive, tmp_path / "bad", value, SHA, manifest)
    assert not (tmp_path / "outside").exists()


def test_checked_in_workflow_matches_recovery_template():
    actual = Path(".github/workflows/release.yml").read_text(encoding="utf8")
    assert actual == Path("deploy/verify.workflow.yml.example").read_text(encoding="utf8")
