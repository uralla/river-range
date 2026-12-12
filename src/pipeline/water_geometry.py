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

