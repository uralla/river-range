"""Collect native OSM way nodes and direct relation evidence for a Volga inventory."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

import osmium


def snapshot(inventory, source, output):
    if output.exists():
        raise FileExistsError(output)
    before = source.stat()
    with closing(sqlite3.connect(inventory.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        wanted = {int(w) for w, in db.execute("SELECT DISTINCT way_id FROM ways WHERE way_id IS NOT NULL")}
    if not wanted:
        raise ValueError("Нет идентификаторов OSM")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        result = Path(tmp) / "native.sqlite"
        with closing(sqlite3.connect(result)) as db:
            db.executescript("""
                CREATE TABLE ways(id INTEGER PRIMARY KEY, version INTEGER, tags TEXT, nodes TEXT);
                CREATE TABLE relations(id INTEGER PRIMARY KEY, version INTEGER, tags TEXT);
                CREATE TABLE members(relation_id INTEGER, position INTEGER, kind TEXT, ref INTEGER,
                                     role TEXT, local INTEGER, PRIMARY KEY(relation_id,position));
                CREATE INDEX by_way ON members(kind,ref);
                CREATE TABLE missing(way_id INTEGER PRIMARY KEY);
                CREATE TABLE metadata(data TEXT);
            """)
            found = set()
            types = osmium.osm.WAY | osmium.osm.RELATION
            for obj in osmium.FileProcessor(str(source), types):
                if obj.is_way():
                    if obj.id not in wanted:
                        continue
                    found.add(obj.id)
                    db.execute("INSERT INTO ways VALUES(?,?,?,?)", (
                        obj.id, obj.version, json.dumps(dict(obj.tags), ensure_ascii=False),
                        json.dumps([n.ref for n in obj.nodes])))
                elif obj.tags.get("type") == "waterway" or obj.tags.get("waterway") in ("river","stream"):
                    members = [(obj.id, i, m.type, m.ref, m.role, int(m.type == "w" and m.ref in wanted))
                               for i, m in enumerate(obj.members)]
                    if any(m[-1] for m in members):
                        db.execute("INSERT INTO relations VALUES(?,?,?)",
                                   (obj.id, obj.version, json.dumps(dict(obj.tags), ensure_ascii=False)))
                        db.executemany("INSERT INTO members VALUES(?,?,?,?,?,?)", members)
            if not found:
                raise ValueError("Совпадений нет. Проверьте снимок OSM")
            db.executemany("INSERT INTO missing VALUES(?)", ((w,) for w in sorted(wanted-found)))
            with inventory.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            after = source.stat()
            if (before.st_ino,before.st_size,before.st_mtime_ns) != (after.st_ino,after.st_size,after.st_mtime_ns):
                raise ValueError("Снимок изменился")
            info = dict(source=str(source.resolve()), size=before.st_size, mtime_ns=before.st_mtime_ns,
                        inventory_sha256=digest, requested=len(wanted), found=len(found),
                        missing=len(wanted-found), relations=db.execute("SELECT count(*) FROM relations").fetchone()[0])
            db.execute("INSERT INTO metadata VALUES(?)", (json.dumps(info),))
            db.commit()
        output.hardlink_to(result)
        print(json.dumps(info, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "source", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    snapshot(args.inventory, args.source, args.output)
