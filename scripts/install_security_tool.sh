#!/usr/bin/env bash
# Linux x86_64. Install one reviewed release into the specified directory.
set -euo pipefail
tool=${1:?expected osv-scanner or gitleaks}
dest=${2:?expected destination directory}
mkdir -p -- "$dest"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
case "$tool" in
  osv-scanner)
    url=https://github.com/google/osv-scanner/releases/download/v2.7.1/osv-scanner_linux_amd64
    digest=fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8 ;;
  gitleaks)
    url=https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz
    digest=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
  *) exit 2 ;;
esac
curl --fail --silent --show-error --location --proto '=https' "$url" -o "$tmp/download"
(cd "$tmp" && echo "$digest  download" | sha256sum --check --status)
if [[ $tool == gitleaks ]]; then
  tar -xOzf "$tmp/download" gitleaks > "$tmp/program"
else
  mv "$tmp/download" "$tmp/program"
fi
install -m 0755 "$tmp/program" "$dest/$tool"
