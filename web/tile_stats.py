"""Minute buckets for rolling 24-hour tile totals. Contains no request paths."""
import json
from pathlib import Path
import tempfile


class Day:
    def __init__(self, path=None):
        self.path = path
        self.buckets = {}
        self.last = 0
        if path:
            try:
                rows = json.loads(path.read_text())
                self.buckets = {int(k):v for k,v in rows.items()
                                if isinstance(v,list) and len(v)==4 and all(type(n)==int for n in v)}
            except (OSError,ValueError,TypeError,AttributeError):
                self.buckets = {}

    def add(self, stamp, hit, error, size=0):
        row = self.buckets.setdefault(int(stamp//60), [0,0,0,0])
        row[0]+=1
        row[1]+=int(hit)
        row[2]+=int(error)
        if hit:
            row[3] = row[3]+size if min(row[3],size)>=0 else -1

    def snapshot(self, now):
        minute = int(now//60)
        self.buckets = {k:v for k,v in self.buckets.items() if minute-1440 < k <= minute}
        values = list(self.buckets.values())
        return dict(total=sum(r[0] for r in values), hits=sum(r[1] for r in values),
                    errors=sum(r[2] for r in values),
                    saved=-1 if any(r[3]<0 for r in values) else sum(r[3] for r in values))

    def persist(self, now, force=False):
        if self.path and (force or now-self.last>=30):
            with tempfile.NamedTemporaryFile("w",dir=self.path.parent,delete=False) as f:
                json.dump(self.buckets,f)
            Path(f.name).replace(self.path)
            self.last=now
