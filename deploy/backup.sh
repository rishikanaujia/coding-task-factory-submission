#!/bin/sh
# The backup service of docker-compose.prod.yml: a dump of the whole
# database once a day into /backups, keeping the newest BACKUP_KEEP_DAYS
# days (docs/DEPLOYMENT.md).
#
# What is NOT here, on purpose: ENCRYPTION_KEYS. A backup that held them
# would be a copy of every stored credential in the clear. Keep the keys
# somewhere else.
#
# A dump is written under another name and renamed when it is whole, so a
# file matching task-factory-*.dump is always a complete backup. A backup
# that fails leaves no such file, says so, and is tried again in fifteen
# minutes; `task-factory-admin check-deployment` reports backups that have
# stopped.
set -u

KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
case "$KEEP_DAYS" in
'' | *[!0-9]*)
	echo "backup: BACKUP_KEEP_DAYS must be a whole number of days" >&2
	exit 1
	;;
esac
if [ "$KEEP_DAYS" -lt 1 ]; then
	echo "backup: BACKUP_KEEP_DAYS must be at least 1" >&2
	exit 1
fi

while true; do
	stamp="$(date -u +%Y%m%d-%H%M%S)"
	target="/backups/task-factory-$stamp.dump"
	if pg_dump --format=custom --file="$target.partial" && mv "$target.partial" "$target"; then
		echo "backup: wrote $target"
		# Older than KEEP_DAYS days. Only this service's own files.
		find /backups -maxdepth 1 -name 'task-factory-*.dump' -mtime "+$KEEP_DAYS" -print -delete
		sleep 86400
	else
		echo "backup: FAILED; trying again in 15 minutes" >&2
		rm -f "$target.partial"
		sleep 900
	fi
done
