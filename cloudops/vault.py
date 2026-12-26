"""Authenticated local credential files. The key mount must be independent of the data mount."""

import base64
import json
import os
import secrets
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FORMAT = "keepwork.cloudops/aes-256-gcm/v1"
MARKER = ".initialized.vault"
LIMIT = 2 * 1024 * 1024


class VaultError(OSError):
    """Never attach provider data, plaintext, file bytes or keys to the exception."""

    def __init__(self):
        super().__init__("Credential storage unavailable. Check the original key and data volumes.")


def _sync_dir(root):
    if os.name == "posix":
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _atomic(path, blob, *, create=False):
    """Only random keys or authenticated ciphertext may reach this writer."""
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(blob)
            stream.flush()
            os.fsync(stream.fileno())
        if create:
            os.link(tmp, path)  # Exclusive, including during concurrent first starts.
        else:
            os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _bytes(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
        raise VaultError
    return path.read_bytes()


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _load_key(role, root, *, can_create):
    configured = os.environ.get("CLOUDOPS_KEY_FILE")
    path = (
        Path(configured)
        if configured is not None
        else (Path(os.environ.get("CLOUDOPS_KEY_DIR", "vault-keys")) / (role + ".key"))
    )
    if path.resolve().is_relative_to(root.resolve()):
        raise VaultError
    if not path.exists() and configured is None and can_create:
        try:
            _atomic(path, AESGCM.generate_key(bit_length=256), create=True)
        except FileExistsError:
            pass
    raw = _bytes(path)
    if len(raw) != 32:
        raise VaultError
    if configured is None and os.name == "posix" and path.stat().st_mode & 0o077:
        raise VaultError
    return raw


class Vault:
    """One service, a fixed allowlist of credential documents and one key.

    Validate the complete old set before replacing any file. The authenticated
    marker is written last so interrupted upgrades can resume, but subsequent
    starts never accept plaintext again. One process owns a writable volume.
    """

    def __init__(self, root, role, validators, *, prepare=None, compare=None, recover=None):
        self.root = Path(root)
        self.role = role
        self.validators = validators
        self.marker = self.root / MARKER
        if (
            role not in ("collector", "console", "agent")
            or self.root.is_symlink()
            or sum(x is not None for x in (prepare, compare, recover)) > 1
        ):
            raise VaultError
        try:
            existing = {}
            for name in validators:
                path = self.root / name
                if path.exists() or path.is_symlink():
                    existing[name] = json.loads(_bytes(path).decode("utf-8-sig"))
            marked = self.marker.exists() or self.marker.is_symlink()
            legacy = {
                name
                for name, data in existing.items()
                if isinstance(data, dict) and not (data.keys() & {"format", "nonce", "ciphertext"})
            }
            if marked and legacy:
                raise VaultError
            if recover is not None and (marked or existing):
                raise VaultError
            for name in legacy:
                self._validate(name, existing[name])
            self._key = _load_key(
                role,
                self.root,
                can_create=(
                    compare is None
                    and recover is None
                    and not marked
                    and len(legacy) == len(existing)
                ),
            )
            if marked:
                self._check_marker()
            documents = dict(existing)
            for name in existing.keys() - legacy:
                value = self._open(name, existing[name])
                self._validate(name, value)
                documents[name] = value
            if prepare is not None:
                self._backup(Path(prepare), documents)
                return
            if compare is not None and self._read("backup", Path(compare)) != documents:
                raise VaultError
            if recover is not None:
                documents = self._read("backup", Path(recover))
                if not isinstance(documents, dict):
                    raise VaultError
                for name, data in documents.items():
                    self._validate(name, data)
                legacy = set(documents)
            for name in sorted(legacy):
                self._write(name, documents[name], create=recover is not None)
                if self._read(name, self.root / name) != documents[name]:
                    raise VaultError
            if not marked:
                self._write(MARKER, {"role": self.role}, create=True)
        except (OSError, ValueError, KeyError, TypeError, RecursionError, InvalidTag):
            raise VaultError from None

    def _validate(self, name, data):
        try:
            self.validators[name](data)
        except Exception:
            raise VaultError from None

    def _aad(self, name):
        return f"{FORMAT}/{self.role}/{name}".encode("ascii")

    def _seal(self, name, value):
        nonce = secrets.token_bytes(12)
        sealed = AESGCM(self._key).encrypt(nonce, _json(value), self._aad(name))
        envelope = {
            "format": FORMAT,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(sealed).decode("ascii"),
        }
        blob = _json(envelope)
        if len(blob) > LIMIT or self._open(name, json.loads(blob)) != value:
            raise VaultError
        return blob

    def _open(self, name, envelope):
        try:
            if (
                not isinstance(envelope, dict)
                or set(envelope) != {"format", "nonce", "ciphertext"}
                or envelope["format"] != FORMAT
            ):
                raise VaultError
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            encrypted = base64.b64decode(envelope["ciphertext"], validate=True)
            if len(nonce) != 12:
                raise VaultError
            return json.loads(AESGCM(self._key).decrypt(nonce, encrypted, self._aad(name)))
        except (TypeError, ValueError, InvalidTag, RecursionError):
            raise VaultError from None

    def _read(self, name, path):
        try:
            return self._open(name, json.loads(_bytes(path)))
        except (ValueError, OSError, RecursionError):
            raise VaultError from None

    def _write(self, name, value, *, create=False):
        _atomic(self.root / name, self._seal(name, value), create=create)

    def _check_marker(self):
        if self._read(MARKER, self.marker) != {"role": self.role}:
            raise VaultError

    def read(self, name):
        if name not in self.validators:
            raise VaultError
        self._check_marker()
        path = self.root / name
        if not path.exists() and not path.is_symlink():
            return None
        value = self._read(name, path)
        self._validate(name, value)
        return value

    def _check_write(self, name):
        if _load_key(self.role, self.root, can_create=False) != self._key:
            raise VaultError
        self.read(name)  # Never overwrite a corrupt or unauthenticated record.

    def write(self, name, value):
        self._check_write(name)
        self._validate(name, value)
        self._write(name, value)

    def delete(self, name):
        self._check_write(name)
        (self.root / name).unlink(missing_ok=True)
        _sync_dir(self.root)

    def _backup(self, path, documents):
        _atomic(path, self._seal("backup", documents), create=True)
        if self._read("backup", path) != documents:
            raise VaultError
