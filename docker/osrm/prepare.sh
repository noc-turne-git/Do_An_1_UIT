#!/bin/sh
set -eu
profile="$1"
fingerprint="$( (sha256sum /source/vietnam.osm.pbf "$profile" /scripts/prepare.sh; osrm-extract --version) | sha256sum | cut -d ' ' -f 1)"
if [ -f /data/ready.sha256 ] && [ "$(cat /data/ready.sha256)" = "$fingerprint" ] && [ -f /data/vietnam.osrm.mldgr ]; then
  echo "Graph already prepared for $profile"
  exit 0
fi
if [ -f /data/ready.sha256 ]; then
  echo "The source/profile changed. Stop the routing services and use a fresh data volume before rebuilding." >&2
  exit 1
fi
cp /source/vietnam.osm.pbf /data/vietnam.osm.pbf
osrm-extract -p "$profile" /data/vietnam.osm.pbf
osrm-partition /data/vietnam.osrm
osrm-customize /data/vietnam.osrm
printf '%s\n' "$fingerprint" > /data/ready.sha256
echo "Ready: $profile (full Vietnam)"
