#!/usr/bin/env bash
# Interactively bump the manifest version, commit, tag and push.
# The pushed tag triggers .github/workflows/release.yml.
set -euo pipefail

manifest=custom_components/maro_community/manifest.json
current=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$manifest")
branch=$(git branch --show-current)

if [ "$branch" != "main" ]; then
  echo "Releases are made from main, but you are on '$branch'." >&2
  exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Working tree has uncommitted changes. Commit or stash them first." >&2
  exit 1
fi

git fetch --quiet origin main
if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then
  echo "Local main differs from origin/main. Pull or push first." >&2
  exit 1
fi

base=${current%%-*}
IFS=. read -r major minor patch <<<"$base"
next_patch=$((patch + 1))
# A pre-release (X.Y.Z-beta.N) means X.Y.Z is still unreleased, so "patch" finalizes it.
[[ "$current" == *-* ]] && next_patch=$patch
echo "Current version: $current (latest tag: $(git describe --tags --abbrev=0 2>/dev/null || echo none))"
echo "  1) patch -> $major.$minor.$next_patch"
echo "  2) minor -> $major.$((minor + 1)).0"
echo "  3) major -> $((major + 1)).0.0"
echo "  4) custom"
read -rp "Choose [1-4]: " choice
case "$choice" in
  1) new="$major.$minor.$next_patch" ;;
  2) new="$major.$((minor + 1)).0" ;;
  3) new="$((major + 1)).0.0" ;;
  4) read -rp "Version (without v): " new ;;
  *) echo "Invalid choice." >&2; exit 1 ;;
esac

if ! [[ "$new" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.[0-9]+)?$ ]]; then
  echo "'$new' is not a valid X.Y.Z or X.Y.Z-(alpha|beta|rc).N version." >&2
  exit 1
fi

if [[ "$new" != *-* ]]; then
  echo "Publish as a pre-release first?"
  echo "  1) no, final release"
  echo "  2) beta -> $new-beta.N"
  echo "  3) rc   -> $new-rc.N"
  read -rp "Choose [1-3, default 1]: " pre
  case "${pre:-1}" in
    1) stage= ;;
    2) stage=beta ;;
    3) stage=rc ;;
    *) echo "Invalid choice." >&2; exit 1 ;;
  esac
  if [ -n "$stage" ]; then
    n=1
    while git rev-parse -q --verify "refs/tags/v$new-$stage.$n" >/dev/null; do n=$((n + 1)); done
    new="$new-$stage.$n"
  fi
fi

if git rev-parse -q --verify "refs/tags/v$new" >/dev/null; then
  echo "Tag v$new already exists." >&2
  exit 1
fi

echo
echo "This will set the version to $new, commit it, tag v$new and push both to origin."
read -rp "Continue? [y/N] " confirm
[[ "$confirm" =~ ^[Yy]$ ]] || { echo "Aborted."; exit 1; }

if [ "$new" != "$current" ]; then
  sed -i.bak "s/\"version\": *\"$current\"/\"version\": \"$new\"/" "$manifest"
  rm -f "$manifest.bak"
  git add "$manifest"
  git commit -m "chore: release v$new"
fi
git tag -a "v$new" -m "v$new"
git push origin main "v$new"
kind=release
[[ "$new" == *-* ]] && kind="pre-release"
echo "Pushed v$new. The Release workflow now runs the checks and publishes the $kind."
