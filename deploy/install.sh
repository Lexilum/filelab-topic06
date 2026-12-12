#!/usr/bin/env bash
set -euo pipefail

if [[ $(id -u) != 0 ]]; then
    echo "Run inside the dedicated Ubuntu VM with sudo." >&2
    exit 1
fi

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$source_dir"
sha256sum --check CODE-SHA256.txt

if [[ -e /opt/filelab && ! -f /opt/filelab/.osbs06 ]]; then
    echo "/opt/filelab already belongs to another installation." >&2
    exit 1
fi
if [[ ! -e /opt/filelab ]] && {
    [[ -e /etc/filelab || -e /var/lib/filelab || -e /etc/nginx/sites-available/filelab06 ]] ||
    systemctl cat filelab-api.service filelab-worker.service >/dev/null 2>&1 ||
    getent passwd filelab >/dev/null
}; then
    echo "Existing FileLab state or account found. Use a clean VM." >&2
    exit 1
fi

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv nginx openssh-server curl sqlite3 unzip
if ! id filelab >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /var/lib/filelab --shell /usr/sbin/nologin filelab
fi

staging=$(mktemp -d /opt/filelab-stage.XXXXXXXX)
trap 'rm -rf -- "$staging"' EXIT
install -d -m 0755 "$staging/public" "$staging/deploy"
install -m 0644 VERSION CODE-SHA256.txt requirements.txt filelab.py processor.py server.py worker.py "$staging/"
install -m 0644 public/{index.html,style.css,app.js} "$staging/public/"
install -m 0644 deploy/{filelab.env,filelab.nginx,filelab-api.service,filelab-worker.service,install.sh} "$staging/deploy/"
install -m 0644 /dev/null "$staging/.osbs06"
python3 -m venv "$staging/.venv"
"$staging/.venv/bin/python" -m pip install --disable-pip-version-check --no-index --find-links "$source_dir/wheelhouse" --require-hashes -r requirements.txt
chmod 0755 "$staging"

if [[ -d /opt/filelab ]]; then
    systemctl stop filelab-api filelab-worker
    backup=$(mktemp -d /opt/filelab-backup.XXXXXXXX)
    mv -T /opt/filelab "$backup/previous"
    echo "Previous release files: $backup/previous"
fi
mv -T "$staging" /opt/filelab
install -d -m 0755 /etc/filelab
install -d -m 0750 -o filelab -g filelab /var/lib/filelab
if [[ ! -e /etc/filelab/filelab.env ]]; then
    install -m 0644 deploy/filelab.env /etc/filelab/filelab.env
fi
install -m 0644 deploy/filelab-api.service deploy/filelab-worker.service /etc/systemd/system/
install -m 0644 deploy/filelab.nginx /etc/nginx/sites-available/filelab06
if [[ $(readlink -f /etc/nginx/sites-enabled/default) == /etc/nginx/sites-available/default ]]; then
    rm /etc/nginx/sites-enabled/default
fi
ln -sfn /etc/nginx/sites-available/filelab06 /etc/nginx/sites-enabled/filelab06
nginx -t
install -d -m 2755 -o root -g systemd-journal /var/log/journal
systemd-tmpfiles --create --prefix /var/log/journal
journalctl --flush
systemctl daemon-reload
systemctl enable --now filelab-api filelab-worker nginx
systemctl reload nginx
if systemctl list-unit-files ssh.socket --no-legend | awk '{print $1}' | grep -Fxq ssh.socket; then
    systemctl enable --now ssh.socket
else
    systemctl enable --now ssh.service
fi
for attempt in {1..20}; do
    if curl --silent --fail http://127.0.0.1/api/health; then
        printf '\n'
        exit 0
    fi
    sleep 1
done
journalctl -u filelab-api -u filelab-worker -n 40 --no-pager
exit 1
