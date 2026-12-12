"""Exercise CPython's two compression extensions from the actual Linux archive."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


def check_codecs(directory):
    from importlib.util import module_from_spec, spec_from_file_location

    # Some host Pythons build _bz2 or _lzma into the interpreter. Load the
    # candidate extensions explicitly even on those installations.
    for name in ("_bz2", "_lzma"):
        [path] = directory.glob(name + ".*.so")
        spec = spec_from_file_location(name, path)
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[name] = module

    import bz2
    import lzma
    import _bz2
    import _lzma

    # Generated with the previous glibc 2.17 binary's libbz2 and liblzma.
    legacy_bz2 = bytes.fromhex(
        "425a683931415926535932e3839a000000c180001026041000200021800c01a9"
        "aee2ee48a70a12065c707340"
    )
    legacy_xz = bytes.fromhex(
        "fd377a585a000004e6d6b4460200210116000000742fe5a3010005616c726564"
        "0a000000f3696406eb7c77f500011e06c12fa41d1fb6f37d010000000004595a"
    )
    loaded = {
        line.split(maxsplit=5)[5].strip()
        for line in Path("/proc/self/maps").read_text().splitlines()
        if len(line.split(maxsplit=5)) == 6
    }
    for ext, library, codec, old in (
        (_bz2, "libbz2.so.1", bz2, legacy_bz2),
        (_lzma, "liblzma.so.5", lzma, legacy_xz),
    ):
        if (
            Path(ext.__file__).parent != directory
            or str(directory / library) not in loaded
        ):
            raise ValueError("unexpected library path: " + library)
        if codec.decompress(old) != b"alred\n":
            raise ValueError("incompatible archive: " + library)
        for data in (b"", bytes(range(256)) * 1024):
            if codec.decompress(codec.compress(data)) != data:
                raise ValueError("round trip failed: " + library)


def smoke(binary):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(binary))
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        members = ["libbz2.so.1", "liblzma.so.5"]
        for prefix in ("_bz2.", "_lzma."):
            [name] = [
                n
                for n in archive.toc
                if Path(n).name.startswith(prefix) and n.endswith(".so")
            ]
            members.append(name)
        for name in members:
            (directory / Path(name).name).write_bytes(archive.extract(name))
        # A fresh dynamic loader and interpreter must pick up the extracted
        # libraries before Python imports either extension.
        env = os.environ.copy()
        env["PYTHONPATH"] = temp
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            filter(None, (temp, env.get("LD_LIBRARY_PATH")))
        )
        subprocess.run(
            [sys.executable, "-S", str(Path(__file__).resolve()), "--unpacked", temp],
            cwd=temp,
            env=env,
            check=True,
        )
    print("Packaged bzip2 and XZ: legacy decode and round trips passed.")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--unpacked"]:
        check_codecs(Path(sys.argv[2]))
    else:
        smoke(Path(sys.argv[1]))
