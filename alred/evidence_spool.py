"""Private disk-backed byte mapping for bounded aggregate package creation."""

from collections.abc import MutableMapping
import hashlib
from pathlib import Path


class EvidenceSpool(MutableMapping):
    def __init__(self, root, *, check=lambda: None):
        self.root = Path(root)
        self.paths = {}
        self.check = check

    def __getitem__(self, key):
        self.check()
        return self.paths[key].read_bytes()

    def __setitem__(self, key, value):
        if not isinstance(value, bytes):
            raise TypeError("Evidence members must be bytes")
        path = self.root / hashlib.sha256(key.encode()).hexdigest()
        with path.open("wb") as stream:
            path.chmod(0o600)
            for offset in range(0, len(value), 1024**2):
                self.check()
                stream.write(value[offset : offset + 1024**2])
        self.paths[key] = path

    def __delitem__(self, key):
        self.paths.pop(key).unlink()

    def __iter__(self):
        return iter(self.paths)

    def __len__(self):
        return len(self.paths)

    def store_stream(self, key, stream, size):
        """Copy exactly the declared member size without aggregate RAM use."""
        path = self.root / hashlib.sha256(key.encode()).hexdigest()
        remaining = size
        try:
            with path.open("xb") as output:
                path.chmod(0o600)
                while remaining:
                    self.check()
                    chunk = stream.read(min(1024**2, remaining))
                    if not chunk:
                        raise ValueError("Truncated evidence archive member")
                    output.write(chunk)
                    remaining -= len(chunk)
            self.paths[key] = path
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def copy_file(self, key, destination):
        """Materialize a verified member without loading it into memory again."""
        import os

        with self.paths[key].open("rb") as source:
            fd = os.open(
                destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(fd, "wb") as target:
                while block := source.read(1024**2):
                    self.check()
                    target.write(block)
                target.flush()
                os.fsync(target.fileno())
