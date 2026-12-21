#!/usr/bin/env bash
set -eu
cd "${COORD_STUDIO:?}"
case "${1:-tick}" in
  tick) set -- tick --apply ;;
  status|report|digest|ledger|compare) ;;
  *) exit 2 ;;
esac
exec "${COORD_PYTHON:?}" -E -s -B -m app.lia.coord "$@" --dir "${ALETHE_QUEUE_DIR:?}" \
  --policy "${COORD_POLICY:?}" --gate-allowlist "${COORD_GATES:?}" </dev/null
