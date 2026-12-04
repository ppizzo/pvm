#!/bin/sh
set -eu
IMAGE=${IMAGE:-pvm:2}
NAME=${NAME:-pvm}
GID=$(getent group dialout | cut -d: -f3)
docker rm -f "$NAME" >/dev/null 2>&1 || true
exec docker run -d --name "$NAME" --restart unless-stopped \
  -p 82:8000 \
  -v /data/pvm:/data \
  -v /dev:/dev \
  --device-cgroup-rule='c 166:* rmw' \
  --device-cgroup-rule='c 188:* rmw' \
  --group-add "$GID" \
  --user 1000:1000 \
  -e PVM_CONFIG=/data/pvm.toml \
  --log-opt max-size=10m --log-opt max-file=3 \
  "$IMAGE"
