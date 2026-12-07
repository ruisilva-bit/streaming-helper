#!/bin/bash
set -euo pipefail
[[ $(id -u) == 0 ]] || { echo "Executar como root" >&2; exit 1; }
for b in /usr/bin/ffmpeg /usr/bin/ffprobe /usr/bin/timeout; do
    [[ -x "$b" ]] || { echo "Binario em falta: $b" >&2; exit 1; }
done
install -d -o root -g root -m 0755 /opt/bazarr-stream-guard/bin /etc/systemd/system/bazarr.service.d
tmp=$(mktemp /opt/bazarr-stream-guard/bin/.wrapper.XXXXXX)
trap 'rm -f "$tmp"' EXIT
cat > "$tmp" <<'WRAPPER'
#!/bin/bash
set -euo pipefail
case "${0##*/}" in
    ffmpeg) binary=/usr/bin/ffmpeg; limit=600 ;;
    ffprobe) binary=/usr/bin/ffprobe; limit=90 ;;
    *) exit 64 ;;
esac
for arg in "$@"; do
    case "$arg" in
        http://127.0.0.1:8090/stream/*)
            exec /usr/bin/timeout --kill-after=5s "${limit}s" "$binary" -rw_timeout 30000000 "$@"
            ;;
    esac
done
exec "$binary" "$@"
WRAPPER
bash -n "$tmp"
chmod 0755 "$tmp"
mv -f "$tmp" /opt/bazarr-stream-guard/bin/stream-wrapper
ln -sfn stream-wrapper /opt/bazarr-stream-guard/bin/ffmpeg
ln -sfn stream-wrapper /opt/bazarr-stream-guard/bin/ffprobe
cat > /etc/systemd/system/bazarr.service.d/90-stream-timeouts.conf <<'UNIT'
[Service]
Environment="PATH=/opt/bazarr-stream-guard/bin:/opt/bazarr/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
KillMode=control-group
UNIT
systemctl daemon-reload
echo "Protecao instalada. Reiniciar Bazarr separadamente."
