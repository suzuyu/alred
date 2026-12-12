#!/usr/bin/env bash
# Run from a private, freshly staged source directory.
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
variant=${1:-glibc217}
case "$variant" in
  glibc217|glibc228|glibc234) ;;
  *) echo "unknown glibc variant: $variant" >&2; exit 2 ;;
esac
python3 - <<'PY'
import hashlib, json
from pathlib import Path
manifest = json.loads(Path("source-manifest.json").read_text())
expected = set(Path("packaging/public/public-source.txt").read_text().splitlines())
if set(manifest) != expected:
    raise SystemExit("unexpected files in source manifest")
files = {p.as_posix() for p in Path(".").rglob("*") if p.is_symlink() or not p.is_dir()}
if files != set(manifest) | {"source-manifest.json"}:
    raise SystemExit("use a newly staged source tree")
for name, expected in manifest.items():
    path = Path(name)
    if path.resolve() != Path.cwd() / path or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise SystemExit("source manifest mismatch: " + name)
PY
mkdir evidence
(cd frontend && npm ci --ignore-scripts --no-audit --no-fund && npm run check && ALRED_WEB_INVENTORY=../evidence/web.json npm run build)
# Keep npm tools and packages outside the PyInstaller container's mount.
dep_archive=$(mktemp -d ../npm-build-inputs.XXXXXX)
mv frontend/node_modules "$dep_archive/"
image=${ALRED_DOCKER_IMAGE:-alred-release-$variant}
python_bin=${ALRED_DOCKER_PYTHON_BIN:-/opt/python-shared/cp311/bin/python3.11}
build_args=()
if [[ ${ALRED_DOCKER_BUILD_NO_CACHE:-0} == 1 ]]; then build_args+=(--no-cache); fi
docker build "${build_args[@]}" -f "packaging/linux/Dockerfile.$variant" -t "$image" .
image_id=$(docker image inspect --format '{{.Id}}' "$image")
printf '%s\n' "$image_id" > evidence/builder-image.txt
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" -e HOME=/tmp -e ALRED_RELEASE_EVIDENCE=/work/evidence \
  -v "$root:/work" -w /work "$image_id" "$python_bin" \
  -m PyInstaller --noconfirm alred.spec
name=alred-linux-x86_64-$variant
scripts/prepare_release_artifacts.sh dist/alred "$name"
artifact=dist/$name
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
"$artifact" --version | grep -Fx "$(basename "$artifact") $version"
"$artifact" --help >/dev/null
(cd dist && sha256sum --check "$name.sha256")
python3 scripts/release_sbom.py create "$artifact" evidence "$version"
python3 scripts/release_sbom.py verify "$artifact" evidence "$version"
if [[ $variant == glibc217 ]]; then
  docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
    --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$root:/work:ro" -w /tmp "$image_id" \
    "$python_bin" /work/scripts/smoke_native_compression.py "/work/$artifact"
fi
# Smoke-test on the declared minimum glibc as well as on the build host.
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$root:/work:ro" -w /tmp "$image_id" \
  "$python_bin" /work/scripts/smoke_webui.py --command "/work/$artifact"
python3 scripts/smoke_webui.py --command "$root/$artifact"
python3 scripts/audit_release.py "$artifact"
