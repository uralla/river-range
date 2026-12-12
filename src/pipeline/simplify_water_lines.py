#!/usr/bin/env python3
"""Simplify merged print rivers with fixed junctions. Python 3.9+ and Shapely."""
import argparse,collections as C,datetime,json,hashlib,os,sys,time,zipfile
from pathlib import Path
import math,struct

def parts(blob):
    if not blob or blob[:2]!=b'GP':raise RuntimeError('Invalid GeoPackage geometry')
    env=(blob[3]>>1)&7
    if env>4:raise RuntimeError('Invalid envelope')
    offset=8+[0,32,48,48,64][env]
    def parse(pos):
        endian='<' if blob[pos]==1 else '>' if blob[pos]==0 else None
        if endian is None:raise RuntimeError('Invalid WKB byte order')
        kind=struct.unpack_from(endian+'I',blob,pos+1)[0];pos+=5
        z=bool(kind&0x80000000);m=bool(kind&0x40000000)
        if kind&0x20000000:pos+=4
        kind=kind&0x0fffffff
        dimcode,base=divmod(kind,1000)
        dims=2+int(z or dimcode in (1,3))+int(m or dimcode in (2,3))
        count=struct.unpack_from(endian+'I',blob,pos)[0];pos+=4
        if base==2:
            coords=[]
            for _ in range(count):
                coords.append(struct.unpack_from(endian+'dd',blob,pos));pos+=8*dims
            return [coords],pos
        if base==5:
            result=[]
            for _ in range(count):
                child,pos=parse(pos);result.extend(child)
            return result,pos
        raise RuntimeError('Unsupported WKB geometry '+str(kind))
    result,end=parse(offset)
    if end!=len(blob):raise RuntimeError('Unexpected geometry bytes')
    return result

def distance(a,b):
    lon1,lat1,lon2,lat2=map(math.radians,(*a,*b))
    h=math.sin((lat2-lat1)/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return 2*6371008.8*math.asin(math.sqrt(min(1,max(0,h))))


import sqlite3,struct

WGS='GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]'
def log(*a):print(time.strftime('%H:%M:%S'),*a,flush=True)
def overlaps(a,b):return a[0]<=b[2] and a[2]>=b[0] and a[1]<=b[3] and a[3]>=b[1]
def bbox(cs):
    xs,ys=zip(*cs);return min(xs),min(ys),max(xs),max(ys)
class Writer:
    def __init__(self,path):
        self.db=sqlite3.connect(path);self.layers={}
        self.db.executescript('''PRAGMA application_id=1196444487; PRAGMA user_version=10300;
        CREATE TABLE gpkg_spatial_ref_sys(srs_name TEXT NOT NULL,srs_id INTEGER PRIMARY KEY,organization TEXT NOT NULL,organization_coordsys_id INTEGER NOT NULL,definition TEXT NOT NULL,description TEXT);
        CREATE TABLE gpkg_contents(table_name TEXT PRIMARY KEY,data_type TEXT NOT NULL,identifier TEXT UNIQUE,description TEXT DEFAULT '',last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),min_x DOUBLE,min_y DOUBLE,max_x DOUBLE,max_y DOUBLE,srs_id INTEGER);
        CREATE TABLE gpkg_geometry_columns(table_name TEXT NOT NULL,column_name TEXT NOT NULL,geometry_type_name TEXT NOT NULL,srs_id INTEGER NOT NULL,z TINYINT NOT NULL,m TINYINT NOT NULL,PRIMARY KEY(table_name,column_name));''')
        self.db.executemany('insert into gpkg_spatial_ref_sys values(?,?,?,?,?,?)',[('Undefined Cartesian',-1,'NONE',-1,'undefined',''),('Undefined geographic',0,'NONE',0,'undefined',''),('WGS 84',4326,'EPSG',4326,WGS,'')])
    def layer(self,name,fields,kind='LINESTRING'):
        self.db.execute('create table '+name+'(fid INTEGER PRIMARY KEY AUTOINCREMENT,geom '+kind+','+','.join(k+' '+v for k,v in fields)+')')
        self.db.execute('insert into gpkg_contents(table_name,data_type,identifier,srs_id) values(?,?,?,4326)',(name,'features',name))
        self.db.execute('insert into gpkg_geometry_columns values(?,?,?,4326,0,0)',(name,'geom',kind));self.layers[name]=(fields,None,kind)
    def put(self,name,cs,values):
        fields,extent,kind=self.layers[name];b=bbox(cs)
        extent=b if extent is None else (min(extent[0],b[0]),min(extent[1],b[1]),max(extent[2],b[2]),max(extent[3],b[3]))
        # Standard little-endian GeoPackage binary header with XY envelope.
        header=b'GP'+bytes((0,3))+struct.pack('<i4d',4326,b[0],b[2],b[1],b[3])
        if kind=='POINT':wkb=struct.pack('<BI2d',1,1,*cs[0])
        else:wkb=struct.pack('<BII',1,2,len(cs))+b''.join(struct.pack('<dd',*p) for p in cs)
        self.db.execute('insert into '+name+'(geom,'+','.join(k for k,v in fields)+') values('+','.join('?' for _ in range(len(fields)+1))+')',[header+wkb]+list(values))
        self.layers[name]=(fields,extent,kind)
    def close(self):
        for name,(fields,e,k) in self.layers.items():
            if e:self.db.execute('update gpkg_contents set min_x=?,min_y=?,max_x=?,max_y=? where table_name=?',(*e,name))
        self.db.commit()
        if self.db.execute('pragma quick_check').fetchone()[0]!='ok':raise ValueError('Output integrity failure')
        self.db.close()


from functools import lru_cache
import shutil,tempfile,bisect
try:
    from shapely.geometry import LineString
except ImportError:
    raise SystemExit("Нужен Shapely. В WSL: sudo apt-get install python3-shapely")

def metric_xy(cs):
    # Conservative local metre scales, larger than WGS84 curvature radii.
    # The maximum longitude scale over the latitude interval avoids underestimating tolerance.
    lo=min(p[1] for p in cs);hi=max(p[1] for p in cs)
    latitude=0 if lo<=0<=hi else min(abs(lo),abs(hi))
    scale=6400000*math.pi/180; sx=scale*math.cos(math.radians(latitude))
    x0,y0=cs[0]
    if max(p[0] for p in cs)-min(p[0] for p in cs)>180:raise ValueError('Antimeridian geometry is not supported')
    return [((x-x0)*sx,(y-y0)*scale) for x,y in cs]
def distance2(p,a,b):
    dx=b[0]-a[0];dy=b[1]-a[1];den=dx*dx+dy*dy
    t=max(0.,min(1.,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/den)) if den else 0.
    return (p[0]-a[0]-t*dx)**2+(p[1]-a[1]-t*dy)**2

def simplify_indices(cs,pins,tolerance):
    xy=metric_xy(cs);pins=sorted(set(pins)|{0,len(cs)-1});keep=set(pins)
    stack=list(zip(pins,pins[1:]));tol2=tolerance*tolerance
    while stack:
        a,b=stack.pop()
        if b<=a+1:continue
        worst,j=max((distance2(xy[i],xy[a],xy[b]),i) for i in range(a+1,b))
        if worst>tol2:keep.add(j);stack.append((a,j));stack.append((j,b))
    return sorted(keep)
def max_deviation(cs,kept):
    xy=metric_xy(cs);worst=0.
    for a,b in zip(kept,kept[1:]):
        for i in range(a+1,b):worst=max(worst,distance2(xy[i],xy[a],xy[b]))
    return math.sqrt(worst)
def digest_coords(cs):
    h=hashlib.sha256()
    for p in cs:h.update(struct.pack('<dd',*p))
    return h.hexdigest()
def blob_of(cs):
    a,b,c,d=bbox(cs)
    return b'GP'+bytes((0,3))+struct.pack('<i4d',4326,a,c,b,d)+struct.pack('<BII',1,2,len(cs))+b''.join(struct.pack('<dd',*p) for p in cs)
def read_cs(blob):
    ps=parts(blob)
    if len(ps)!=1 or len(ps[0])<2:raise ValueError('Expected nonempty single LineString')
    if not all(math.isfinite(x) and math.isfinite(y) and -180<=x<=180 and -90<y<90 for x,y in ps[0]):raise ValueError('Invalid coordinates')
    return ps[0]
def ro(path):return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
def topology_ok(old,new,neighbours):
    if not new.is_simple or not new.is_valid:return False
    for other in neighbours:
        # Preserve every intersection, not only the existence of a crossing.
        if not old.intersection(other).equals(new.intersection(other)):return False
    return True

def run(source,out,tol,basins=None):
    source=Path(source).resolve();out=Path(out).resolve()
    if not source.is_file():raise ValueError('Нет файла '+str(source))
    if Path(str(source)+'-wal').exists():raise ValueError('Сохраните исходник и закройте его редактирование (найден WAL)')
    src=ro(source);src.execute('BEGIN')
    meta=src.execute("select column_name,geometry_type_name,srs_id,z,m from gpkg_geometry_columns where table_name='water_lines_merged'").fetchone()
    if meta!=('geom','LINESTRING',4326,0,0):raise ValueError('Ожидается результат merge_water_lines.py: water_lines_merged, 2D EPSG:4326')
    fields={r[1] for r in src.execute('pragma table_info(water_lines_merged)')}
    if 'simplify_status' in fields:raise ValueError('Этот файл уже генерализован; используйте исходный merged.gpkg')
    needed={'source_segment_id','merged_id','sequence_no','start_vertex','end_vertex','coord_sha256'}
    if not needed.issubset({r[1] for r in src.execute('pragma table_info(merge_members)')}):raise ValueError('Отсутствует таблица точек соединения merge_members')
    if src.execute("select count(*) from sqlite_master where type='trigger' and tbl_name='water_lines_merged'").fetchone()[0]:raise ValueError('Ожидается исходный результат объединения без дополнительных триггеров')
    total=src.execute('select count(*) from water_lines_merged').fetchone()[0]
    if not total:raise ValueError('Пустой слой')
    out.mkdir(parents=True,exist_ok=False)
    tmp=out/'generalized.partial.gpkg';final=out/'03-generalized.gpkg'
    work=sqlite3.connect(':memory:');work.execute('create virtual table boxes using rtree(id,minx,maxx,miny,maxy)')
    dst=None
    try:
        log('Индекс соседних линий:',total)
        for i,(fid,blob) in enumerate(src.execute('select fid,geom from water_lines_merged'),1):
            cs=read_cs(blob);a,b,c,d=bbox(cs);work.execute('insert into boxes values(?,?,?,?,?)',(fid,a,c,b,d))
            if i%10000==0:log('Прочитано',i,'/',total)
        # SQLite backup gives a consistent copy of the read transaction.
        dst=sqlite3.connect(tmp);src.backup(dst)
        for name,typ in [('source_length_m','REAL'),('source_vertices','INTEGER'),('print_vertices','INTEGER'),('simplify_status','TEXT'),('deviation_m','REAL'),('print_geom_sha256','TEXT')]:dst.execute('alter table water_lines_merged add column '+name+' '+typ)
        dst.execute('update water_lines_merged set source_length_m=length_m')
        # Preserve old offsets/hashes, while current member offsets follow simplified geometry.
        for name,typ in [('original_start_vertex','INTEGER'),('original_end_vertex','INTEGER'),('original_coord_sha256','TEXT')]:dst.execute('alter table merge_members add column '+name+' '+typ)
        dst.execute('update merge_members set original_start_vertex=start_vertex,original_end_vertex=end_vertex,original_coord_sha256=coord_sha256')
        dst.commit()
        @lru_cache(maxsize=256)
        def current_geom(fid):
            return LineString(read_cs(dst.execute('select geom from water_lines_merged where fid=?',(fid,)).fetchone()[0]))
        stats=C.Counter();vin=vout=checked_members=checked_pins=0;global_dev=0.;extent=None
        basin_column = 'basin_id' if 'basin_id' in fields else 'NULL'
        sql = f'select fid,geom,river_index,name,waterway,segment_count,{basin_column} from water_lines_merged order by fid'
        for step,(fid,blob,idx,name,kind,nmembers,basin_id) in enumerate(src.execute(sql),1):
            cs=read_cs(blob);old=LineString(cs)
            members=list(src.execute('select source_segment_id,start_vertex,end_vertex,coord_sha256 from merge_members where merged_id=? order by sequence_no',(fid,)))
            if len(members)!=nmembers or not members:raise ValueError('Missing members '+str(fid))
            pins={0,len(cs)-1};last=0
            for mf,a,b,h in members:
                if a!=last or b<=a or b>=len(cs) or digest_coords(cs[a:b+1])!=h:raise ValueError('Source member geometry mismatch '+str(mf))
                pins.update((a,b));last=b
            if last!=len(cs)-1:raise ValueError('Incomplete member coverage')
            status='unchanged';keep=list(range(len(cs)))
            if old.is_simple and old.is_valid:
                candidate=simplify_indices(cs,pins,tol)
                if len(candidate)<len(cs):
                    simplified=[cs[j] for j in candidate];new=LineString(simplified)
                    a,b,c,d=bbox(cs)
                    ids=[r[0] for r in work.execute('select id from boxes where minx<=? and maxx>=? and miny<=? and maxy>=? and id<>?',(c,a,d,b,fid))]
                    if basins is not None and (basin_id is None or not basins.polygons[basin_id].covers(new)):
                        status='kept_basin'
                    elif topology_ok(old,new,(current_geom(other) for other in ids)):
                        keep=candidate;status='simplified'
                    else:status='kept_topology'
            else:status='kept_original_nonsimple'
            printed=[cs[j] for j in keep];dev=max_deviation(cs,keep)
            if dev>tol+1e-7 or not pins.issubset(keep):raise AssertionError('Tolerance or pin failure')
            offsets={oldidx:newidx for newidx,oldidx in enumerate(keep)}
            for mf,a,b,h in members:
                aa,bb=offsets[a],offsets[b]
                dst.execute('update merge_members set start_vertex=?,end_vertex=?,coord_sha256=? where source_segment_id=?',(aa,bb,digest_coords(printed[aa:bb+1]),mf))
            length=sum(distance(a,b) for a,b in zip(printed,printed[1:]))
            dst.execute('update water_lines_merged set geom=?,length_m=?,source_vertices=?,print_vertices=?,simplify_status=?,deviation_m=?,print_geom_sha256=? where fid=?',(blob_of(printed),length,len(cs),len(printed),status,dev,digest_coords(printed),fid))
            if status=='simplified':current_geom.cache_clear()
            stats[status]+=1;vin+=len(cs);vout+=len(printed);global_dev=max(global_dev,dev)
            checked_members+=len(members);checked_pins+=len(pins)
            a,b,c,d=bbox(printed)
            extent=(a,b,c,d) if extent is None else (min(extent[0],a),min(extent[1],b),max(extent[2],c),max(extent[3],d))
            if step%2000==0:dst.commit();log('Генерализация',step,'/',total,'вершин',vin,'→',vout)
        dst.execute("update gpkg_contents set min_x=?,min_y=?,max_x=?,max_y=?,last_change=strftime('%Y-%m-%dT%H:%M:%fZ','now') where table_name='water_lines_merged'",extent)
        dst.execute("insert or replace into merge_run values('generalization_tolerance_m',?)",(str(tol),));dst.commit()
        log('Проверка записанного файла…')
        verified=0
        for fid,blob,idx,name,kind,digest,nv in dst.execute('select fid,geom,river_index,name,waterway,print_geom_sha256,print_vertices from water_lines_merged order by fid'):
            cs=read_cs(blob)
            if len(cs)!=nv or digest_coords(cs)!=digest:raise AssertionError('Written geometry mismatch')
            original=src.execute('select geom,river_index,name,waterway from water_lines_merged where fid=?',(fid,)).fetchone()
            if (idx,name,kind)!=original[1:]:raise AssertionError('Classification changed')
            oldcs=read_cs(original[0]);last=0
            for a,b,oa,ob,h in dst.execute('select start_vertex,end_vertex,original_start_vertex,original_end_vertex,coord_sha256 from merge_members where merged_id=? order by sequence_no',(fid,)):
                if a!=last or cs[a]!=oldcs[oa] or cs[b]!=oldcs[ob] or digest_coords(cs[a:b+1])!=h:raise AssertionError('Written junction/member mismatch')
                last=b
            if last!=len(cs)-1:raise AssertionError('Missing written members')
            verified+=1
        if verified!=total or dst.execute('pragma quick_check').fetchone()[0]!='ok':raise AssertionError('Output QA failed')
        bytes_before_compaction=tmp.stat().st_size
        log('Уплотнение GPKG (VACUUM)…')
        dst.execute('VACUUM')
        if dst.execute('pragma quick_check').fetchone()[0]!='ok':raise AssertionError('Compacted output integrity failure')
        bytes_after_compaction=tmp.stat().st_size
        summary={'status':'PASS','source':str(source),'tolerance_m':tol,'file_bytes_before_compaction':bytes_before_compaction,'file_bytes_after_compaction':bytes_after_compaction,'scale_reference':'1:100000','paper_tolerance_mm_at_100k':tol/100,'input_lines':total,'output_lines':verified,'input_vertices':vin,'output_vertices':vout,'vertices_removed_percent':round(100*(1-vout/vin),2),'line_statuses':dict(stats),'max_measured_deviation_m':global_dev,'verified_source_members':checked_members,'verified_pin_occurrences':checked_pins,'indices_names_types_preserved':True,'junction_coordinates_preserved':True,'method':'Douglas-Peucker between pinned member boundaries; conservative local metre scales; sequential intersection preservation against accepted/remaining line geometries','limitations':['Geometry is generalized: vertices between fixed joins may be removed up to tolerance.','Topology comparisons are floating-point GEOS operations on this line layer only.','Water polygons/banks and other map layers are not checked.','Existing nonsimple lines are kept; existing OSM errors are not repaired.','No feature deletion, smoothing, snapping or index recalculation.','Original member hashes and offsets stored with original_ prefix; current offsets/hashes refer to generalized geometry.']}
        dst.close();dst=None;src.close();work.close();tmp.replace(final)
        (out/'generalization-summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')
        with zipfile.ZipFile(out/'water-generalization-report.zip','w',zipfile.ZIP_DEFLATED) as z:z.write(out/'generalization-summary.json','generalization-summary.json')
        log('Готово:',final);log('Вершин:',vin,'→',vout,'; удалено',summary['vertices_removed_percent'],'%')
        return summary
    except BaseException as exc:
        if dst is not None:dst.close()
        src.close();work.close();(out/'FAILED.txt').write_text(repr(exc),encoding='utf8');raise

def selftest():
    cs=[(58,54),(58.001,54.00001),(58.002,54),(58.003,54.00001),(58.004,54)]
    keep=simplify_indices(cs,{0,2,4},10)
    assert keep==[0,2,4] and max_deviation(cs,keep)<10
    assert simplify_indices(cs,set(range(5)),10)==list(range(5))
    bend=[(58,54),(58.001,54.001),(58.002,54)]
    assert simplify_indices(bend,{0,2},10)==[0,1,2]
    old=LineString([(0,0),(1,1),(2,0)]);new=LineString([(0,0),(2,0)])
    assert not topology_ok(old,new,[LineString([(1,-1),(1,.5)])]) # new crossing
    assert not topology_ok(old,new,[LineString([(1,.5),(1,1.5)])]) # lost crossing
    assert topology_ok(old,new,[LineString([(2,0),(3,0)])]) # pinned junction
    ring=[(58,54),(58.001,54),(58.001,54.001),(58,54.001),(58,54)]
    k=simplify_indices(ring,{0,4},10);assert k[0]==0 and k[-1]==4 and len(k)>=4
    log('Самопроверка: PASS — допуск, закреплённые точки, пересечения, кольцо')
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,default=Path('ural-water-merged/02-merged.gpkg'))
    p.add_argument('--output',type=Path,default=None)
    p.add_argument('--tolerance',type=float,default=10.)
    p.add_argument('--self-test',action='store_true');a=p.parse_args()
    if not math.isfinite(a.tolerance) or not 0<a.tolerance<=100:p.error('Допуск должен быть больше 0 и не больше 100 м')
    selftest()
    if not a.self_test:run(a.source,a.output or Path('ural-water-generalized-%gm'%a.tolerance),a.tolerance)
if __name__=='__main__':main()
