# Streaming Helper

Streaming Guardian: read-only local health audit for authorized media libraries using TorrServer, Radarr, Sonarr and Jellyfin. Does not acquire media, replace streams or delete library files.

## Install on Debian/systemd

Review the source, then run `bash -n install-streaming-guardian.sh` and `bash install-streaming-guardian.sh` as root. Requires Python 3 and ffprobe. The installer does not enable the timer.

Create a Jellyfin API key and store it locally in `/etc/streaming-guardian/jellyfin.key` (mode 0600). Never commit credentials.

Run `systemctl start streaming-guardian.service` and inspect `journalctl -u streaming-guardian.service -n 100 --no-pager`. JSON report: `/var/lib/streaming-guardian/report.json`.

Enable periodic audits only after testing: `systemctl enable --now streaming-guardian.timer`.

The audit probes at most one stream per run. Metadata and audio/video detection do not guarantee full playback or future availability. Existing bridge and sync scripts are not modified. Live API compatibility must be verified on the target server.
