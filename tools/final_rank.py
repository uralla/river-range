"""Materialize print ranks before tile generation. Operate only on staged copies."""
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
import math
from pathlib import Path
import sqlite3
import struct
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src.pipeline.progressive_rank import EPS, spans, split_line
from src.pipeline.water_geometry import parts


@lru_cache(maxsize=1)
def metric():
    try:
        from pyproj import Geod
    except ImportError:
        from osgeo import ogr, osr
        wgs = osr.SpatialReference()
        wgs.ImportFromEPSG(4326)
        wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        def distance(a,b):
            line = ogr.Geometry(ogr.wkbLineString)
            line.AssignSpatialReference(wgs)
            line.AddPoint_2D(*a)
            line.AddPoint_2D(*b)
            return line.GeodesicLength()
        return distance
    geod = Geod(ellps="WGS84")
    return lambda a,b:geod.inv(*a,*b)[2]


def encode(points):
    xs,ys = zip(*points)
    return (b"GP\x00\x03"+struct.pack("<i4dBII",4326,min(xs),max(xs),min(ys),max(ys),1,2,len(points))
            +b"".join(struct.pack("<dd",*p) for p in points))


def intervals(r,floor):
    rank = r["river_index"]
    if not rank or rank<1 or floor>rank:
        raise ValueError(f"Некорректный переход FID {r['fid']}: {floor} → {rank}")
    if (r["rank_status"]!="normal" or r["braid_id"] not in (None,0,"0","") or
            rank!=r["raw_index"]):
        return "topology_review",[]
    length,total = r["length_m"],r["upstream_unique_km"]
    if (length is None or total is None or not math.isfinite(length) or not math.isfinite(total)
            or length<=EPS or total*1000<length-.01):
        return "unavailable",[]
    start = max(0,total*1000-length)
    seed = 2 if start<.01 and r["headwater_hint"]==2 else 1
    plan = []
    for a,b,value in spans(start,length,seed):
        value = max(floor,value)
        if plan and value==plan[-1][2]:
            plan[-1] = (plan[-1][0],b,value)
        else:
            plan.append((a,b,value))
    if plan[-1][2]>rank:
        return "unavailable",[]
    return "progressive",plan


def export(path,external,growth=None):
    counts = Counter()
    with closing(sqlite3.connect(path)) as db,db:
        db.row_factory = sqlite3.Row
        columns = [r[1] for r in db.execute("PRAGMA table_info(osm_segments)") if r[1]!="fid"]
        if "print_source_fid" in columns:
            raise ValueError("Нельзя повторно делить печатный слой")
        for name,kind in (("print_source_fid","INTEGER"),("baseline_rank","INTEGER"),
                          ("progressive_status","TEXT")):
            if name not in columns:
                db.execute(f"ALTER TABLE osm_segments ADD COLUMN {name} {kind}")
                columns.append(name)
        names = ",".join('"'+c.replace('"','""')+'"' for c in columns)
        insert = f"INSERT INTO osm_segments({names}) VALUES("+",".join("?" for _ in columns)+")"
        max_node = db.execute("SELECT max(coalesce(max(node_from),0),coalesce(max(node_to),0),0) FROM osm_segments").fetchone()[0]
        incoming = dict(db.execute("""SELECT node_to,max(river_index) FROM osm_segments
                WHERE waterway='river' AND node_to>0 GROUP BY node_to"""))
        # Snapshot original FIDs before any insertions.
        ids = [r[0] for r in db.execute("SELECT fid FROM osm_segments WHERE waterway='river'")]
        original = db.execute("SELECT count(*) FROM osm_segments").fetchone()[0]
        matched = Counter()
        for fid in ids:
            r = dict(db.execute("SELECT * FROM osm_segments WHERE fid=?",(fid,)).fetchone())
            lines = parts(r["geom"])
            key = (str(r["osm_id"]),*lines[0][0])
            if key in external:
                matched[key]+=1
            floor = incoming.get(r["node_from"],0)
            if floor>r["river_index"]:
                # Existing branch-specific reductions are not a license to promote every arm.
                counts["lower_in_graph"]+=1
                floor = 0
            target = (growth or {}).get(fid)
            if target is not None:
                from print_growth import proposal
                if proposal(r,max(floor,external.get(key,0)),lines)!=target:
                    raise ValueError(f"Изменился исток {path.name}/{fid}")
                # Only the staged print copy gets the new endpoint ceiling.
                r["river_index"] = target
                r["raw_index"] = target
                counts["headwater_growth"]+=1
            mode,plan = intervals(r,max(floor,external.get(key,0)))
            if target is not None and (len(plan)<2 or plan[-1][2]!=target):
                raise ValueError(f"Недопустимый рост {path.name}/{fid}")
            if len(lines)!=1 or any(abs(a[0]-b[0])>180 for a,b in zip(lines[0],lines[0][1:])):
                mode,plan = "unavailable",[]
            counts[mode]+=1
            if len(plan)<2:
                value = plan[0][2] if plan else r["river_index"]
                db.execute("""UPDATE osm_segments SET print_source_fid=fid,baseline_rank=river_index,
                              progressive_status=?,river_index=? WHERE fid=?""",(mode,value,fid))
                continue
            pts = lines[0]
            paths = split_line(pts,plan,metric())
            if (paths[0][0]!=pts[0] or paths[-1][-1]!=pts[-1] or
                    any(a[-1]!=b[0] for a,b in zip(paths,paths[1:]))):
                raise ValueError(f"Разрыв при делении {fid}")
            end = r["node_to"]
            start = max(0,r["upstream_unique_km"]*1000-r["length_m"])
            r.update(print_source_fid=fid,baseline_rank=r["river_index"],progressive_status=mode)
            db.execute("DELETE FROM osm_segments WHERE fid=?",(fid,))
            for i,(points,(a,b,value)) in enumerate(zip(paths,plan,strict=True)):
                if i<len(paths)-1:
                    max_node+=1
                r.update(geom=encode(points),node_to=end if i==len(paths)-1 else max_node,
                         length_m=b-a,upstream_unique_km=(start+b)/1000,river_index=value)
                db.execute(insert,[r[c] for c in columns])
                r["node_from"]=r["node_to"]
            counts["added"]+=len(paths)-1
        if growth:
            verified = defaultdict(list)
            for fid,rank,dist in db.execute("""SELECT print_source_fid,river_index,upstream_unique_km
                    FROM osm_segments WHERE progressive_status='progressive' ORDER BY upstream_unique_km"""):
                if fid in growth:
                    verified[fid].append(rank)
            for fid,target in growth.items():
                actual = verified[fid]
                if not actual or actual[0] not in (1,2) or actual!=list(range(actual[0],target+1)):
                    raise ValueError(f"Рост не подтверждён в печатном слое {path.name}/{fid}: {actual}")
        if any(matched[k]!=1 for k in external):
            raise ValueError(f"Нет однозначного начала линии для {path.name}: {[k for k in external if matched[k]!=1][:5]}")
        total = db.execute("SELECT count(*) FROM osm_segments").fetchone()[0]
        if total!=original+counts["added"] or db.execute("PRAGMA quick_check").fetchone()[0]!="ok":
            raise ValueError(f"Ошибка проверки {path}")
        if db.execute("""SELECT 1 FROM osm_segments WHERE waterway='river'
                AND (river_index IS NULL OR river_index<1 OR river_index>baseline_rank
                     OR print_source_fid IS NULL OR geom IS NULL) LIMIT 1""").fetchone():
            raise ValueError(f"Неверный печатный ранг {path}")
        return total,counts

def floors(links,seams):
    rules = defaultdict(dict)
    for pair in seams:
        floor = max(v["gpkg"] for v in pair["upstream"])
        for r in pair["downstream"]:
            rules[str(r["basin"])][str(r["way"]),r["x"],r["lat"]] = floor
    for link in links:
        rules[str(link["basins"][1])][str(link["way"]),*link["xy"]] = link["after"][0]
    return rules


def check_links(path,links):
    if not links:
        return
    ways = {str(v["way"]) for v in links}
    ends = defaultdict(list)
    with closing(sqlite3.connect(path)) as db:
        marks = ",".join("?" for _ in ways)
        for way,basin,rank,blob in db.execute(
                f"SELECT osm_id,basin_id,river_index,geom FROM osm_segments WHERE waterway='river' AND osm_id IN ({marks})",
                tuple(ways)):
            for line in parts(blob):
                for i in (0,-1):
                    ends[str(way),str(basin),line[i],i].append(rank)
    for link in links:
        a,b = map(str,link["basins"])
        way,xy = str(link["way"]),tuple(link["xy"])
        upstream,downstream = ends[way,a,xy,-1],ends[way,b,xy,0]
        if (len(upstream)!=1 or len(downstream)!=1 or upstream[0]>downstream[0]
                or downstream[0]<link["after"][0]):
            raise ValueError(f"GPKG: OSM {way} {xy}, вход {upstream}, выход {downstream}")


def digest(paths,table="osm_segments"):
    """Compare river vertices, rank and source identity independently of FID offsets."""
    from hashlib import sha256
    h = sha256()
    for path in paths:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            for basin,way,rank,blob in db.execute(
                    f"SELECT basin_id,osm_id,river_index,geom FROM {table} WHERE waterway='river' ORDER BY fid"):
                h.update(f"{basin}/{way}/{int(rank)}/".encode())
                for line in parts(blob):
                    h.update(struct.pack("<I",len(line)))
                    for x,y in line:
                        h.update(struct.pack("<dd",x,y))
    return h.hexdigest()
