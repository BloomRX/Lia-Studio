#!/usr/bin/env bash
set -eu
cd "${COORD_STUDIO:?}"
exec "${COORD_PYTHON:?}" -E -s -B -m app.lia.coord.legacy "$@" </dev/null
