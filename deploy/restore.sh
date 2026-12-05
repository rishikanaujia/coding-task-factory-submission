#!/bin/sh
# Restore a backup into the production stack (docs/DEPLOYMENT.md).
#
#   deploy/restore.sh /path/to/task-factory-20261129-020000.dump
#
# Everything that writes to the database is stopped first, the database is
# replaced by the backup, and the product is started again; the API then
# runs any migrations the backup is behind on.
#
# This REPLACES everything in the database. It asks before doing so.
# ENCRYPTION_KEYS must be the keys the backup was made under, or its tasks
# come back and its stored credentials and model keys cannot be opened.
set -eu

if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
	echo "usage: deploy/restore.sh <backup file>" >&2
	exit 2
fi
backup="$1"
# COMPOSE can name the command, for a stack started under another project
# name or settings file.
compose="${COMPOSE:-docker compose -f docker-compose.prod.yml}"

printf 'Replace the whole database with %s? Type "restore" to go on: ' "$backup"
read -r answer
if [ "$answer" != "restore" ]; then
	echo "Nothing was changed."
	exit 1
fi

$compose stop proxy frontend api worker beat backup
# An empty database to restore into: a restore over existing tables would
# mix the two.
$compose exec -T postgres dropdb --username task_factory --if-exists --force task_factory
$compose exec -T postgres createdb --username task_factory task_factory
$compose exec -T postgres pg_restore --username task_factory --dbname task_factory --no-owner --exit-on-error <"$backup"
$compose up -d --wait
echo "Restored. Sign in and check; then run: $compose exec api task-factory-admin check-deployment"
