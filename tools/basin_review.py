"""Read saved national channel reports without opening Planet or GeoPackages."""
import argparse
import json
import re
import tempfile
from collections import Counter
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def audit(base, out):
    ids = list(map(str, read(base / "masks/plan.json")["ids"]))
    if not ids or len(ids) != len(set(ids)) or not all(i.isdecimal() for i in ids):
        raise ValueError("Некорректный план водосборов")
    totals, rows, errors, empty = Counter(), [], {}, []
    with (out / "review.geojson").open("w", encoding="utf-8") as geo:
        geo.write('{"type":"FeatureCollection","features":[')
        first = True
        for key in ids:
            folder = base / "basins" / key
            try:
                entry = read(folder / "done.json")
                if entry["id"] != key or (folder / "failed.json").exists():
                    raise ValueError("Несовпадение ID или есть failed.json")
                if entry["empty"]:
                    empty.append(key)
                    continue
                version = entry["version"]
                if not re.fullmatch(r"run-\d+", version):
                    raise ValueError("Недопустимая версия")
                run = folder / version
                report = read(run / "comparison.json")
                stats = {f"{stage}_{metric}": report[stage][metric]
                         for stage in ("before", "after")
                         for metric in ("raised_3plus", "raised_10plus")}
                rejected = report.get("rejected_gates")
                stats.update(changed=report["changed_ranks"],
                             cycle_segments=sum(len(w["segments"]) for w in report["cycle_review"]),
                             review_groups=report["class_counts"].get("review", 0))
                if rejected is not None:
                    stats["rejected"] = len(rejected)
                if any(type(n) is not int or n < 0 for n in stats.values()):
                    raise ValueError("Некорректные счётчики")
                points = []
                if stats["cycle_segments"] or rejected:
                    for feature in read(run / "review.geojson")["features"]:
                        props = feature["properties"]
                        if props.get("status") == "cycle_component" or props.get("kind") == "rejected_gate":
                            props.update(basin_id=key, basin_name=entry["name"], version=version)
                            points.append(feature)
                row = dict(id=key, name=entry["name"], version=version, **stats)
                row.setdefault("rejected", None)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                errors[key] = str(exc)
                continue
            for point in points:
                if not first:
                    geo.write(",\n")
                json.dump(point, geo, ensure_ascii=False)
                first = False
            totals.update(stats)
            rows.append(row)
        geo.write("]}\n")
    summary = dict(planned=len(ids), reviewed=len(rows), empty=len(empty), errors=errors,
                   missing_rejection_stats=sum(r["rejected"] is None for r in rows), totals=dict(totals))
    (out / "summary.json").write_text(json.dumps(dict(summary, basins=rows, empty_ids=empty),
                                               ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    for metric in ("after_raised_10plus", "cycle_segments", "rejected"):
        print(metric, [(r["id"], r["name"], r[metric]) for r in sorted(
            (r for r in rows if r[metric]), key=lambda r: -r[metric])[:5]])
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=lambda s: s if re.fullmatch(r"[0-9]{6}", s)
                        else parser.error("Нужна дата ГГММДД"))
    work = Path(__file__).resolve().parents[2] / "work"
    base = work / "national" / parser.parse_args().snapshot
    (work / "reports").mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=f"review-{base.name}-", dir=work / "reports"))
    print("Отчёт", out, flush=True)
    raise SystemExit(int(bool(audit(base, out)["errors"])))
