#!/usr/bin/env sh
set -eu

git config core.hooksPath .githooks

echo "hooks installed (.githooks); run pre-commit install only if you do not use core.hooksPath"
