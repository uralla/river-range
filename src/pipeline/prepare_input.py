import collections,hashlib,json,math,re,sqlite3,struct
from pathlib import Path
from shapely import wkb
from pyproj import CRS, Transformer
from gpkg_io import Writer
from water_geometry import topology_xy, wrap_line
KINDS=('river','stream','canal','ditch','drain')
def qi(s):return '"'+s.replace('"','""')+'"'
_HSTORE_PAIR=re.compile(r'"((?:[^"\\]|\\.)*)"\s*=>\s*"((?:[^"\\]|\\.)*)"', re.S)
_HSTORE_ESCAPE=re.compile(r'\\(["\\])')
def read_tags(s):
    if not s:return {}
    if isinstance(s,bytes):s=s.decode('utf8')
    if s.lstrip().startswith('{'):
        v=json.loads(s)
        return v if isinstance(v,dict) else {}
    # GDAL's HSTORE permits literal newlines and tabs in quoted values.
    # It escapes quotes and backslashes, not JSON control characters.
    return {
        _HSTORE_ESCAPE.sub(r'\1', match[1]): _HSTORE_ESCAPE.sub(r'\1', match[2])
        for match in _HSTORE_PAIR.finditer(s)
    }
def choose_layer(source,requested=None):
    db=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)
    layers=list(db.execute('select table_name,column_name,geometry_type_name,srs_id,z,m from gpkg_geometry_columns'))
    candidates=[]
    for r in layers:
        fields={x[1] for x in db.execute('pragma table_info('+qi(r[0])+')')}
        if r[2].upper() in ('LINESTRING','MULTILINESTRING','GEOMETRY','GEOMETRYCOLLECTION') and ('waterway' in fields or 'other_tags' in fields):candidates.append(r)
    db.close()
    if requested:
        matched=[r for r in candidates if r[0]==requested]
        if not matched:raise ValueError('Слой --layer не найден или не содержит waterway/other_tags. Доступны: '+', '.join(r[0] for r in layers))
        return matched[0]
    # Known extraction has review relation layers which duplicate main geometry.
    primary=[r for r in candidates if r[0]=='lines__water_lines']
    if primary:return primary[0]
    candidates=[r for r in candidates if 'relation' not in r[0].lower()]
    if len(candidates)==1:return candidates[0]
    raise ValueError('Не удалось однозначно выбрать основной водный линейный слой. Укажите --layer. Кандидаты: '+', '.join(r[0] for r in candidates))
def split_lines(g):
    if g.is_empty:return
    if g.geom_type=='LineString':yield list(g.coords)
    elif g.geom_type in ('MultiLineString','GeometryCollection'):
        for p in g.geoms:yield from split_lines(p)
    else:raise ValueError('Неподдерживаемая геометрия выбранного водотока: '+g.geom_type)
def normalize(source,out,layer,basins=None):
    source=Path(source);out=Path(out);out.mkdir(parents=True,exist_ok=False)
    db=sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True);db.execute('BEGIN')
    table,geom,gt,srs,z,m=layer
    schema=list(db.execute('pragma table_info('+qi(table)+')'))
    fields={r[1] for r in schema};primary=[r[1] for r in schema if r[5]]
    if len(primary)!=1:raise ValueError('Требуется один первичный ключ GPKG')
    pk=primary[0]
    definition=db.execute('select definition,organization,organization_coordsys_id from gpkg_spatial_ref_sys where srs_id=?',(srs,)).fetchone()
    if definition is None:raise ValueError('Нет CRS исходного слоя')
    try:
        crs=CRS.from_wkt(definition[0])
    except Exception:
        if definition[1].upper()!='EPSG':raise ValueError('CRS не определена; назначьте правильную CRS исходнику')
        crs=CRS.from_epsg(definition[2])
    target=CRS.from_epsg(4326);transform=None if crs.equals(target,ignore_axis_order=True) else Transformer.from_crs(crs,target,always_xy=True,allow_ballpark=False)
    w=Writer(out/'input-water.gpkg')
    attributes = [('osm_id','TEXT'),('name','TEXT'),('waterway','TEXT'),('intermittent','TEXT'),('original_start','INTEGER')]
    if basins is not None:
        attributes += [('basin_id','TEXT'),('basin_issue','TEXT')]
        w.db.execute('CREATE TABLE basin_review(source_fid INTEGER, osm_id TEXT, issue TEXT, piece_count INTEGER)')
        w.db.execute("INSERT INTO gpkg_contents(table_name,data_type,identifier) VALUES('basin_review','attributes','basin_review')")
    w.layer('lines__water_lines',attributes)
    w.db.execute('CREATE TABLE stream_outlets(x REAL,y REAL,PRIMARY KEY(x,y)) WITHOUT ROWID')
    basin_stats = collections.Counter()
    def column(name):return qi(name) if name in fields else 'NULL'
    sql='select '+','.join([qi(pk),column('osm_id'),column('name'),column('waterway'),column('intermittent'),column('other_tags'),qi(geom)])+' from '+qi(table)+' order by '+qi(pk)
    kept=scanned=parts_count=vertices=wrapped=0;kinds=collections.Counter();dig=hashlib.sha256()
    for fid,oid,name,kind,intermittent,other,blob in db.execute(sql):
        scanned+=1
        tags=read_tags(other) if other and (not kind or name is None or intermittent is None) else {}
        kind=kind or tags.get('waterway')
        if kind not in KINDS:continue
        name=name if name is not None else tags.get('name');kept+=1
        intermittent=intermittent if intermittent is not None else tags.get('intermittent')
        if not blob or blob[:2]!=b'GP':raise ValueError('Повреждённая геометрия FID '+str(fid))
        env=(blob[3]>>1)&7
        if env>4:raise ValueError('Invalid GPKG envelope')
        g=wkb.loads(bytes(blob[8+[0,32,48,48,64][env]:]))
        n=0
        for cs in split_lines(g):
            n+=1
            xy=[(float(p[0]),float(p[1])) for p in cs]
            if transform:
                xx,yy=transform.transform([p[0] for p in xy],[p[1] for p in xy],errcheck=True);xy=list(zip(xx,yy))
            if len(xy)<2 or not all(math.isfinite(x) and math.isfinite(y) and -180<=x<=180 and -90<y<90 for x,y in xy):raise ValueError('Некорректные координаты FID '+str(fid))
            if not any(xy[j]!=xy[0] for j in range(1,len(xy))):raise ValueError('Нулевая геометрия FID '+str(fid))
            osm_id = str(oid if oid is not None else fid)
            if kind=='stream':
                w.db.execute('INSERT OR IGNORE INTO stream_outlets VALUES(?,?)',topology_xy(xy[-1]))
            crosses = any(abs(a[0]-b[0]) > 180 for a,b in zip(xy,xy[1:]))
            chunks = list(wrap_line(xy)) if crosses else [xy]
            if not chunks:raise ValueError('Нулевая геометрия на 180° FID '+str(fid))
            wrapped += crosses
            pieces = [(part,None,None) for part in chunks] if basins is None else [
                piece for part in chunks for piece in basins.split(part)]
            if basins is not None and len(pieces)>1:
                basin_stats['split_lines'] += 1
                w.db.execute('INSERT INTO basin_review VALUES(?,?,?,?)',(fid,osm_id,'split',len(pieces)))
            for coordinates, basin_id, issue in pieces:
                values = [osm_id,name,kind,intermittent,int(topology_xy(coordinates[0])==topology_xy(xy[0]))]
                if basins is not None:
                    values += [basin_id,issue]
                    basin_stats[issue or 'assigned_pieces'] += 1
                if issue:
                    w.db.execute('INSERT INTO basin_review VALUES(?,?,?,?)',(fid,osm_id,issue,len(pieces)))
                w.put('lines__water_lines',coordinates,values)
                parts_count+=1;vertices+=len(coordinates);kinds[kind]+=1
        if not n:raise ValueError('Пустой водоток FID '+str(fid))
        if kept%10000==0:w.db.commit();print('Подготовка: водотоков',kept,'прочитано',scanned,flush=True)
    if not parts_count:raise ValueError('В выбранном слое нет поддерживаемых водотоков')
    if not (kinds['river'] or kinds['stream']):raise ValueError('В выбранном слое нет рек или ручьёв')
    w.db.execute('alter table lines__water_lines rename column fid to _extract_fid')
    w.db.execute('alter table lines__water_lines rename column geom to _extract_geom')
    w.db.execute("update gpkg_geometry_columns set column_name='_extract_geom'")
    w.close();db.close()
    summary={'source':str(source),'layer':table,'source_crs':crs.to_string(),'reprojected':transform is not None,'source_features_scanned':scanned,'water_features':kept,'line_parts':parts_count,'antimeridian_wrapped_parts':wrapped,'vertices':vertices,'waterway_counts':dict(kinds),'xy_only':True,'relations_geometry_added':False,'polygons_included':False,'note':'Geometries and direction come from OSM. No snapping, HydroRIVERS matching or river index transfer.'}
    if basins is not None:
        if not basin_stats['assigned_pieces']:
            raise ValueError('Границы HydroBASINS не покрывают ни одного участка')
        summary['basin_review'] = dict(basin_stats)
    (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')
    return summary

def hydro_inventory(root):
    result=[]
    # Known HydroRIVERS SHP packs, including arbitrary nested folder names.
    for p in sorted(Path(root).rglob('*.shp')):
        if 'hydrorivers' not in p.name.lower() or not p.is_file():continue
        peers={x.suffix.lower():x for x in p.parent.iterdir() if x.is_file() and x.stem.lower()==p.stem.lower()}
        item={'path':str(p),'used_in_index':False};missing=[s for s in ('.dbf','.shx','.prj') if s not in peers]
        item['missing']=missing
        if not missing:
            try:
                with peers['.dbf'].open('rb') as f:
                    header=f.read(32);n,hlen,rlen=struct.unpack_from('<IHH',header,4);fields=[]
                    while f.tell()<hlen:
                        b=f.read(32)
                        if not b or b[0]==13:break
                        fields.append(b[:11].split(b'\0')[0].decode('ascii'))
                item.update(records=n,fields=fields,required_fields_present=all(x in fields for x in ('HYRIV_ID','NEXT_DOWN')),crs=CRS.from_wkt(peers['.prj'].read_text()).to_string())
                item['status']='metadata_ok' if item['required_fields_present'] else 'missing_fields'
            except Exception as exc:item.update(status='metadata_error',error=str(exc))
        else:item['status']='incomplete'
        result.append(item)
    return {'used_in_index':False,'purpose':'Inventory only; accepted index algorithm uses original OSM network.','datasets':result}
