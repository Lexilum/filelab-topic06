#!/usr/bin/env bash
set -euo pipefail
export SYSTEMD_COLORS=0

if [[ $(id -u) != 0 ]]; then
    echo "Run inside the teaching VM as root." >&2
    exit 1
fi

date -u '+%Y-%m-%dT%H:%M:%SZ'
id
cat /etc/os-release
printf '\nRuntime\n'
/opt/filelab/.venv/bin/python -VV
/opt/filelab/.venv/bin/python -c 'import sqlite3, png; print("SQLite", sqlite3.sqlite_version); print("PyPNG", png.__version__)'
nginx -v 2>&1

printf '\nCode and deployed configuration\n'
cd /opt/filelab
sha256sum --check CODE-SHA256.txt
cmp deploy/filelab-api.service /etc/systemd/system/filelab-api.service
cmp deploy/filelab-worker.service /etc/systemd/system/filelab-worker.service
cmp deploy/filelab.nginx /etc/nginx/sites-available/filelab06
stat -c '%U:%G %a %n' /opt/filelab /opt/filelab/public /etc/filelab/filelab.env /var/lib/filelab /var/lib/filelab/jobs.sqlite3
if runuser -u filelab -- test -w /opt/filelab || runuser -u filelab -- test -w /etc/filelab/filelab.env; then
    echo "Unexpected write permission for filelab." >&2
    exit 1
fi
runuser -u filelab -- test -w /var/lib/filelab
printf 'filelab can write its state directory only among the checked paths.\n'

printf '\nServices and sockets\n'
systemctl show filelab-api filelab-worker nginx ssh.socket --no-pager \
    -p Id -p ActiveState -p UnitFileState -p User -p Group -p MainPID -p KillMode
ss -ltnp
sshd -T | grep -E '^(permitrootlogin|pubkeyauthentication) '
printf '\nHTTP health\n'
curl --silent --show-error --fail http://127.0.0.1/api/health
printf '\n'
