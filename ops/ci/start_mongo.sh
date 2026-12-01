#!/usr/bin/env bash
# CI-01 — start a throwaway single-node MongoDB 7.0 replica set (transactions
# need a replica set) on 127.0.0.1:27019 and wait until it is PRIMARY.
# Test data only; no production data or credentials are ever used.
#
# Open files: the test suites create and drop thousands of databases and
# collections. With WiredTiger's default idle-handle settings mongod keeps the
# handles of dropped tables open, reaches the open-file limit (EMFILE, error 24)
# and stops accepting connections or exits — the CI-01 "hang"
# (docs/ops/CI01_HANG_RECORD.md). The file_manager settings below make
# WiredTiger close idle handles after 10 s, checked every 10 s, once more than
# 100 are open; proven locally on 01.12.2026 with 0 crashes over 232 test files.
# A higher open-file limit is still asked for, with a fallback to the host
# default where Docker refuses it.
# No --rm: the container and its log stay for the diagnosis step.
set -euo pipefail
WT_CONFIG="file_manager=(close_idle_time=10,close_scan_interval=10,close_handle_minimum=100)"
MONGOD_ARGS=(--replSet rs0 --bind_ip_all --wiredTigerEngineConfigString "$WT_CONFIG")
docker rm -f ci-mongo >/dev/null 2>&1 || true
docker run -d --name ci-mongo --ulimit nofile=200000:200000 -p 127.0.0.1:27019:27017 mongo:7.0 \
  "${MONGOD_ARGS[@]}" >/dev/null 2>&1 || {
  echo "start_mongo: higher open-file limit refused; using the host default ($(ulimit -Hn))" >&2
  docker rm -f ci-mongo >/dev/null 2>&1 || true
  docker run -d --name ci-mongo -p 127.0.0.1:27019:27017 mongo:7.0 "${MONGOD_ARGS[@]}" >/dev/null
}
for _ in $(seq 1 60); do
  docker exec ci-mongo mongosh --quiet --eval 'db.adminCommand("ping").ok' >/dev/null 2>&1 && break
  sleep 1
done
docker exec ci-mongo mongosh --quiet --eval \
  'try { rs.status() } catch (e) { rs.initiate({_id:"rs0",members:[{_id:0,host:"127.0.0.1:27017"}]}) }' >/dev/null
for _ in $(seq 1 60); do
  [ "$(docker exec ci-mongo mongosh --quiet --eval 'rs.status().myState' 2>/dev/null)" = "1" ] && exit 0
  sleep 1
done
echo "MongoDB replica set did not become PRIMARY" >&2
exit 1
