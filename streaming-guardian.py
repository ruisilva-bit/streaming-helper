#!/usr/bin/env python3
"""Read-only health audit for the local streaming stack."""
import collections
import datetime as dt
import json
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, unquote
from urllib.request import Request, urlopen

ROOT = Path('/srv/media/requests')
STATE = Path('/var/lib/streaming-guardian')
KEY = Path('/etc/streaming-guardian/jellyfin.key')
TORR = 'http://127.0.0.1:8090'
JELLY = 'http://127.0.0.1:8096'
NOW = time.time()
SERVICES = ['jellyfin', 'torrserver', 'radarr', 'sonarr', 'prowlarr',
            'bazarr', 'seerr', 'streaming-bridge.timer', 'strm-sync.timer']
VIDEO = {'.mp4', '.mkv', '.avi', '.mov', '.m4v', '.webm', '.ts', '.mpg', '.m2ts'}


def log(msg):
    print(msg, flush=True)


def request(url, headers=None, payload=None):
    headers = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers['Content-Type'] = 'application/json'
    with urlopen(Request(url, data=data, headers=headers), timeout=12) as res:
        return json.load(res)


def arr(app, endpoint):
    cfg = ET.parse(f'/var/lib/{app}/config.xml').getroot()
    port = int(cfg.findtext('Port'))
    base = (cfg.findtext('UrlBase') or '').strip('/')
    url = f'http://127.0.0.1:{port}' + ('/' + base if base else '')
    return request(url + '/api/v3/' + endpoint,
                   {'X-Api-Key': cfg.findtext('ApiKey')})


def attempt(label, func):
    try:
        return func()
    except Exception as e:
        log(f'ERRO API {label}: {type(e).__name__}')
        return None


def read_torrents():
    result = request(TORR + '/torrents', payload={'action': 'list'})
    if result is None:
        result = []
    if not isinstance(result, list):
        raise ValueError('Invalid torrent list')
    return {str(t.get('hash', '')).lower(): t for t in result}


def jelly_paths():
    if not KEY.is_file():
        log('JELLYFIN: chave nao configurada; verificacao indisponivel')
        return None
    key = KEY.read_text().strip()
    if not key or not re.fullmatch(r'[A-Za-z0-9_-]+', key):
        raise ValueError('Invalid key')
    headers = {'Authorization': f'MediaBrowser Token="{key}"'}
    paths = set()
    start = 0
    while True:
        query = urlencode({'Recursive': 'true', 'Fields': 'Path',
                           'IncludeItemTypes': 'Movie,Episode', 'StartIndex': start,
                           'Limit': 200, 'EnableImages': 'false'})
        page = request(JELLY + '/Items?' + query, headers)
        items = page['Items']
        paths.update(str(Path(i['Path']).resolve()) for i in items if i.get('Path'))
        start += len(items)
        if not items or start >= page.get('TotalRecordCount', start + 1):
            return paths


def file_path(folder, record):
    raw = record.get('path') or record.get('relativePath')
    if not raw:
        return None
    p = Path(raw)
    return str((p if p.is_absolute() else Path(folder) / p).resolve())


def aired(ep):
    try:
        date = dt.datetime.fromisoformat(ep['airDateUtc'].replace('Z', '+00:00'))
        return date.timestamp() <= NOW
    except (KeyError, TypeError, ValueError):
        return False


def arr_inventory():
    expected = []
    imported = set()
    movies = attempt('radarr/movie', lambda: arr('radarr', 'movie'))
    complete = movies is not None
    if movies is not None:
        for m in movies:
            if not m.get('monitored') and not m.get('hasFile'):
                continue
            label = f"{m['title']} ({m.get('year', '?')})"
            record = m.get('movieFile') or {}
            if m.get('hasFile') and not record:
                files = attempt('radarr/moviefile', lambda: arr('radarr', f"moviefile?movieId={m['id']}"))
                record = files[0] if files and len(files) == 1 else {}
                if files is None:
                    complete = False
            path = file_path(m['path'], record) if m.get('hasFile') else None
            if path:
                imported.add(path)
            expected.append(('radarr', label, path, bool(m.get('hasFile'))))
    shows = attempt('sonarr/series', lambda: arr('sonarr', 'series'))
    complete = complete and shows is not None
    for s in shows or []:
        sid = s['id']
        episodes = attempt(f'sonarr/episode {sid}', lambda: arr('sonarr', f'episode?seriesId={sid}'))
        files = attempt(f'sonarr/episodefile {sid}', lambda: arr('sonarr', f'episodefile?seriesId={sid}'))
        if episodes is None or files is None:
            complete = False
            continue
        by_id = {f['id']: f for f in files}
        for ep in episodes:
            has = bool(ep.get('hasFile'))
            wanted = s.get('monitored') and ep.get('monitored') and aired(ep)
            if not has and not wanted:
                continue
            label = f"{s['title']} S{ep['seasonNumber']:02d}E{ep['episodeNumber']:02d}"
            path = file_path(s['path'], by_id.get(ep.get('episodeFileId'), {})) if has else None
            if path:
                imported.add(path)
            expected.append(('sonarr', label, path, has))
    return expected, imported, complete


def inspect_strm(path, torrents):
    if path.is_symlink() or not path.resolve().is_relative_to(ROOT.resolve()):
        return 'STRM_INSEGURO', None
    with path.open(encoding='utf-8-sig') as f:
        url = f.read(8193).strip()
    if len(url) > 8192 or len(url.splitlines()) != 1:
        return 'STRM_INVALIDO', None
    u = urlsplit(url)
    if u.scheme != 'http' or u.netloc != '127.0.0.1:8090' or not u.path.startswith('/stream/') or u.fragment:
        return 'STRM_INVALIDO', None
    q = parse_qs(u.query, keep_blank_values=True)
    hashes, indexes = q.get('link', []), q.get('index', [])
    if len(hashes) != 1 or len(indexes) != 1 or not re.fullmatch(r'[a-fA-F0-9]{40}', hashes[0]) or not indexes[0].isdigit():
        return 'STRM_INVALIDO', None
    if torrents is None:
        return 'TORRSERVER_DESCONHECIDO', None
    t = torrents.get(hashes[0].lower())
    if t is None:
        return 'TORRENT_AUSENTE', None
    cat = 'radarr' if path.relative_to(ROOT).parts[0] == 'movies' else 'sonarr'
    if str(t.get('category') or '').lower() != cat:
        return 'CATEGORIA_DIVERGENTE', None
    try:
        data = t.get('data') or {}
        if isinstance(data, str):
            data = json.loads(data)
        files = data.get('TorrServer', {}).get('Files', [])
        if not files:
            return 'METADADOS_PENDENTES', None
        matches = [f for f in files if int(f['id']) == int(indexes[0])]
        if len(matches) != 1:
            return 'INDICE_INVALIDO', None
        f = matches[0]
        name = Path(f['path']).name
        if Path(name).suffix.lower() not in VIDEO or int(f['length']) <= 0:
            return 'VIDEO_INVALIDO', None
        if unquote(u.path[len('/stream/'):]) != name:
            return 'NOME_DIVERGENTE', None
    except (ValueError, KeyError, TypeError, AttributeError):
        return 'METADADOS_INVALIDOS', None
    return 'METADADOS_OK', url


def probe(url):
    try:
        result = subprocess.run(['/usr/bin/ffprobe', '-v', 'error', '-rw_timeout', '10000000',
                                 '-analyzeduration', '5000000', '-probesize', '10000000',
                                 '-show_entries', 'stream=codec_type', '-of', 'json', url],
                                capture_output=True, text=True, timeout=45)
        if result.returncode:
            return 'FFPROBE_FALHOU'
        types = {s.get('codec_type') for s in json.loads(result.stdout).get('streams', [])}
        return 'AUDIO_VIDEO_OK' if {'audio', 'video'} <= types else 'AUDIO_VIDEO_NAO_CONFIRMADO'
    except subprocess.TimeoutExpired:
        return 'FFPROBE_TIMEOUT'
    except (OSError, ValueError):
        return 'FFPROBE_ERRO'


def load_cache():
    try:
        data = json.loads((STATE / 'probes.json').read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_json(name, data):
    p = STATE / (name + '.tmp')
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    os.replace(p, STATE / name)


def main():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    service_status = {}
    for svc in SERVICES:
        p = subprocess.run(['systemctl', 'is-active', svc], capture_output=True, text=True, timeout=5)
        service_status[svc] = p.stdout.strip() or 'unknown'
        log(f'SERVICO {svc}: {service_status[svc]}')
    torrents = attempt('TorrServer', read_torrents)
    jelly = attempt('Jellyfin', jelly_paths)
    expected, imported, inventory_complete = arr_inventory()
    cache = load_cache()
    records = {}
    candidates = set()
    for folder in ('movies', 'tv'):
        for p in sorted((ROOT / folder).rglob('*.strm')):
            try:
                status, url = inspect_strm(p, torrents)
            except (OSError, ValueError):
                status, url = 'STRM_ILEGIVEL', None
            path = str(p.resolve())
            records[path] = {'metadata': status, 'url': url,
                             'arr': 'OK' if path in imported else ('NAO_IMPORTADO' if inventory_complete else 'DESCONHECIDO'),
                             'jellyfin': 'DESCONHECIDO' if jelly is None else ('OK' if path in jelly else 'NAO_INDEXADO')}
            if url:
                candidates.add(url)
    cache = {u: c for u, c in cache.items() if u in candidates and isinstance(c, dict)}
    due = [u for u in candidates if NOW - cache.get(u, {}).get('time', 0) >=
           (86400 if cache.get(u, {}).get('result') == 'AUDIO_VIDEO_OK' else 1800)]
    if due:
        url = min(due, key=lambda u: (cache.get(u, {}).get('time', 0), u))
        result = probe(url)
        cache[url] = {'time': time.time(), 'result': result}
        log(f'FFPROBE: {result}')
    save_json('probes.json', cache)
    for path, record in records.items():
        url = record.pop('url')
        check = cache.get(url, {})
        record['probe'] = check.get('result', 'NAO_TESTADO') if url else 'NAO_APLICAVEL'
        record['probe_time'] = check.get('time') if url else None
        record['status'] = ('VALIDADO' if record['metadata'] == 'METADADOS_OK' and record['arr'] == 'OK'
                            and record['jellyfin'] == 'OK' and record['probe'] == 'AUDIO_VIDEO_OK'
                            and time.time() - (record['probe_time'] or 0) < 86400 else 'POR_CONFIRMAR')
        log(f"STRM {record['status']}: {path} | {record['metadata']} | ARR={record['arr']} | JELLYFIN={record['jellyfin']} | PROBE={record['probe']}")
    wanted = []
    for app, label, path, has in expected:
        if not has:
            status = 'SEM_FICHEIRO'
        elif not path or not Path(path).is_file():
            status = 'FICHEIRO_AUSENTE_OU_DESCONHECIDO'
        elif path in records:
            status = records[path]['status']
        else:
            status = 'FORA_DO_AUDIT_STRM'
        wanted.append({'app': app, 'title': label, 'path': path, 'status': status})
    totals = dict(collections.Counter(w['status'] for w in wanted))
    failures = [str(p) for app in ('radarr', 'sonarr') for p in (Path('/srv/blackhole') / app / 'failed').glob('*') if p.is_file()]
    log(f'RESUMO: {json.dumps(totals, ensure_ascii=False)}')
    log(f'FALHAS HISTORICAS: {len(failures)}')
    save_json('report.json', {'time': dt.datetime.now(dt.timezone.utc).isoformat(), 'services': service_status,
                              'inventory_complete': inventory_complete, 'jellyfin_checked': jelly is not None,
                              'totals': totals, 'strm': records, 'inventory': wanted, 'historical_failures': failures})


if __name__ == '__main__':
    main()
