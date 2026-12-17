#!/usr/bin/env python3
"""Merge consecutive print lines without recalculating indices. Python 3.9+."""
import argparse,collections as C,datetime,json,hashlib,os,sys,time,zipfile
from pathlib import Path
import math,struct
from water_geometry import topology_xy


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


def chains(rows, seam_nodes=()):
    # fid, node_from, node_to, name, waterway, river_index
    incoming=C.defaultdict(list);outgoing=C.defaultdict(list)
    indeg=C.Counter();outdeg=C.Counter();byid={}
    for r in rows:
        f,u,v,name,kind,idx,*extra=r
        if f in byid:raise ValueError('Duplicate fid')
        byid[f]=r;key=(name,kind,idx,*extra)
        incoming[(v,key)].append(f);outgoing[(u,key)].append(f)
        indeg[v]+=1;outdeg[u]+=1
    nxt={};prev={}
    for (node,key),ins in incoming.items():
        outs=outgoing.get((node,key),[])
        if node in seam_nodes or len(ins)!=1 or len(outs)!=1:continue
        if not (key[0] or '').strip() and (indeg[node]!=1 or outdeg[node]!=1):continue
        a,b=ins[0],outs[0]
        if a!=b:nxt[a]=b;prev[b]=a
    seen=set()
    def walk(start):
        result=[];f=start
        while f not in seen:
            seen.add(f);result.append(f)
            if f not in nxt:break
            f=nxt[f]
        return result
    for f in sorted(byid):
        if f not in prev and f not in seen:yield walk(f)
    # Remaining components are unambiguous closed chains.
    for f in sorted(byid):
        if f not in seen:yield walk(f)

def ro(path):return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
def digest_coords(cs):
    h=hashlib.sha256()
    for p in cs:h.update(struct.pack('<dd',*p))
    return h.hexdigest()
def merge(source,out):
    source=Path(source).resolve();out=Path(out).resolve()
    if not source.is_file():raise ValueError('Нет исходника: '+str(source))
    if Path(str(source)+'-wal').exists():raise ValueError('Закройте редактирование исходника и сохраните изменения (найден WAL)')
    db=ro(source);db.execute('BEGIN')
    meta=db.execute("select column_name,geometry_type_name,srs_id,z,m from gpkg_geometry_columns where table_name='osm_segments'").fetchone()
    if meta!=('geom','LINESTRING',4326,0,0):raise ValueError('Ожидается 2D EPSG:4326 osm_segments: '+repr(meta))
    aware = any(row[1]=='basin_id' for row in db.execute('pragma table_info(osm_segments)'))
    intermittent_column = 'intermittent' if any(r[1]=='intermittent' for r in db.execute('pragma table_info(osm_segments)')) else 'NULL'
    rows=list(db.execute(f'select fid,node_from,node_to,name,waterway,river_index,{intermittent_column} from osm_segments order by fid'))
    if not rows:raise ValueError('Пустой слой')
    seam_nodes = set()
    if db.execute("select 1 from sqlite_master where type='table' and name='antimeridian_nodes'").fetchone():
        seam_nodes = {r[0] for r in db.execute('select node_id from antimeridian_nodes')}
    for f,u,v,name,kind,idx,_ in rows:
        if u is None or v is None or kind is None:raise ValueError('Missing topology/type')
        if idx is not None and (not isinstance(idx,int) or idx<1):raise ValueError('Invalid index')
        if kind in ('river','stream') and idx is None:raise ValueError('Natural river has no index')
    # Make one new result directory: no overwrites of source or earlier runs.
    out.mkdir(parents=True,exist_ok=False)
    tmp=out/'merged.partial.gpkg';final=out/'02-merged.gpkg'
    try:
        log('Исходных участков:',len(rows));byid={r[0]:r for r in rows}
        w=Writer(tmp)
        fields=[('name','TEXT'),('waterway','TEXT'),('river_index','INTEGER'),('segment_count','INTEGER'),('length_m','REAL'),('node_from','INTEGER'),('node_to','INTEGER'),('closed','INTEGER'),('rank_statuses','TEXT'),('intermittent','TEXT')]
        if aware:
            fields.append(('basin_id','TEXT'))
        w.layer('water_lines_merged',fields)
        w.db.execute('''create table merge_members(source_segment_id INTEGER PRIMARY KEY,merged_id INTEGER NOT NULL,sequence_no INTEGER NOT NULL,start_vertex INTEGER NOT NULL,end_vertex INTEGER NOT NULL,source_fid INTEGER,osm_id TEXT,coord_sha256 TEXT NOT NULL,rank_status TEXT,UNIQUE(merged_id,sequence_no))''')
        w.db.execute("insert into gpkg_contents(table_name,data_type,identifier,description) values('merge_members','attributes','merge_members','Original segment membership; zero-based inclusive vertex offsets')")
        w.db.execute('''create table merge_run(key TEXT PRIMARY KEY,value TEXT)''')
        node_coords={};nsource=0;input_vertices=0;output_vertices=0;merged_count=0;max_chain=0
        histogram=C.Counter();before=C.Counter();after=C.Counter()
        for r in rows:before[r[5]]+=1
        for ids in chains(rows, seam_nodes):
            merged_count+=1;coords=[];members=[];statuses=set();length=0.0
            f,u,_,name,kind,idx,intermittent=byid[ids[0]]
            for seq,f in enumerate(ids):
                r=byid[f]
                if r[3:]!=(name,kind,idx,intermittent):raise AssertionError('Mixed name/type/index')
                blob,source_fid,oid,l,status=db.execute('select geom,source_fid,osm_id,length_m,rank_status from osm_segments where fid=?',(f,)).fetchone()
                ps=parts(blob)
                if len(ps)!=1 or len(ps[0])<2:raise ValueError('Expected nonempty single LineString')
                cs=ps[0]
                if not all(math.isfinite(x) and math.isfinite(y) for x,y in cs):raise ValueError('Nonfinite coordinate')
                for node,xy in ((r[1],cs[0]),(r[2],cs[-1])):
                    if node in seam_nodes:xy=topology_xy(xy)
                    if node_coords.setdefault(node,xy)!=xy:raise ValueError('Node coordinates inconsistent: '+str(node))
                if coords and coords[-1]!=cs[0]:raise AssertionError('Geometry gap')
                start=len(coords)-1 if coords else 0
                coords.extend(cs[1:] if coords else cs)
                if l is None or not math.isfinite(l) or l<0:raise ValueError('Invalid length')
                length+=l;statuses.add(status);input_vertices+=len(cs);nsource+=1
                members.append((f,merged_count,seq,start,len(coords)-1,source_fid,oid,digest_coords(cs),status))
            basin_values = []
            if aware:
                basin_values = db.execute(
                    'SELECT basin_id FROM osm_segments WHERE fid=?',(ids[0],)
                ).fetchone()
            w.put('water_lines_merged',coords,[name,kind,idx,len(ids),length,u,byid[ids[-1]][2],int(coords[0]==coords[-1]),json.dumps(sorted(statuses,key=lambda x:x or ''),ensure_ascii=False),intermittent]+list(basin_values))
            w.db.executemany('insert into merge_members values(?,?,?,?,?,?,?,?,?)',members)
            output_vertices+=len(coords);histogram[len(ids)]+=1;after[idx]+=1;max_chain=max(max_chain,len(ids))
            if merged_count%5000==0:w.db.commit();log('Записано линий:',merged_count,'учтено участков:',nsource)
        if nsource!=len(rows):raise AssertionError('Missing source segments')
        w.db.executemany('insert into merge_run values(?,?)',[('version','merge-v1'),('source',str(source)),('source_count',str(len(rows))),('rule','exact name,type,index,intermittent; unique directed continuation; unnamed total degree 1/1')])
        w.close();log('Проверка записанных геометрий и индексов…')
        check=ro(tmp);verified=0
        for fid,blob,name,kind,idx,count,intermittent in check.execute('select fid,geom,name,waterway,river_index,segment_count,intermittent from water_lines_merged order by fid'):
            cs=parts(blob)[0];last=0;n=0
            for f,seq,start,end,h in check.execute('select source_segment_id,sequence_no,start_vertex,end_vertex,coord_sha256 from merge_members where merged_id=? order by sequence_no',(fid,)):
                if seq!=n or start!=last or end<=start:raise AssertionError('Bad membership offsets')
                if byid[f][3:]!=(name,kind,idx,intermittent):raise AssertionError('Stored classification changed')
                if digest_coords(cs[start:end+1])!=h:raise AssertionError('Stored source geometry changed')
                last=end;n+=1;verified+=1
            if n!=count or last!=len(cs)-1:raise AssertionError('Extra/missing geometry')
        if verified!=len(rows):raise AssertionError('Coverage failure')
        if check.execute('pragma quick_check').fetchone()[0]!='ok':raise AssertionError('Integrity failure')
        check.close();db.close()
        summary={'status':'PASS','input_segments':nsource,'output_lines':merged_count,'reduction_percent':round(100*(1-merged_count/nsource),2),'input_vertices':input_vertices,'output_vertices':output_vertices,'removed_duplicate_join_vertices':input_vertices-output_vertices,'max_segments_per_line':max_chain,'verified_segments':verified,'indices_preserved':True,'source_vertex_sequences_preserved':True,'chain_size_histogram':dict(sorted(histogram.items())),'counts_by_index':[{'river_index':i,'before':before[i],'after':after[i]} for i in sorted(before,key=lambda x:-1 if x is None else x)],'source':str(source),'notes':['No index recalculation, snapping, direction reversal or generalization.','Exact name matching; disconnected namesakes stay separate.','Ambiguous same-key junctions stop merging. Unnamed lines require total degree 1 in / 1 out.','Artificial waterways preserve NULL index.','Bridge/tunnel and diagnostic differences do not split print chains.','merge_members preserves source identity and every join vertex for later generalization.','Only osm_segments is processed; source water polygons and other layers are not copied.']}
        tmp.replace(final)
        (out/'merge-summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')
        with zipfile.ZipFile(out/'water-merge-report.zip','w',zipfile.ZIP_DEFLATED) as z:z.write(out/'merge-summary.json','merge-summary.json')
        log('Готово:',final);log('Линий:',nsource,'→',merged_count,'; сокращение',summary['reduction_percent'],'%')
        return summary
    except BaseException as exc:
        db.close();(out/'FAILED.txt').write_text(repr(exc),encoding='utf8');raise

def selftest():
    def groups(rs):return {tuple(c) for c in chains(rs)}
    a=lambda f,u,v,n='Белая',i=4,k='river':(f,u,v,n,k,i)
    assert groups([a(1,0,1),a(2,1,2),a(3,8,9)])=={(1,2),(3,)}
    assert groups([a(1,0,1),a(2,1,2,i=5)])=={(1,),(2,)}
    assert groups([a(1,0,1),a(2,1,2),a(3,8,1,'Приток')])=={(1,2),(3,)}
    assert groups([a(1,0,1),a(2,1,2),a(3,1,3)])=={(1,),(2,),(3,)}
    assert groups([a(1,0,2),a(2,1,2),a(3,2,3)])=={(1,),(2,),(3,)}
    assert groups([a(1,0,1,None),a(2,1,2,None),a(3,8,1,'Приток')])=={(1,),(2,),(3,)}
    assert groups([a(1,0,1,None),a(2,1,2,None)])=={(1,2)}
    assert groups([a(1,0,1),a(2,2,1)])=={(1,),(2,)}
    assert groups([a(1,0,1),a(2,1,0)])=={(1,2)}
    assert groups([a(1,0,0)])=={(1,)}
    assert groups([a(1,0,1),a(2,1,2,k='stream')])=={(1,),(2,)}
    assert groups([a(1,0,1,i=None,k='canal'),a(2,1,2,i=None,k='canal')])=={(1,2)}
    log('Самопроверка: PASS (12 вариантов соединений)')
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,default=Path('ural-water-mac-result/ural-water-ranked.gpkg'))
    p.add_argument('--output',type=Path,default=Path('ural-water-merged'))
    p.add_argument('--self-test',action='store_true');a=p.parse_args();selftest()
    if not a.self_test:merge(a.source,a.output)
if __name__=='__main__':main()
