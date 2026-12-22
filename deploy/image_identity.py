"""Validate the OCI graph and compare portable runtime identity across Docker stores.

A containerd store may identify an image by the top-level OCI index. A classic
Docker store can identify that same platform image by its configuration digest.
Validate the graph before loading, then compare configuration, platform, commit
label and every ordered root filesystem diff ID after loading.
"""

import hashlib
import json
import re
import tarfile

MAX_BYTES = 2 * 1024**3
BLOB = re.compile(r"blobs/sha256/([0-9a-f]{64})")
DIGEST = re.compile(r"sha256:([0-9a-f]{64})")


def content_digest(path):
    match = BLOB.fullmatch(path)
    if not match:
        raise ValueError("Unexpected blob reference")
    return "sha256:" + match[1]


def inspect_archive(archive, image, commit, expected_id):
    small = {}
    sizes = {}
    total = 0
    with tarfile.open(archive, mode="r|gz") as tar:
        for entry in tar:
            name = entry.name
            if entry.isdir() and name in ("blobs", "blobs/sha256"):
                continue
            total += entry.size
            if (
                total > MAX_BYTES
                or len(sizes) >= 256
                or not entry.isfile()
                or name in sizes
                or not (
                    BLOB.fullmatch(name)
                    or name in {"index.json", "manifest.json", "oci-layout", "repositories"}
                )
            ):
                raise ValueError("Unexpected image archive layout")
            sizes[name] = entry.size
            with tar.extractfile(entry) as f:
                if entry.size <= 1024**2:
                    small[name] = f.read()
                    digest = hashlib.sha256(small[name]).hexdigest()
                else:
                    h = hashlib.sha256()
                    while chunk := f.read(1024**2):
                        h.update(chunk)
                    digest = h.hexdigest()
            if name.startswith("blobs/") and content_digest(name) != "sha256:" + digest:
                raise ValueError("Image blob checksum mismatch")

    def obj(name):
        if name not in small:
            raise ValueError("Missing image metadata")
        return json.loads(small[name])

    def blob(descriptor):
        match = DIGEST.fullmatch(descriptor["digest"])
        if not match:
            raise ValueError("Invalid image descriptor")
        name = "blobs/sha256/" + match[1]
        if name not in sizes or sizes[name] != descriptor["size"]:
            raise ValueError("Image blob size mismatch")
        return name

    try:
        [target] = obj("manifest.json")
        [top] = obj("index.json")["manifests"]
        tags = target.get("RepoTags")
        if (
            tags != [image]
            or top["annotations"]["io.containerd.image.name"] != "docker.io/library/" + image
        ):
            raise ValueError("Unexpected archive image name")
        if "repositories" in small:
            repo, tag = image.split(":")
            legacy = obj("repositories")
            if set(legacy) != {repo} or set(legacy[repo]) != {tag}:
                raise ValueError("Unexpected legacy tags")
        root = obj(blob(top))
        if "manifests" in root:
            [platform] = [d for d in root["manifests"] if d["platform"].get("os") != "unknown"]
            if (
                platform["platform"]["os"] != "linux"
                or platform["platform"]["architecture"] != "amd64"
            ):
                raise ValueError("Unexpected platform")
            selected = obj(blob(platform))
        else:
            platform, selected = top, root
        config_ref = blob(selected["config"])
        if config_ref != target["Config"] or target["Layers"] != [
            blob(x) for x in selected["layers"]
        ]:
            raise ValueError("Inconsistent OCI and Docker metadata")
        cfg = obj(config_ref)
        ids = {top["digest"], platform["digest"], content_digest(config_ref)}
        layers = cfg["rootfs"]["diff_ids"]
        if (
            expected_id not in ids
            or cfg["os"] != "linux"
            or cfg["architecture"] != "amd64"
            or cfg["config"]["Labels"]["org.opencontainers.image.revision"] != commit
            or not layers
            or len(layers) != len(target["Layers"])
            or not all(DIGEST.fullmatch(x) for x in layers)
        ):
            raise ValueError("Incorrect image revision or layer set")
        return {
            "accepted_ids": sorted(ids),
            "diff_ids": layers,
            "config_digest": content_digest(config_ref),
        }
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError("Invalid image metadata") from e


def check_loaded(record, actual):
    if (
        actual.get("Id") not in record["accepted_ids"]
        or actual.get("Os") != "linux"
        or actual.get("Architecture") != "amd64"
        or (actual.get("RootFS") or {}).get("Layers") != record["diff_ids"]
        or ((actual.get("Config") or {}).get("Labels") or {}).get(
            "org.opencontainers.image.revision"
        )
        != record["commit"]
    ):
        raise ValueError("Loaded image differs from the verified platform image")
