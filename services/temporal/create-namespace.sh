#!/bin/sh
# Create the "default" namespace once the server answers. Does nothing if it exists.
set -eu

tries=0
until temporal operator cluster health --address "$TEMPORAL_ADDRESS"; do
  tries=$((tries + 1))
  [ "$tries" -lt 30 ] || { echo "Temporal did not become healthy" >&2; exit 1; }
  sleep 2
done

tries=0
until temporal operator namespace describe -n default --address "$TEMPORAL_ADDRESS" >/dev/null 2>&1 ||
      temporal operator namespace create -n default --address "$TEMPORAL_ADDRESS"; do
  tries=$((tries + 1))
  [ "$tries" -lt 15 ] || { echo "could not create the default namespace" >&2; exit 1; }
  sleep 2
done
