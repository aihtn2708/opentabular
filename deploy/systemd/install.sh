#!/bin/sh
# Install OpenTabular as a systemd service on Debian, Ubuntu, RHEL or similar.
#
#   sudo sh deploy/systemd/install.sh                  # from a checkout of the repository
#   sudo OTAB_SOURCE=opentabular==0.5.0 sh install.sh  # or any pip requirement
#
# Puts the program in /opt/opentabular, the project in /srv/opentabular and the
# settings in /etc/opentabular/opentabular.env. Run again to upgrade; the
# project and the settings are kept.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
source_spec=${OTAB_SOURCE:-$(cd "$here/../.." && pwd)}
extras=${OTAB_EXTRAS:-excel,postgres,mcp}
python=${PYTHON:-python3}

[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)" >&2; exit 1; }
"$python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || { echo "OpenTabular needs Python 3.10 or later ($python is older)" >&2; exit 1; }
"$python" -m venv --help >/dev/null 2>&1 \
  || { echo "install the venv module first, e.g. apt install python3-venv" >&2; exit 1; }

id opentabular >/dev/null 2>&1 || useradd --system --home-dir /srv/opentabular --shell /usr/sbin/nologin opentabular
install -d -o opentabular -g opentabular -m 0750 /srv/opentabular
install -d -m 0755 /etc/opentabular

[ -x /opt/opentabular/bin/pip ] || "$python" -m venv /opt/opentabular
if [ -d "$source_spec" ]; then requirement="${source_spec}[${extras}]"; else requirement="$source_spec"; fi
/opt/opentabular/bin/pip install --quiet --upgrade pip
/opt/opentabular/bin/pip install --quiet --upgrade "$requirement"
if [ ! -e /usr/local/bin/otab ] || [ "$(readlink /usr/local/bin/otab)" = /opt/opentabular/bin/otab ]; then
  ln -sf /opt/opentabular/bin/otab /usr/local/bin/otab
fi

if [ ! -f /etc/opentabular/opentabular.env ]; then
  sed "s|^OTAB_PASSWORD=$|OTAB_PASSWORD=$(head -c 18 /dev/urandom | base64 | tr -d '/+=')|" \
    "$here/opentabular.env.example" > /etc/opentabular/opentabular.env
  chown root:opentabular /etc/opentabular/opentabular.env
  chmod 0640 /etc/opentabular/opentabular.env
  echo "Wrote /etc/opentabular/opentabular.env with a generated password for user 'otab'."
fi

install -m 0644 "$here/opentabular.service" /etc/systemd/system/opentabular.service
systemctl daemon-reload
systemctl enable --now opentabular
systemctl restart opentabular
echo "OpenTabular is running: systemctl status opentabular"
echo "Shared password: grep OTAB_PASSWORD /etc/opentabular/opentabular.env"
echo "Add people:      sudo -u opentabular otab user add <name> --role <role> -p /srv/opentabular"
