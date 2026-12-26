#!/usr/bin/env bash
# Installs or updates the Sangam SIP gateway on the VM. Run as root on the VM
# (deploy-sip-trunk.ps1 copies the bundle and runs this over gcloud compute ssh):
#
#   sudo bash bootstrap.sh /tmp/sipgw-bundle.tgz <secret-prefix>
#
# The bundle holds backend/call_engine/{__init__.py,sip/} and this folder.
# Secrets never touch the disk image or the bundle: fetch-secrets.sh reads them
# from Secret Manager with the VM's service account at every service start.
set -euo pipefail

BUNDLE="${1:?usage: bootstrap.sh <bundle.tgz> <secret-prefix>}"
PREFIX="${2:-sangam-}"
ROOT=/opt/sangam

if ! id sipgw >/dev/null 2>&1; then
  useradd --system --home-dir "$ROOT" --shell /usr/sbin/nologin sipgw
fi

export DEBIAN_FRONTEND=noninteractive
if ! command -v python3 >/dev/null || ! python3 -c 'import venv, ensurepip' 2>/dev/null; then
  apt-get update -y
  apt-get install -y python3 python3-venv
fi

mkdir -p "$ROOT"
STAGE="$(mktemp -d)"
tar -xzf "$BUNDLE" -C "$STAGE"
rm -rf "$ROOT/backend"
mv "$STAGE/backend" "$ROOT/backend"
install -m 0644 "$STAGE/deploy/sip-trunk/requirements.txt" "$ROOT/requirements.txt"
install -m 0644 "$STAGE/deploy/sip-trunk/sangam-sipgw.service" /etc/systemd/system/sangam-sipgw.service
# gateway.env is written by the deploy script (no secrets in it); keep an
# existing one if this run did not bring a new one.
if [ -f "$STAGE/gateway.env" ]; then install -m 0644 "$STAGE/gateway.env" "$ROOT/gateway.env"; fi
rm -rf "$STAGE"

[ -d "$ROOT/venv" ] || python3 -m venv "$ROOT/venv"
"$ROOT/venv/bin/pip" install --quiet --upgrade pip
"$ROOT/venv/bin/pip" install --quiet -r "$ROOT/requirements.txt"

cat > "$ROOT/fetch-secrets.sh" <<FETCH
#!/usr/bin/env bash
# Writes $ROOT/secrets.env (0600, sipgw) from Secret Manager. Started by systemd.
set -euo pipefail
umask 077
tmp="\$(mktemp)"
printf 'SIP_GATEWAY_SECRET=%s\n' "\$(gcloud secrets versions access latest --secret=${PREFIX}sip-gateway-secret --quiet)" > "\$tmp"
if gcloud secrets describe ${PREFIX}sip-trunk-password --quiet >/dev/null 2>&1; then
  printf 'SIPGW_PASSWORD=%s\n' "\$(gcloud secrets versions access latest --secret=${PREFIX}sip-trunk-password --quiet)" >> "\$tmp"
fi
chown sipgw:sipgw "\$tmp"
mv "\$tmp" $ROOT/secrets.env
FETCH
chmod 0750 "$ROOT/fetch-secrets.sh"
chown -R root:sipgw "$ROOT"
chmod 0640 "$ROOT/gateway.env" 2>/dev/null || true

systemctl daemon-reload
systemctl enable sangam-sipgw.service
systemctl restart sangam-sipgw.service
sleep 3
systemctl --no-pager --lines=5 status sangam-sipgw.service || true
curl -fsS "http://127.0.0.1:$(. "$ROOT/gateway.env"; echo "${SIPGW_CONTROL_PORT:-8088}")/health" && echo
