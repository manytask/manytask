#!/usr/bin/env bash
# Generate local-only TLS and S3 credentials. Never use the developer's AWS profile.
set -euo pipefail

if ! command -v openssl >/dev/null; then
    echo "The local S3 archive requires OpenSSL with support for req -addext." >&2
    exit 1
fi

umask 077
dir=.tmp/s3
mkdir -p "$dir/server"

if [[ ! -s "$dir/server/tls.key" ]] || ! openssl x509 -in "$dir/server/tls.crt" -noout -checkend 86400 &>/dev/null; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=s3 \
        -addext "subjectAltName=DNS:s3,DNS:localhost,IP:127.0.0.1" \
        -keyout "$dir/server/tls.key" -out "$dir/server/tls.crt"
fi

if [[ ! -s "$dir/client.env" || ! -s "$dir/server/s3.json" ]]; then
    access=$(openssl rand -hex 10)
    secret=$(openssl rand -hex 32)
    cat > "$dir/client.env" <<ENV
AWS_ACCESS_KEY_ID=$access
AWS_SECRET_ACCESS_KEY=$secret
ENV
    cat > "$dir/server/s3.json" <<JSON
{
  "identities": [{
    "name": "manytask",
    "credentials": [{"accessKey": "$access", "secretKey": "$secret"}],
    "actions": ["Read:manytask-submissions", "Write:manytask-submissions"]
  }]
}
JSON
fi

# SeaweedFS runs as a different UID. Only the server subdirectory is
# mounted there. Its parent on the host remains private to this user.
chmod 700 "$dir"
chmod 755 "$dir/server"
chmod 644 "$dir/server/"{tls.crt,tls.key,s3.json}
