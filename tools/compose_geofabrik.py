"""Select finished catchments; never fetch OSM or alter the active map."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re


def read(path):
    return json.loads(path.read_text())


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verified(root, masks, keys, rules=(), *, survey_only=False):
    plan = read(masks / 'plan.json')
    if not keys or len(set(keys)) != len(keys):
        raise ValueError('Укажите уникальные ID бассейнов')
    if set(keys) - set(plan['ids']):
        raise ValueError(f'Нет в действующем плане: {sorted(set(keys) - set(plan["ids"]))}')
    plan_hash = sha(masks / 'plan.json')
    mask_hashes = {k: sha(masks / f'{k}.geojson') for k in keys}
    receipts = []
    for path in sorted(root.glob('*/inputs.json')):
        folder = path.parent
        if folder.is_symlink() or not re.fullmatch(r'[a-f0-9]{20}', folder.name):
            continue
        receipt = read(path)
        if receipt.get('plan_sha256') != plan_hash or not receipt.get('sources'):
            continue
        stamp = receipt.get('osm', {}).get('timestamp', '')
        try:
            when = dt.datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        except ValueError:
            continue
        if when.utcoffset() != dt.timedelta(0):
            continue
        receipts.append((folder, receipt, when, stamp))

    selected, missing = [], []
    for key in keys:
        choices = []
        for folder, receipt, when, stamp in receipts:
            if receipt.get('masks', {}).get(str(key)) != mask_hashes[key]:
                continue
            parent = folder / 'basins' / str(key)
            done = parent / 'done.json'
            if not done.is_file() or (parent / 'failed.json').exists():
                continue
            entry = read(done)
            version = entry.get('version', '')
            if (entry.get('id') != str(key) or entry.get('empty') is not False
                    or not re.fullmatch(r'run-[0-9]+', version)):
                continue
            # A survey can supply a good basin, but not bypass an applicable lake control.
            if survey_only and not any(r.get('mode') == 'survey' and r['basin'] == key
                                       for r in receipt.get('lake_rules', [])):
                continue
            required = [r for r in (*rules, *receipt.get('lake_rules', [])) if r['basin'] == key]
            checked = {r.get('wikidata') for r in entry.get('lakes', [])
                       if r.get('status') in ('applied', 'connected')}
            if any(r['wikidata'] not in checked for r in required):
                continue
            choices.append((when, int(version[4:]), folder, entry, stamp))
        if not choices:
            missing.append(key)
            continue
        _, _, folder, entry, stamp = max(choices, key=lambda x: (x[0], x[1], x[2].name))
        gpkg = folder / 'basins' / str(key) / entry['version'] / 'candidate.gpkg'
        if not gpkg.is_file() or sha(gpkg) != entry.get('sha256'):
            raise ValueError(f'Бассейн {key}: контрольная сумма последнего готового файла не совпала')
        selected.append((folder, entry, stamp))
    if missing:
        raise ValueError(f'Нет готового результата для бассейнов: {missing}. Сначала запустите --basin для каждого.')
    return selected
