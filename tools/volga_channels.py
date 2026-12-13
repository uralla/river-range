"""Experimental directed channel classification on the complete Volga graph."""

import argparse
import hashlib
import json
import math
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict, deque
from contextlib import closing
from pathlib import Path

from osgeo import ogr
from pilot_chapaevka_fork import ANCHOR, BRANCH, MAIN, first_point, graph
from pilot_volga_forks import countergraph, discover, read_extra

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/pipeline"))
from rank_core import calculate

KEEP = {"волга", "кама", "белая", "инзер"}
COMPLEX = {"complex", "multi_outlet"}
LABEL = {
    "local": "Локальная коса",
    "complex": "Сложная сеть",
    "multi_outlet": "Несколько выходов",
    "review": "Требует проверки",
    "cycle": "Цикл",
    "side": "Боковая протока",
    "tail": "Ниже изменённой группы",
}


def classify(rows):
    groups = defaultdict(list)
    for f, r in rows.items():
        if r[7]:
            groups[r[7]].append(f)
    details = {}
    for group, fs in groups.items():
        starts = Counter(rows[f][0] for f in fs)
        ends = Counter(rows[f][1] for f in fs)
        sources = starts.keys() - ends.keys()
        sinks = ends.keys() - starts.keys()
        names = sorted({rows[f][8].strip().casefold() for f in fs if rows[f][8]})
        length = sum(rows[f][2] for f in fs)
        splits = sum(n > 1 for n in starts.values())
        joins = sum(n > 1 for n in ends.values())
        if any(rows[f][9] == "cycle_component" for f in fs):
            kind = "cycle"
        elif len(sources) == len(sinks) == splits == joins == 1 and len(names) <= 1:
            kind = "local"
        elif (
            length >= 25000
            and len(names) >= 3
            and (
                splits > 1
                or joins > 1
                or len(sources) > 1
                or len(sinks) > 1
                or len(names) >= 10
            )
        ):
            kind = "multi_outlet" if len(sinks) > 1 else "complex"
        else:
            kind = "review"
        details[group] = dict(
            kind=kind,
            segments=len(fs),
            km=round(length / 1000, 3),
            names=names,
            entries=sorted(sources),
            exits=sorted(sinks),
            splits=splits,
            joins=joins,
        )
    return groups, details


def local_pairs(rows, outgoing, incoming, eligible):
    """Preserve simple two-arm islands even inside a large undirected block."""
    for node, choices in outgoing.items():
        if len(choices) != 2 or rows[choices[0]][7] not in eligible:
            continue
        paths = []
        for start in choices:
            path = []
            f = start
            while f not in path and len(path) < 32:
                path.append(f)
                v = rows[f][1]
                if len(incoming[v]) != 1 or len(outgoing.get(v, ())) != 1:
                    break
                f = outgoing[v][0]
            paths.append(path)
        a, b = paths
        end = rows[a[-1]][1]
        fs = a + b
        if (
            end != node
            and end == rows[b[-1]][1]
            and len(incoming[end]) == 2
            and len({rows[f][7] for f in fs}) == 1
            and len({rows[f][8].casefold() for f in fs if rows[f][8]}) <= 1
            and sum(rows[f][2] for f in fs) <= 25000
        ):
            yield fs


def ranks(rows, incoming, groups, eligible, raw, gates, protected, *, allow_growth=False):
    blocked = {(a, b) for a, b, _ in gates}
    outgoing = defaultdict(list)
    for f, r in rows.items():
        outgoing[r[0]].append(f)
    follow = defaultdict(set)
    for a, r in rows.items():
        follow[a].update(b for b in outgoing.get(r[1], ()) if (a, b) not in blocked)
    equal = [fs for g, fs in groups.items() if g not in eligible]
    equal.extend(local_pairs(rows, outgoing, incoming, eligible))
    for fs in equal:
        for b in fs[1:]:
            follow[fs[0]].add(b)
            follow[b].add(fs[0])
    result = raw.copy()
    for f in protected:
        result[f] = rows[f][5]
    queue = deque(rows)
    while queue:
        a = queue.popleft()
        for b in follow[a]:
            if result[b] < result[a]:
                result[b] = result[a]
                queue.append(b)
    if any(len({result[f] for f in fs}) > 1 for fs in equal):
        raise ValueError("Разные ранги на защищённой косе")
    for f, r in rows.items():
        if not 1 <= raw[f] <= result[f] or (not allow_growth and result[f] > r[5]):
            raise ValueError(f"Недопустимый ранг FID {f}")
        for p in incoming.get(r[0], ()):
            if (p, f) not in blocked and result[p] > result[f]:
                raise ValueError(f"Новый сброс {p} → {f}")
    return result


def anchor(path, rows, incoming):
    db = ogr.Open(str(path))
    layer = db.GetLayerByName("osm_segments")
    if layer.GetSpatialRef().GetAuthorityCode(None) != "4326":
        raise ValueError("Нужен EPSG:4326")
    pairs = []
    for f, r in rows.items():
        if str(r[3]) != BRANCH:
            continue
        feat = layer.GetFeature(f)
        if math.dist(first_point(feat.GetGeometryRef()), ANCHOR) < 0.00015:
            for a in incoming.get(r[0], ()):
                if str(rows[a][3]) == MAIN and rows[a][4] >= 14:
                    pairs.append((a, f))
    if len(pairs) != 1:
        raise ValueError(
            f"Нужна повторная проверка развилки Старой Волги: {len(pairs)} совпадений"
        )
    return pairs[0]


def cycle_diagnostics(rows):
    by_way = defaultdict(list)
    for f, r in rows.items():
        if r[9] == "cycle_component":
            by_way[r[3]].append(f)
    ends = defaultdict(list)
    for way, fs in by_way.items():
        starts = Counter(rows[f][0] for f in fs)
        exits = Counter(rows[f][1] for f in fs)
        a, b = list((starts - exits).elements()), list((exits - starts).elements())
        if len(a) == len(b) == 1:
            ends[a[0], b[0]].append(way)
    return [
        {
            "way": way,
            "segments": [{"fid": f, "from": rows[f][0], "to": rows[f][1]} for f in fs],
            "opposite_candidates": [
                w
                for (a, b), ways in ends.items()
                if way in ways
                for w in ends.get((b, a), ())
            ],
        }
        for way, fs in by_way.items()
    ]


def checked_gates(rows, seeds, gates, keep, explicit):
    """Retry only on protected changes. Never weaken the original protected set."""
    def evaluate(selected):
        trial = calculate(countergraph(rows, selected), seeds)
        metric, raw, flags = trial[0], trial[1], trial[5]
        del trial
        conflicts = []
        for f, r in rows.items():
            if metric[f] > r[6] * 1000 + 1 or (flags[f] == "cycle_component") != (
                r[9] == "cycle_component"
            ):
                raise ValueError(f"Изменилась цикличность или выросло накопление FID {f}")
            if f in keep and (abs(metric[f] - r[6] * 1000) > 1 or raw[f] != r[4]):
                conflicts.append(dict(fid=f, way=r[3], name=r[8], old_raw=r[4],
                                      trial_raw=raw[f], old_km=r[6], trial_km=metric[f] / 1000))
        return metric, raw, conflicts

    metric, raw, conflicts = evaluate(gates)
    if not conflicts:
        return gates, [], metric, raw
    del metric, raw, conflicts
    accepted = []
    rejected = []

    def attempt(batch):
        # Split failing batches. Each probe includes all previously accepted cuts.
        if not batch:
            return
        conflicts = evaluate(accepted + batch)[2]
        if not conflicts:
            accepted.extend(batch)
        elif len(batch) > 1:
            mid = len(batch) // 2
            attempt(batch[:mid])
            attempt(batch[mid:])
        else:
            a, b, reason = batch[0]
            if (a, b) == explicit:
                raise ValueError(f"Контрольная развилка меняет защищённое русло {conflicts[0]}")
            rejected.append(dict(parent=a, parent_way=rows[a][3], side=b, way=rows[b][3],
                                 name=rows[b][8], reason=reason, conflicts=conflicts))

    attempt([g for g in gates if g[:2] == explicit])
    attempt(sorted(g for g in gates if g[:2] != explicit))
    metric, raw, conflicts = evaluate(accepted)
    if conflicts:
        raise ValueError(f"Изменилось защищённое русло {conflicts[0]}")
    return accepted, rejected, metric, raw


def experiment(rows, incoming, hints, explicit):
    groups, details = classify(rows)
    eligible = {g for g, d in details.items() if d["kind"] in COMPLEX}
    status = {f: r[9] for f, r in rows.items()}
    gates, ambiguous, keep = discover(rows, incoming, status, explicit or (None, None))
    gates = [gate for gate in gates if rows[gate[1]][7] in eligible]
    if explicit is not None and explicit not in [(a, b) for a, b, _ in gates]:
        raise ValueError("Контрольная развилка не в сложной группе")
    for a, b, _ in gates:
        if status[a] == "cycle_component" or status[b] == "cycle_component":
            raise ValueError("Вход в цикл исключён из опыта")
    controls = {f for f, r in rows.items() if explicit is not None and (r[8] or "").strip().casefold() in KEEP}
    keep.update(controls)
    keep.update(f for f, r in rows.items() if r[9] == "cycle_component")
    seeds = {f: h for f, h in hints.items() if rows[f][0] not in incoming}
    old = calculate(countergraph(rows, []), seeds)
    for f, r in rows.items():
        if not math.isclose(old[0][f] / 1000, r[6], abs_tol=0.001) or (
            old[1][f],
            old[2][f],
            old[5][f],
        ) != (r[4], r[5], r[9]):
            raise ValueError(f"Не воспроизведён исходный расчёт FID {f}")
    del old
    gates, rejected, metric, raw = checked_gates(rows, seeds, gates, keep, explicit)
    # Separate the effect of removing block equality from changing inherited length.
    only_groups = ranks(
        rows, incoming, groups, eligible, {f: r[4] for f, r in rows.items()}, [], keep
    )
    final = ranks(rows, incoming, groups, eligible, raw, gates, keep)
    edits = []
    for f, r in rows.items():
        if final[f] != r[5] or raw[f] != r[4] or abs(metric[f] - 1000 * r[6]) > 0.001:
            edits.append(
                dict(
                    fid=f,
                    way=r[3],
                    name=r[8],
                    group=r[7],
                    old_rank=r[5],
                    without_group_equality=only_groups[f],
                    new_rank=final[f],
                    old_raw=r[4],
                    new_raw=raw[f],
                    old_km=r[6],
                    new_km=metric[f] / 1000,
                )
            )

    def stats(rr, base):
        return dict(
            raised=sum(rr[f] > base[f] for f in rows),
            raised_3plus=sum(rr[f] - base[f] >= 3 for f in rows),
            raised_10plus=sum(rr[f] - base[f] >= 10 for f in rows),
            histogram=dict(Counter(rr.values())),
        )

    before = {f: r[5] for f, r in rows.items()}
    original = {f: r[4] for f, r in rows.items()}
    for g, fs in groups.items():
        details[g].update(
            changed=sum(final[f] != before[f] for f in fs),
            old_range=[min(before[f] for f in fs), max(before[f] for f in fs)],
            new_range=[min(final[f] for f in fs), max(final[f] for f in fs)],
        )
    report = dict(
        class_counts=dict(Counter(d["kind"] for d in details.values())),
        changed_ranks=sum(e["old_rank"] != e["new_rank"] for e in edits),
        before=stats(before, original),
        after=stats(final, raw),
        only_groups=stats(only_groups, original),
        groups=details,
        changes=edits,
        cycle_review=cycle_diagnostics(rows),
        ambiguous_forks=ambiguous,
        controls=dict(Counter(rows[f][8] for f in controls)),
        rejected_gates=rejected,
        gates=[
            dict(parent=a, side=b, way=rows[b][3], reason=reason)
            for a, b, reason in gates
        ],
    )
    return report


def run(path, dest, *, volga=True):
    if dest.exists():
        raise FileExistsError(dest)

    def source_hash():
        if Path(str(path) + "-wal").exists():
            raise ValueError("Закройте редактирование GeoPackage")
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    digest = source_hash()
    rows, incoming = graph(path)
    _, hints = read_extra(path)
    explicit = anchor(path, rows, incoming) if volga else None
    report = experiment(rows, incoming, hints, explicit)
    if volga and not KEEP <= {n.strip().casefold() for n in report["controls"]}:
        raise ValueError("Нет всех четырёх контрольных рек")
    report.update(
        input_sha256=digest,
        source=str(path.resolve()),
        status="experimental_review_required",
    )
    sides = {g["side"] for g in report["gates"]}
    edits = {e["fid"]: e for e in report["changes"]}
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        folder = Path(tmp) / "data"
        folder.mkdir()
        target = folder / "candidate.gpkg"
        shutil.copyfile(path, target)
        if digest != source_hash():
            raise ValueError("Исходный расчёт изменился во время проверки")
        points = []
        db = ogr.Open(str(target), 1)
        layer = db.GetLayerByName("osm_segments")
        def coordinates(fid):
            feature = layer.GetFeature(fid)
            return first_point(feature.GetGeometryRef())

        for gate in report["rejected_gates"]:
            gate["coordinates"] = coordinates(gate["side"])
            for conflict in gate["conflicts"]:
                conflict["coordinates"] = coordinates(conflict["fid"])
                points.append(dict(
                    type="Feature",
                    geometry=dict(type="Point", coordinates=gate["coordinates"]),
                    properties=dict(kind="rejected_gate", gate=False, fid=gate["side"],
                                    way=gate["way"], name=gate["name"],
                                    parent=gate["parent"], protected_fid=conflict["fid"],
                                    protected_way=conflict["way"], protected_name=conflict["name"],
                                    old_raw=conflict["old_raw"], trial_raw=conflict["trial_raw"],
                                    old_km=conflict["old_km"], trial_km=conflict["trial_km"]),
                ))
            print("Отменено разделение", gate["side"], gate["name"], gate["way"],
                  gate["coordinates"], "защищённых сегментов:", len(gate["conflicts"]))
        for field in ("fork_baseline_rank", "fork_baseline_raw", "channel_class"):
            layer.CreateField(
                ogr.FieldDefn(
                    field, ogr.OFTString if field == "channel_class" else ogr.OFTInteger
                )
            )
        db.StartTransaction()
        try:
            for f, r in rows.items():
                if not r[7] and f not in edits and r[9] != "cycle_component":
                    continue
                feature = layer.GetFeature(f)
                kind = report["groups"].get(r[7], {}).get("kind", "tail")
                if r[9] == "cycle_component":
                    kind = "cycle"
                feature["channel_class"] = LABEL["side" if f in sides else kind]
                if f in edits:
                    e = edits[f]
                    feature["fork_baseline_rank"], feature["fork_baseline_raw"] = (
                        r[5],
                        r[4],
                    )
                    feature["river_index"], feature["raw_index"] = (
                        e["new_rank"],
                        e["new_raw"],
                    )
                    feature["index_raised"] = e["new_rank"] - e["new_raw"]
                    feature["upstream_unique_km"] = e["new_km"]
                if f in edits or r[9] == "cycle_component":
                    point = first_point(feature.GetGeometryRef())
                    props = dict(
                        fid=f,
                        way=r[3],
                        name=r[8],
                        group=r[7],
                        kind=kind,
                        status=r[9],
                        gate=f in sides,
                        old_rank=r[5],
                        new_rank=feature["river_index"],
                        groups_only=edits.get(f, {}).get(
                            "without_group_equality", r[5]
                        ),
                    )
                    points.append(
                        dict(
                            type="Feature",
                            geometry=dict(type="Point", coordinates=point),
                            properties=props,
                        )
                    )
                layer.SetFeature(feature)
            db.CommitTransaction()
        except Exception:
            db.RollbackTransaction()
            raise
        feature = layer = db = None
        with closing(sqlite3.connect(target)) as check:
            if check.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Повреждён GeoPackage")
            if check.execute(
                "SELECT COUNT(*) FROM osm_segments WHERE waterway='stream' AND river_index IS NOT 1"
            ).fetchone()[0]:
                raise ValueError("Неверные ранги ручьёв")
        (folder / "review.geojson").write_text(
            json.dumps(
                dict(type="FeatureCollection", features=points), ensure_ascii=False
            )
            + "\n"
        )
        (folder / "comparison.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        )
        folder.rename(dest)
    print(
        json.dumps(
            {
                k: report[k]
                for k in (
                    "before",
                    "only_groups",
                    "after",
                    "class_counts",
                    "changed_ranks",
                    "controls",
                    "cycle_review",
                )
            },
            ensure_ascii=False,
        )
    )
    for group, info in report["groups"].items():
        if info["kind"] in COMPLEX:
            print(
                "Группа",
                group,
                info["kind"],
                info["old_range"],
                "→",
                info["new_range"],
                "изменено",
                info["changed"],
            )
    print("Изменений:", len(edits), "развилок:", len(sides))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ranked", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    ogr.UseExceptions()
    run(args.ranked, args.output)
