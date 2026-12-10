#!/usr/bin/env python3
"""Check and rerank a local South Ural extract using verified reference points."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import shutil
import sys
import tempfile

import water_print_pipeline


def meets(point, target):
    return math.dist(point, target) < 1e-8


def split_headwater(coords, distance):
    """Split at the same powers of two used by the rank core."""
    start = 0.0
    threshold = 2000.0
    total = 0.0
    piece = [coords[0]]
    rank = 1
    for a, b in zip(coords, coords[1:]):
        length = distance(a, b)
        end = total + length
        while total < threshold <= end:
            t = (threshold - total) / length
            point = b if t == 1 else tuple(x + (y - x) * t for x, y in zip(a, b))
            piece.append(point)
            yield piece, rank, threshold - start, threshold / 1000
            piece = [point]
            start = threshold
            threshold *= 2
            rank += 1
        if b != piece[-1]:
            piece.append(b)
        total = end
    if len(piece) > 1:
        yield piece, rank, total - start, total / 1000


def run(source, catalog, output):
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(prefix='river-reference-') as scratch:
        code = water_print_pipeline.extract_code(Path(scratch))
        sys.path.insert(0, str(code))
        try:
            from gpkg_io import Writer
            from rank_core import calculate
            from water_geometry import distance, parts
        finally:
            sys.path.pop(0)
        with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            layers = dict(db.execute('SELECT table_name,srs_id FROM gpkg_geometry_columns'))
            if any(layers.get(name) != 4326 for name in ('waterways', 'ranked_baseline')):
                raise ValueError('Ожидаются слои waterways и ranked_baseline в EPSG:4326')
            records = db.execute('SELECT * FROM ranked_baseline ORDER BY fid').fetchall()
            by_way = defaultdict(list)
            for record in records:
                if record['river_index'] is not None:
                    by_way[record['osm_id']].append(record)
            edges = [(r['fid'],r['node_from'],r['node_to'],r['length_m'])
                     for r in records if r['river_index'] is not None]
            in_degree = Counter(edge[2] for edge in edges)
            out_degree = Counter(edge[1] for edge in edges)
            aliases = {}
            headwaters = set()
            transitions = []
            for river in catalog['rivers']:
                for check in river['checks']:
                    way, point = check['osm_way_id'], check['coordinates']
                    starts, ends = [], []
                    for row in by_way[way]:
                        for line in parts(row['geom']):
                            if meets(line[0], point):
                                starts.append(row)
                            if meets(line[-1], point):
                                ends.append(row)
                    if len(starts) != 1:
                        raise ValueError(f'{way}: неоднозначное начало у {point}')
                    downstream, = starts
                    node = downstream['node_from']
                    if check['kind'] == 'confirmed_continuation':
                        if len(ends) != 1:
                            raise ValueError(f'{way}: неоднозначное продолжение у {point}')
                        upstream, = ends
                        upstream_node = upstream['node_to']
                        if (not upstream['basin_id'] or not downstream['basin_id']
                            or upstream['basin_id'] == downstream['basin_id']
                            or upstream_node == node or node in aliases
                            or in_degree[node] or out_degree[upstream_node]):
                            raise ValueError(f'{way}: переход не прошёл проверку связности')
                        aliases[node] = upstream_node
                        transitions.append((river['name'],upstream['fid'],downstream['fid']))
                    elif check['kind'] == 'mapped_headwater':
                        originals = db.execute('SELECT geom FROM waterways WHERE osm_id=?',(way,))
                        original_starts = sum(meets(p[0],point) for (blob,) in originals for p in parts(blob))
                        if in_degree[node] or original_starts != 1 or downstream['braid_id'] is not None:
                            raise ValueError(f'{way}: контрольная точка не прошла проверку истока')
                        headwaters.add(downstream['fid'])
                    else:
                        raise ValueError(f'{way}: неизвестная проверка {check["kind"]}')
        graph = [(f,aliases.get(u,u),aliases.get(v,v),length) for f,u,v,length in edges]
        metric, _, ranks, braids, _, flags, _ = calculate(graph)
        if catalog.get("experimental"):
            _, _, _, _, _, before_flags, _ = calculate(edges)
            tainted = [fid for fid, flag in flags.items()
                       if flag != "normal" and before_flags.get(fid) != flag]
            if tainted:
                raise ValueError(f'Пробная связность создала новые признаки циклов: {len(tainted)}')
        for name, a, b in transitions:
            if ranks[b] < ranks[a] or metric[b] < metric[a]:
                raise ValueError(f'{name}: ранг или накопление снизились на переходе')
            print(f'{name}: {ranks[a]} → {ranks[b]}, {metric[a]/1000:.1f} → {metric[b]/1000:.1f} км')
        result = Path(scratch) / 'pilot.gpkg'
        writer = Writer(result)
        layer = 'ranked_pilot'
        writer.layer(layer, [('baseline_fid','INTEGER'),('osm_id','TEXT'),('name','TEXT'),
                             ('waterway','TEXT'),('basin_id','TEXT'),('baseline_rank','INTEGER'),
                             ('river_index','INTEGER'),('upstream_unique_km','REAL'),('length_m','REAL')])
        for record in records:
            fid = record['fid']
            lines = parts(record['geom'])
            if fid in headwaters:
                if len(lines) != 1 or flags[fid] != 'normal' or fid in braids or fid in {b for _,_,b in transitions}:
                    raise ValueError(f'{fid}: исток изменился в пересчитанной сети')
                segments = list(split_headwater(lines[0],distance))
                if not math.isclose(sum(row[2] for row in segments),record['length_m'],abs_tol=1):
                    raise ValueError(f'{fid}: геометрия истока обрезана')
                print(f"{record['name']}: ранги", [step[1] for step in segments])
            else:
                segments = [(p,ranks.get(fid),sum(distance(a,b) for a,b in zip(p,p[1:])),
                             metric[fid]/1000 if fid in metric else None) for p in lines]
            for coords, rank, length, upstream in segments:
                writer.put(layer,coords,[fid,record['osm_id'],record['name'],record['waterway'],
                           record['basin_id'],record['river_index'],rank,upstream,length])
        writer.close()
        # Exclusive destination prevents overwriting an earlier pilot.
        with result.open('rb') as src, output.open('xb') as dst:
            try:
                shutil.copyfileobj(src,dst)
            except BaseException:
                dst.close()
                output.unlink()
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--catalog',type=Path,default=Path(__file__).with_name('data-reference')/'south-ural-rivers.json')
    args = parser.parse_args()
    run(args.source,json.loads(args.catalog.read_text(encoding='utf-8')),args.output)


if __name__ == '__main__':
    main()

