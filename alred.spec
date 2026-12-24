from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_submodules,
    copy_metadata,
)


datas = collect_data_files("alred")
datas += collect_data_files("ntc_templates")
datas += copy_metadata("ntc_templates")
datas += copy_metadata("textfsm")
datas += [("pyproject.toml", ".")]
datas += [("LICENSE", "."), ("THIRD_PARTY_LICENSES.txt", ".")]
standard_linux = Path("/opt/compression/lib/libbz2.so.1").is_file()
if standard_linux:
    datas.append(("packaging/linux/NATIVE_LICENSES.txt", "."))
    datas.append(("packaging/linux/RUNTIME_NOTICES.txt", "."))
hiddenimports = collect_submodules("netmiko")
hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("ijson.backends")
hiddenimports += collect_submodules("Cryptodome")


a = Analysis(
    ["alred.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["readline"] if standard_linux else [],
    noarchive=False,
    optimize=0,
)
# Capture only when building the release candidate in an isolated directory.
import os
import runpy

if evidence := os.environ.get("ALRED_RELEASE_EVIDENCE"):
    inventory = runpy.run_path("scripts/release_sbom.py")
    inventory["write"](Path(evidence) / "python.json", inventory["python_inventory"](a))

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="alred",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
