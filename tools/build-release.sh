#!/usr/bin/env bash
# Builds the release files for one version from the committed repo, with no private files in them.
#   tools/build-release.sh <version> <out-dir>
# <version> is like 1.2.0 or v1.2.0. It writes, into <out-dir> (new or empty):
#   hermes-ops-<version>.tar.gz         one folder, hermes-ops-<version>/, holding the public export and a VERSION file
#   hermes-ops-<version>.tar.gz.sha256  the checksum, in the format `sha256sum -c` reads
#   install.sh                          the installer, so a download needs no unpacking first
# They hold only what is committed (git archive HEAD): no history, untracked file or working-tree change. In a repo with
# private instances the files come from tools/export-public.sh --strict, so a private string stops the build instead of
# being dropped quietly. The public repo has no export tool: there the tree is the release, and a private instance or a
# deny-list in it stops the build. Nothing is uploaded: CI (.github/workflows/release.yml) or the owner publishes.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
usage() { sed -n '2,3p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }

[ $# -eq 2 ] || usage
version="${1#v}"; out="$2"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$ ]] || { echo "version must look like 1.2.0 or v1.2.0" >&2; exit 2; }
if [ -e "$out" ] && { [ ! -d "$out" ] || [ -n "$(ls -A "$out")" ]; }; then
  echo "$out exists and is not an empty folder" >&2; exit 2
fi
mkdir -p "$out"
out="$(cd "$out" && pwd -P)"

name="hermes-ops-$version"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT

repo="$(git -C "$here" rev-parse --show-toplevel)"
if git -C "$repo" cat-file -e HEAD:tools/export-public.sh 2>/dev/null; then
  "$here/export-public.sh" "$scratch/$name" --strict --message "Release $version" > "$scratch/report" \
    || { cat "$scratch/report" >&2; exit 1; }
  rm -rf "$scratch/$name/.git"
else
  git -C "$repo" ls-tree -r HEAD > "$scratch/tree"
  git -C "$repo" ls-tree -r -z --name-only HEAD | tr '\0' '\n' > "$scratch/paths"
  grep -E '(^instances?/|(^|/)deny-list\.txt$)' "$scratch/paths" > "$scratch/instances" || true
  if grep -vqE '^instances/(ci/|example\.env$|example\.hetzner\.tfvars$)' "$scratch/instances"; then
    echo "HEAD holds a private instance and no tools/export-public.sh: nothing can vouch for this tree" >&2; exit 1
  fi
  if grep -q '^120000 ' "$scratch/tree"; then echo "the tree holds a symlink, which install.sh refuses" >&2; exit 1; fi
  mkdir "$scratch/$name"
  git -C "$repo" archive HEAD | tar -x -C "$scratch/$name"
fi
printf '%s\n' "$version" > "$scratch/$name/VERSION"
for needed in install.sh setup README.md generic/bootstrap/bootstrap-all.sh; do
  [ -f "$scratch/$name/$needed" ] || { echo "the export has no $needed: the release would not install" >&2; exit 1; }
done

COPYFILE_DISABLE=1 tar -C "$scratch" -cf - "$name" | gzip -n > "$out/$name.tar.gz"
if command -v sha256sum >/dev/null; then sum="$(sha256sum "$out/$name.tar.gz")"; else sum="$(shasum -a 256 "$out/$name.tar.gz")"; fi
printf '%s  %s\n' "${sum%% *}" "$name.tar.gz" > "$out/$name.tar.gz.sha256"
cp "$scratch/$name/install.sh" "$out/install.sh"

echo "Release $version in $out"
echo "  $name.tar.gz ($(wc -c < "$out/$name.tar.gz" | tr -d ' ') bytes, $(tar -tzf "$out/$name.tar.gz" | grep -vc '/$') files)"
echo "  $name.tar.gz.sha256 (${sum%% *})"
echo "  install.sh (the same file as inside the tarball)"
echo "  nothing was uploaded"
