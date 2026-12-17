#!/usr/bin/env python3
"""Whole-Ural port of the accepted Inzer v2 cartographic metric. Standard library only."""
import argparse, collections as C, csv, datetime, hashlib, json, math, os
from pathlib import Path
from itertools import groupby
import shutil, sqlite3, sys, time, zipfile
from water_geometry import parts, distance, topology_xy
from gpkg_io import Writer
from rank_core import calculate
VERSION='ural-mac-inzer-v2-scc-rivers-headwaters-seam1'
KINDS=('river','stream','canal','ditch','drain')
def log(*a):print(time.strftime('%H:%M:%S'),*a,flush=True)
def save(path,value):
    tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8');tmp.replace(path)
def ro(path):return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
def records(source, *, include_streams=True):
    db=ro(source)
    try:
        meta=db.execute("select column_name,srs_id,z,m from gpkg_geometry_columns where table_name='lines__water_lines'").fetchone()
        if meta!=('_extract_geom',4326,0,0):raise ValueError('Expected 2D EPSG:4326 lines__water_lines._extract_geom; found '+repr(meta))
        fields = {row[1] for row in db.execute('pragma table_info(lines__water_lines)')}
        aware = 'basin_id' in fields
        intermittent_column = 'intermittent' if 'intermittent' in fields else 'NULL'
        start_column = 'original_start' if 'original_start' in fields else '1'
        stream_filter = "" if include_streams else " and waterway != 'stream'"
        basin_column = 'basin_id' if aware else 'NULL'
        sql = f"select _extract_fid,osm_id,name,waterway,_extract_geom,{basin_column},{intermittent_column},{start_column} from lines__water_lines where waterway in ('river','stream','canal','ditch','drain'){stream_filter} order by _extract_fid"
        for f,oid,name,kind,blob,basin_id,intermittent,original_start in db.execute(sql):
            scope = ('basin:'+basin_id if basin_id is not None else f'isolated:{f}') if aware else ''
            for p,cs in enumerate(parts(blob)):
                if len(cs)<2 or not all(math.isfinite(x) and math.isfinite(y) and -180<=x<=180 and -90<=y<=90 for x,y in cs):raise ValueError('Invalid coordinates '+str(f))
                yield f,oid,name,kind,p,cs,basin_id,scope,aware,intermittent,original_start
    finally:db.close()
def fingerprint(source):
    log('Проверка SHA-256 исходника…');h=hashlib.sha256()
    with source.open('rb') as f:
        for b in iter(lambda:f.read(8*1024*1024),b''):h.update(b)
    return {'version':VERSION,'sha256':h.hexdigest(),'size':source.stat().st_size}
def count_vertices(source,out):
    final=out/'vertices.sqlite'
    if final.exists():log('Этап 1: использую сохранённые вершины');return
    tmp=out/'vertices.partial.sqlite';tmp.unlink(missing_ok=True)
    db=sqlite3.connect(tmp);db.execute('pragma cache_size=-131072')
    db.execute('create table vertices(scope TEXT,x REAL,y REAL,n INTEGER NOT NULL,primary key(scope,x,y)) WITHOUT ROWID')
    count=0
    for f,oid,name,kind,p,cs,basin_id,scope,aware,intermittent,original_start in records(source, include_streams=False):
        db.executemany('insert into vertices values(?,?,?,1) on conflict(scope,x,y) do update set n=2',((scope,*topology_xy(p)) for p in cs));count+=1
        if count%5000==0:db.commit();log('Этап 1: частей',count)
    db.commit();db.close();tmp.replace(final)
def verify_geometry(source,path):
    db=ro(path);cur=iter(db.execute('select source_fid,part_no,start_vertex,end_vertex,geom from osm_segments order by source_fid,part_no,start_vertex'))
    row=next(cur,None);count=0
    for f,oid,name,kind,p,cs,basin_id,scope,aware,intermittent,original_start in records(source):
        rebuilt=[];end=0
        while row is not None and row[:2]==(f,p):
            _,_,start,stop,blob=row;seg=parts(blob)[0]
            if start!=end or len(seg)!=stop-start+1 or (rebuilt and rebuilt[-1]!=seg[0]):raise ValueError('Stored segment boundary mismatch')
            rebuilt.extend(seg if not rebuilt else seg[1:]);end=stop;row=next(cur,None)
        if rebuilt!=cs:raise ValueError('Stored geometry mismatch at '+str((f,p)))
        count+=1
    if row is not None:raise ValueError('Extra stored geometry')
    db.close();return count
FIELDS=[('source_fid','INTEGER'),('osm_id','TEXT'),('name','TEXT'),('waterway','TEXT'),('part_no','INTEGER'),('start_vertex','INTEGER'),('end_vertex','INTEGER'),('node_from','INTEGER'),('node_to','INTEGER'),('length_m','REAL'),('intermittent','TEXT'),('headwater_hint','INTEGER')]
def split(source,out):
    final=out/'segments.gpkg'
    if final.exists():log('Этап 2: использую сохранённые участки');return
    tmp=out/'segments.partial.gpkg';tmp.unlink(missing_ok=True);w=Writer(tmp)
    input_db=ro(source)
    have_outlets=input_db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stream_outlets'").fetchone() is not None
    counts=ro(out/'vertices.sqlite');counts.execute('pragma cache_size=-131072');nodes={};seam_sides={};river_seam_ends={};total=0;zero=0;streams=0
    for k,(f,oid,name,kind,p,cs,basin_id,scope,aware,intermittent,original_start) in enumerate(records(source),1):
        if k==1:
            w.layer('osm_segments',FIELDS + ([('basin_id','TEXT')] if aware else []))
        if kind=='stream':
            # Display-only: no vertex counts, junction splitting or graph metrics.
            # Synthetic endpoints are private to this row, including during print merge.
            streams+=1
            length=sum(distance(a,b) for a,b in zip(cs,cs[1:]));zero+=length==0
            w.put('osm_segments',cs,[f,oid,name,kind,p,0,len(cs)-1,-2*streams,-2*streams+1,length,intermittent,None]+([basin_id] if aware else []))
            total+=1
            if k%5000==0:w.db.commit();log('Этап 2: частей',k,'участков',total)
            continue
        hint=None
        if kind=='river' and original_start:
            has_stream = have_outlets and input_db.execute('SELECT 1 FROM stream_outlets WHERE x=? AND y=?',topology_xy(cs[0])).fetchone() is not None
            hint=2 if has_stream else 1
        start=0
        for j in range(1,len(cs)):
            if j==len(cs)-1 or counts.execute('select n from vertices where scope=? and x=? and y=?',(scope,*topology_xy(cs[j]))).fetchone()[0]>1:
                seg=cs[start:j+1];u=nodes.setdefault((scope,*topology_xy(seg[0])),len(nodes)+1);v=nodes.setdefault((scope,*topology_xy(seg[-1])),len(nodes)+1)
                for point,node,shift in ((seg[0],u,0),(seg[-1],v,2)):
                    if abs(point[0])==180.0:
                        side=1 if point[0]>0 else 2
                        seam_sides[node]=seam_sides.get(node,0)|side
                        if kind=='river':river_seam_ends[node]=river_seam_ends.get(node,0)|(side<<shift)
                length=sum(distance(a,b) for a,b in zip(seg,seg[1:]));zero+=length==0
                w.put('osm_segments',seg,[f,oid,name,kind,p,start,j,u,v,length,intermittent,hint if start==0 else None]+([basin_id] if aware else []));total+=1;start=j
        if k%5000==0:w.db.commit();log('Этап 2: частей',k,'участков',total)
    w.db.execute('create index segment_source on osm_segments(source_fid,part_no,start_vertex)')
    # Keep one topology node, but prevent a single print line from spanning the seam.
    w.db.execute('create table antimeridian_nodes(node_id INTEGER PRIMARY KEY,sides INTEGER NOT NULL)')
    w.db.executemany('insert into antimeridian_nodes values(?,?)',seam_sides.items())
    w.close();counts.close();input_db.close();del nodes
    log('Проверка обратной сборки записанной геометрии…');n=verify_geometry(source,tmp)
    save(out/'split-summary.json',{'segments':total,'source_parts':n,'display_only_stream_parts':streams,'zero_length_segments':zero,'antimeridian_shared_nodes':sum(s==3 for s in seam_sides.values()),'antimeridian_river_junctions':sum((s&9)==9 or (s&6)==6 for s in river_seam_ends.values()),'written_geometry_reassembly':'exact'})
    tmp.replace(final)
def rank(out):
    final=out/'01-ranked.gpkg'
    if final.exists() and (out/'summary.json').exists():log('Этап 3 уже завершён');return
    tmp=out/'ranked.partial.gpkg';tmp.unlink(missing_ok=True);shutil.copyfile(out/'segments.gpkg',tmp);db=sqlite3.connect(tmp)
    for name,typ in [('river_index','INTEGER'),('raw_index','INTEGER'),('upstream_unique_km','REAL'),('braid_id','INTEGER'),('index_raised','INTEGER'),('rank_status','TEXT')]:db.execute('alter table osm_segments add column '+name+' '+typ)
    db.execute("update osm_segments set rank_status='artificial_not_ranked'")
    aware = any(row[1]=='basin_id' for row in db.execute('pragma table_info(osm_segments)'))
    scope = "coalesce('basin:' || basin_id, 'isolated:' || source_fid)" if aware else "''"
    sql = f"select {scope} as scope,fid,node_from,node_to,length_m,headwater_hint from osm_segments where waterway='river' order by scope,fid"
    natural_count = braid_count = braid_segments = raised = 0
    histogram = C.Counter();headwater_counts=C.Counter()
    stats = C.Counter()
    log('Этап 3: уникальный вклад и локальные рукава')
    for _, grouped in groupby(db.execute(sql), key=lambda row: row[0]):
        rows=[];hints={}
        for _,f,u,v,length,hint in grouped:
            rows.append((f,u,v,length))
            if hint is not None:hints[f]=hint
        # Do not reseed branches, continuations or tributary junctions inside the river graph.
        river_in={v for _,_,v,_ in rows}
        seeds={f:hints[f] for f,u,_,_ in rows if u not in river_in and f in hints}
        headwater_counts.update(seeds.values())
        del river_in,hints
        metric,raw,ranks,bids,blocks,flags,counts=calculate(rows, seeds)
        db.executemany('update osm_segments set river_index=?,raw_index=?,upstream_unique_km=?,braid_id=?,index_raised=?,rank_status=? where fid=?',
            ((ranks[f],raw[f],metric[f]/1000,braid_count+bids[f] if f in bids else None,ranks[f]-raw[f],flags[f],f) for f in ranks))
        natural_count+=len(rows)
        braid_count+=len(blocks)
        braid_segments+=len(bids)
        raised+=sum(ranks[f]>raw[f] for f in ranks)
        histogram.update(ranks.values())
        stats.update(counts)
    streams=db.execute("update osm_segments set river_index=1,rank_status='stream_fixed_rank' where waterway='stream'").rowcount
    if not (natural_count or streams):raise ValueError('No natural waterways')
    db.execute("update gpkg_contents set last_change=strftime('%Y-%m-%dT%H:%M:%fZ','now')")
    db.commit()
    # Verify recorded transitions without expanding every incoming/outgoing pair.
    incoming={};outgoing={};bad=0;stored=0
    for f,u,v,i,m in db.execute("select fid,node_from,node_to,river_index,upstream_unique_km from osm_segments where waterway='river'"):
        if i<1 or m<0 or not math.isfinite(m):raise AssertionError('Invalid stored rank')
        incoming[v]=max(incoming.get(v,0),i);outgoing[u]=min(outgoing.get(u,i),i);stored+=1
    bad=sum(incoming[n]>outgoing[n] for n in incoming.keys()&outgoing.keys())
    if bad or stored!=natural_count:raise AssertionError('Stored hierarchy QA failed')
    if db.execute('pragma quick_check').fetchone()[0]!='ok':raise AssertionError('GPKG integrity failed')
    other=ro(out/'segments.gpkg')
    for a,b in zip(other.execute('select fid,geom from osm_segments order by fid'),db.execute('select fid,geom from osm_segments order by fid')):
        if a!=b:raise AssertionError('Ranking modified geometry')
    other.close()
    controls=('Нарка','Малый Инзер','Большой Инзер','Инзер','Обь','Урал','Кама','Белая','Иртыш','Печора','Уфа','Сакмара','Тшугор')
    columns='fid,source_fid,osm_id,name,length_m,river_index,raw_index,upstream_unique_km,braid_id,index_raised,rank_status'
    with (out/'control-rivers.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(columns.split(','));w.writerows(db.execute('select '+columns+' from osm_segments where name in ('+','.join('?' for _ in controls)+') order by name,fid',controls))
    with (out/'cycle-review.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(columns.split(','));w.writerows(db.execute('select '+columns+" from osm_segments where rank_status in ('cycle_component','downstream_of_cycle') order by fid"))
    db.close()
    stats = dict(stats)
    stats.update({'version':VERSION,'natural_segments':natural_count,'fixed_rank_streams':streams,'headwater_start_ranks':dict(sorted(headwater_counts.items())),'braid_blocks':braid_count,'braid_segments':braid_segments,'raised_segments':raised,'index_histogram':dict(sorted(histogram.items())),'stored_transition_violations':bad,'geometry_unchanged_by_ranking':True,'status':'COMPUTED_REQUIRES_MAP_REVIEW','limitations':['Cartographic unique upstream length, not discharge or river hierarchy by distance to sea.','OSM coordinate order retained; no independent direction verification.','HydroRIVERS not used in this pass.','Exact XY junctions only; no snapping or waterbody bridges; grade separation not resolved.','Cycle interior counted once per SCC; affected downstream values flagged.','Streams are fixed at rank 1 and do not enter the directed graph.','Artificial lines exported but not included in natural-river accumulation.','Only lines are exported; water polygons remain in the source GPKG.','No generalization.']})
    tmp.replace(final);save(out/'summary.json',stats)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',type=Path,default=Path('ural-water-new.gpkg'));p.add_argument('--output',type=Path,default=Path('ural-water-mac-result'));a=p.parse_args()
    source=a.source.resolve();out=a.output.resolve()
    if not source.is_file():p.error('Нет исходника: '+str(source))
    if Path(str(source)+'-wal').exists():p.error('Исходник имеет WAL: закройте редактирование и сохраните изменения перед запуском')
    out.mkdir(parents=True,exist_ok=True)
    if source.is_relative_to(out):p.error('Исходник должен находиться вне папки результата')
    lock=out/'.running.lock'
    try:fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    except FileExistsError:p.error('Есть блокировка '+str(lock)+'. Если прошлый процесс аварийно завершён, удалите только этот файл и повторите запуск.')
    os.write(fd,str(os.getpid()).encode());os.close(fd)
    try:
        ident=fingerprint(source);manifest=out/'input.json'
        if manifest.exists():
            if json.loads(manifest.read_text())!=ident:raise ValueError('Исходник или версия изменились: задайте новую папку --output')
        elif any(out.glob('*.gpkg')) or any(out.glob('*.sqlite')):raise ValueError('Папка содержит данные без паспорта: задайте новую --output')
        else:save(manifest,ident)
        log('Свободно на диске: %.1f ГиБ'%(shutil.disk_usage(out).free/2**30))
        count_vertices(source,out);split(source,out);rank(out)
        with zipfile.ZipFile(out/'ural-water-report.zip','w',zipfile.ZIP_DEFLATED) as z:
            for name in ('input.json','split-summary.json','summary.json','control-rivers.csv','cycle-review.csv'):z.write(out/name,name)
        (out/'FAILED.txt').unlink(missing_ok=True)
        log('Готово:',out/'01-ranked.gpkg');log('Пришлите:',out/'ural-water-report.zip')
    except BaseException as e:
        (out/'FAILED.txt').write_text(repr(e)+'\nНезавершённый запуск. Повторите ту же команду.\n',encoding='utf8');raise
    finally:lock.unlink(missing_ok=True)
if __name__=='__main__':main()
