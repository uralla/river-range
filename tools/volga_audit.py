"""Read-only comparison of both Volga passes and inventory of original ways."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

from osgeo import ogr
from russia_rank_review import audit
from russia_coarse_review import compare

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "data-reference"


def catalog():
    data = json.loads((REFERENCE / "volga.json").read_text())
    rows = {r["id"]: r for r in data["rivers"]}
    codes = {r["gvr_code"] for r in rows.values()}
    if len(codes) != len(rows) or len(rows) != len(data["rivers"]):
        raise ValueError("Повтор кода или ID")
    for key, row in rows.items():
        seen = set()
        while key != "volga":
            if key in seen or key not in rows:
                raise ValueError(f"Ошибка цепочки водосбора {key}")
            seen.add(key)
            key = rows[key]["parent_river"]
        if (len(row["gvr_code"]) != 23 or not row["gvr_code"].isdigit()
                or row["length_km"] <= 0 or not row["source"]):
            raise ValueError(row)
    if rows["volga"]["parent_river"] is not None or data["outlet"] != 2080068680:
        raise ValueError("Не совпадает водосбор")
    for pilot in json.loads((REFERENCE / "south-ural-rivers.json").read_text())["rivers"]:
        if pilot["id"] in rows:
            row = rows[pilot["id"]]
            for field in ("length_km", "gvr_code"):
                if pilot.get("reference") and pilot["reference"][field] != row[field]:
                    raise ValueError(f"Расхождение справочников: {pilot['id']}")
            row["checks"] = pilot["checks"]
            row["osm_reference"] = pilot.get("osm_reference")
    return rows


def inventory(raw, output):
    rows = catalog()
    with closing(sqlite3.connect(output, uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS raw", (raw.resolve().as_uri() + "?mode=ro",))
        fields = {r[1] for r in db.execute("PRAGMA raw.table_info(waterways)")}
        tags = "other_tags" if "other_tags" in fields else "NULL"
        db.execute(f"""CREATE TABLE ways AS SELECT fid AS source_fid,
            CAST(osm_id AS TEXT) AS way_id,name,waterway,{tags} AS other_tags
            FROM raw.waterways WHERE waterway IN ('river','stream')""")
        db.execute("CREATE INDEX way_idx ON ways(way_id)")
        db.execute("CREATE INDEX name_idx ON ways(name)")
        db.execute("CREATE TABLE reference(id TEXT PRIMARY KEY, data TEXT)")
        db.execute("CREATE TABLE names(id TEXT, name TEXT, PRIMARY KEY(id,name))")
        for key, row in rows.items():
            db.execute("INSERT INTO reference VALUES(?,?)", (key, json.dumps(row, ensure_ascii=False)))
            for name in [row["name"], *row.get("aliases", [])]:
                db.execute("INSERT INTO names VALUES(?,?)", (key, name))
        db.execute("""CREATE VIEW candidates AS SELECT n.id,w.* FROM names n JOIN ways w
                      ON n.name=w.name WHERE w.waterway='river'""")
        counts = dict(db.execute("SELECT waterway,count(*) FROM ways GROUP BY waterway"))
        if not counts.get("river"):
            raise ValueError("Нет рек в исходном слое")
        matched = dict(db.execute("SELECT id,count(DISTINCT way_id) FROM candidates GROUP BY id"))
        db.commit()
    return {"lines": counts, "other_tags": "other_tags" in fields,
            "name_candidates_only": {k: matched.get(k, 0) for k in rows}}


def fingerprint(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def run(folder, dest):
    raw = folder / "basin/raw-waterways.gpkg"
    fine, coarse = (folder / part / "01-ranked/01-ranked.gpkg" for part in ("fine", "coarse"))
    if fine.samefile(coarse):
        raise ValueError("Нужны два независимых прохода")
    inputs = [raw, fine, coarse, REFERENCE / "volga.json", REFERENCE / "south-ural-rivers.json",
              Path(__file__), ROOT / "tools/russia_rank_review.py", ROOT / "tools/russia_coarse_review.py",
              ROOT / "tools/compare_basin_scales.py"]
    stamps = [(p.stat().st_size, p.stat().st_mtime_ns) for p in inputs]
    if dest.exists():
        raise FileExistsError(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        out = Path(tmp) / "result"
        out.mkdir()
        summary = inventory(raw, out / "inventory.sqlite")
        summary["sha256"] = {str(p): fingerprint(p) for p in inputs}
        for label, path in (("fine", fine), ("coarse", coarse)):
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
                if not db.execute("SELECT 1 FROM osm_segments WHERE waterway='river' LIMIT 1").fetchone():
                    raise ValueError(f"Пустой расчёт {path}")
                summary[label] = dict(db.execute("""SELECT
                  'stream_rank_errors',count(*) FROM osm_segments WHERE waterway='stream' AND river_index IS NOT 1
                  UNION ALL SELECT 'unranked_rivers',count(*) FROM osm_segments
                  WHERE waterway='river' AND (river_index IS NULL OR river_index<1)
                  UNION ALL SELECT 'raised',count(*) FROM osm_segments WHERE index_raised>0
                  UNION ALL SELECT 'cycle_affected',count(*) FROM osm_segments
                  WHERE rank_status IN ('cycle_component','downstream_of_cycle')"""))
        report = audit(fine, 1, 1, full=True)
        points = report["features"]
        if points:
            checked = compare(fine, coarse, points, None)
            if len(checked["features"]) != len(points):
                raise ValueError("Потеряны переходы при сравнении")
            report.update(checked)
        summary.update(stats=report["stats"], comparison=report.get("summary", {}),
                       candidates=len(points), status="review_required" if points else "no_candidates")
        if stamps != [(p.stat().st_size, p.stat().st_mtime_ns) for p in inputs]:
            raise RuntimeError("Входные данные изменились")
        for name, value in (("rank-drops.geojson", report), ("summary.json", summary)):
            (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2)+"\n")
        out.rename(dest)
        print(dest, json.dumps({k:v for k,v in summary.items() if k != "sha256"}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    ogr.UseExceptions()
    run(args.run.resolve(), args.output.resolve())
