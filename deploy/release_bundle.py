"""Create and verify a credential-free PC image bundle for this exact source revision."""

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

if __package__:
    from .image_identity import check_loaded, inspect_archive
    from .verify_image import smoke
else:
    from image_identity import check_loaded, inspect_archive
    from verify_image import smoke

ALLOW = {"image.tar.gz", "compose.pc.yaml", "pc.example.json", "release.json"}


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def revision(value):
    if not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("Expected the full Git commit")
    return "keepwork-cloudops-agent:" + value


def image_id(name):
    return subprocess.check_output(
        ["docker", "image", "inspect", name, "--format", "{{.Id}}"], text=True
    ).strip()


def bundle(root, commit):
    image = revision(commit)
    root.mkdir(exist_ok=True, parents=True)
    if any(root.iterdir()):
        raise ValueError("Use an empty artifact directory")
    for name in ("pc.example.json", "compose.pc.yaml"):
        shutil.copyfile(Path(__file__).with_name(name), root / name)
    with (root / "release.json").open("x", encoding="utf8") as f:
        json.dump(dict(commit=commit, image=image, digest=image_id(image)), f, indent=2)
    with (
        subprocess.Popen(["docker", "image", "save", image], stdout=subprocess.PIPE) as p,
        gzip.open(root / "image.tar.gz", "xb", compresslevel=2) as output,
    ):
        shutil.copyfileobj(p.stdout, output, length=2**20)
        if p.wait() != 0:
            raise RuntimeError("Unable to save image")
    lines = [f"{sha(root / name)}  {name}\n" for name in sorted(ALLOW)]
    (root / "SHA256SUMS").write_bytes("".join(lines).encode())
    print("Built", image, "manifest sha256", sha(root / "SHA256SUMS"))


def verify(root, commit, manifest):
    image = revision(commit)
    expected = ALLOW | {"SHA256SUMS"}
    if {x.name for x in root.iterdir()} != expected or any(
        not x.is_file() or x.is_symlink() for x in root.iterdir()
    ):
        raise ValueError("Unexpected release files")
    if sha(root / "SHA256SUMS") != manifest:
        raise ValueError("Manifest hash mismatch")
    wanted = "".join(f"{sha(root / name)}  {name}\n" for name in sorted(ALLOW))
    if (root / "SHA256SUMS").read_bytes() != wanted.encode():
        raise ValueError("Invalid release checksum")
    info = json.loads((root / "release.json").read_bytes())
    if (
        not isinstance(info, dict)
        or info.keys() != {"commit", "image", "digest"}
        or info["commit"] != commit
        or info["image"] != image
        or not isinstance(info["digest"], str)
        or not re.fullmatch("sha256:[0-9a-f]{64}", info["digest"])
    ):
        raise ValueError("Unexpected artifact identity")
    for name in ("compose.pc.yaml", "pc.example.json"):
        if (root / name).read_text(encoding="utf8") != Path(__file__).with_name(name).read_text(
            encoding="utf8"
        ):
            raise ValueError("Configuration differs from the reviewed source")
    identity = inspect_archive(root / "image.tar.gz", image, commit, info["digest"])
    return {**info, **identity}


def restore(root, commit, manifest):
    info = verify(root, commit, manifest)
    subprocess.run(["docker", "image", "load", "--input", str(root / "image.tar.gz")], check=True)
    [actual] = json.loads(subprocess.check_output(["docker", "image", "inspect", info["image"]]))
    check_loaded(info, actual)
    print(
        "Verified image configuration and", len(info["diff_ids"]), "layers", info["config_digest"]
    )
    smoke(info["image"])
    print("Verified restored image for", commit)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("bundle", "verify", "restore"))
    parser.add_argument("commit")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--manifest")
    args = parser.parse_args()
    if args.action == "bundle":
        bundle(args.directory, args.commit)
    elif args.action == "verify":
        verify(args.directory, args.commit, args.manifest)
    else:
        restore(args.directory, args.commit, args.manifest)
