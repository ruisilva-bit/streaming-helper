#!/bin/bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
if [[ $(id -u) != 0 ]]; then echo 'Executar como root.' >&2; exit 1; fi
command -v ffprobe >/dev/null
python3 -m py_compile streaming-guardian.py
install -d -m 0755 /opt/streaming-guardian
install -d -m 0700 /etc/streaming-guardian /var/lib/streaming-guardian
install -m 0644 streaming-guardian.py /opt/streaming-guardian/guardian.py
cat > /etc/systemd/system/streaming-guardian.service <<'UNIT'
[Unit]
Description=Streaming Guardian - read-only health audit
After=network.target torrserver.service

[Service]
Type=oneshot
User=root
ExecStart=/usr/bin/python3 /opt/streaming-guardian/guardian.py
StateDirectory=streaming-guardian
StateDirectoryMode=0700
UMask=0077
Nice=10
CPUQuota=50%
MemoryMax=384M
TimeoutStartSec=240
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
UNIT
cat > /etc/systemd/system/streaming-guardian.timer <<'UNIT'
[Unit]
Description=Periodic Streaming Guardian audit

[Timer]
OnBootSec=2min
OnUnitInactiveSec=5min
AccuracySec=15s

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
echo 'Instalado. Configura a chave Jellyfin e testa o servico antes de ativar o timer.'
