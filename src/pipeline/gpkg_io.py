import time
import sqlite3,struct
from water_geometry import parts, distance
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
