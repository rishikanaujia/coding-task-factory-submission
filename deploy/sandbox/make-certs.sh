#!/bin/sh
# Make the certificates that let the worker and the sandbox host prove who
# they are to each other (docs/DEPLOYMENT.md).
#
#   deploy/sandbox/make-certs.sh <name the worker will reach the sandbox by> [folder]
#
# Writes into the folder (default ./sandbox-certs):
#
#   ca.pem, ca-key.pem          a private authority. Keep ca-key.pem offline:
#                               whoever holds it can make a certificate the
#                               sandbox will accept.
#   server/                     for the sandbox host's Docker daemon
#   client/                     for the worker (ca.pem, cert.pem, key.pem:
#                               the names the docker command looks for)
#
# The server certificate is good only for the name given, so the worker
# will refuse any other machine that answers. Valid for 825 days; run this
# again before then and replace both sides.
set -eu

if [ "$#" -lt 1 ]; then
	echo "usage: make-certs.sh <sandbox host name> [folder]" >&2
	exit 2
fi
name="$1"
out="${2:-./sandbox-certs}"
days=825

if [ -e "$out/ca-key.pem" ]; then
	echo "$out already holds an authority; refusing to overwrite it" >&2
	exit 1
fi
mkdir -p "$out/server" "$out/client"
umask 077

openssl genrsa -out "$out/ca-key.pem" 4096 2>/dev/null
openssl req -new -x509 -sha256 -days "$days" -key "$out/ca-key.pem" \
	-subj "/CN=task-factory sandbox authority" -out "$out/ca.pem"

# The sandbox's Docker daemon.
openssl genrsa -out "$out/server/server-key.pem" 4096 2>/dev/null
openssl req -new -sha256 -key "$out/server/server-key.pem" -subj "/CN=$name" \
	-out "$out/server.csr"
case "$name" in
*[!0-9.]*) alt="DNS:$name" ;;
*) alt="IP:$name" ;;
esac
printf 'subjectAltName = %s\nextendedKeyUsage = serverAuth\n' "$alt" >"$out/server.ext"
openssl x509 -req -sha256 -days "$days" -in "$out/server.csr" \
	-CA "$out/ca.pem" -CAkey "$out/ca-key.pem" -CAcreateserial \
	-extfile "$out/server.ext" -out "$out/server/server-cert.pem" 2>/dev/null
cp "$out/ca.pem" "$out/server/ca.pem"

# The worker.
openssl genrsa -out "$out/client/key.pem" 4096 2>/dev/null
openssl req -new -sha256 -key "$out/client/key.pem" -subj "/CN=task-factory worker" \
	-out "$out/client.csr"
printf 'extendedKeyUsage = clientAuth\n' >"$out/client.ext"
openssl x509 -req -sha256 -days "$days" -in "$out/client.csr" \
	-CA "$out/ca.pem" -CAkey "$out/ca-key.pem" -CAcreateserial \
	-extfile "$out/client.ext" -out "$out/client/cert.pem" 2>/dev/null
cp "$out/ca.pem" "$out/client/ca.pem"

rm -f "$out/server.csr" "$out/client.csr" "$out/server.ext" "$out/client.ext" "$out/ca.srl"
chmod 0444 "$out/ca.pem" "$out/server/ca.pem" "$out/server/server-cert.pem" \
	"$out/client/ca.pem" "$out/client/cert.pem"

echo "Made certificates for a sandbox reached as: $name"
echo "  $out/server/  goes to the sandbox host"
echo "  $out/client/  goes to the application host (SANDBOX_CERTS_DIR)"
echo "  $out/ca-key.pem  goes somewhere offline"
