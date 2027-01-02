#!/usr/bin/env sh
set -eu

branch=${1:-$(git symbolic-ref --quiet --short HEAD 2>/dev/null || true)}

if [ -z "$branch" ]; then
  exit 0
fi

case "$branch" in
  main|master|staging|develop|HEAD)
    exit 0
    ;;
esac

# <type>/<ISSUE-ID>-<short-description> (issue id keeps canonical form, e.g. PROJ-123)
if printf '%s\n' "$branch" | grep -Eq '^(feat|fix|refactor|perf|docs|test|chore|ci|hotfix)/[A-Za-z][A-Za-z0-9]*-[0-9]+(-[a-z0-9]+)*$'; then
  exit 0
fi

# release/<version>
if printf '%s\n' "$branch" | grep -Eq '^release/[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$'; then
  exit 0
fi

echo "invalid branch name: $branch" >&2
echo "expected: <type>/<ISSUE-ID>-<short-description> (e.g. feat/PROJ-123-user-auth)" >&2
echo "         or release/<version> (e.g. release/1.4.0)" >&2
echo "allowed types: feat|fix|refactor|perf|docs|test|chore|ci|hotfix" >&2
exit 1
