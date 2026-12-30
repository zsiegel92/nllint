#!/bin/sh
set -eu
cd "$(dirname "$0")"

make db-migrate-remote
NLLINT_REVIEWER_REVISION="$(git rev-parse HEAD)" make deploy
