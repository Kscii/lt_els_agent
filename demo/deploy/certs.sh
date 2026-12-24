#!/usr/bin/env bash
set -euo pipefail
umask 077
dir=${ELS_STATE:-$PWD/.runtime}/tls
mkdir -p "$dir"
cd "$dir"
if test -s ca.crt; then
    for n in client server; do openssl verify -CAfile ca.crt "$n.crt"; test -s "$n.key"; done
    exit 0
fi
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj /CN=ELS-Lab-CA -days 90 -addext basicConstraints=critical,CA:TRUE -keyout ca.key -out ca.crt
for n in server client; do
    openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=els-$n" -keyout "$n.key" -out "$n.csr"
    echo "extendedKeyUsage=${n}Auth" > "$n.ext"
    if test "$n" = server; then echo "subjectAltName=DNS:localhost,IP:127.0.0.1" >> "$n.ext"; fi
    openssl x509 -req -CA ca.crt -CAkey ca.key -CAcreateserial -in "$n.csr" -extfile "$n.ext" -days 60 -out "$n.crt"
    rm "$n.ext" "$n.csr"
done
