"""Minute buckets for rolling 24-hour tile totals. Contains no request paths."""
import json
from pathlib import Path
import tempfile


CATEGORIES = ("401","404","499","503","4xx","5xx","unknown")


def category(code):
    if code is None:
        return "unknown"
    if code in (401,404,499,503):
        return str(code)
    return "5xx" if code>=500 else "4xx"


def codes(statuses):
    result = {}
    for status in statuses:
        if status>=400:
            key=category(status)
            result[key]=result.get(key,0)+1
    return result


def valid_codes(counts,errors):
    return (isinstance(counts,dict) and set(counts)<=set(CATEGORIES)
            and all(type(n) is int and n>=0 for n in counts.values())
            and sum(counts.values())==errors)


class Day:
    def __init__(self, path=None):
        self.path = path
        self.buckets = {}
        self.last = 0
        if path:
            try:
                rows = json.loads(path.read_text())
                for k,v in rows.items():
                    if not isinstance(v,list) or not all(type(n)==int for n in v):
                        continue
                    if len(v)==4:  # Previous version recorded only the error count.
                        v = v + [0]*(len(CATEGORIES)-1) + [v[2]]
                    if len(v)==4+len(CATEGORIES) and sum(v[4:])==v[2]:
                        self.buckets[int(k)]=v
            except (OSError,ValueError,TypeError,AttributeError):
                self.buckets = {}

    def add(self, stamp, hit, error, size=0, code=None):
        row = self.buckets.setdefault(int(stamp//60), [0]*(4+len(CATEGORIES)))
        row[0]+=1
        row[1]+=int(hit)
        row[2]+=int(error)
        if error:
            row[4+CATEGORIES.index(category(code))]+=1
        if hit:
            row[3] = row[3]+size if min(row[3],size)>=0 else -1

    def snapshot(self, now):
        minute = int(now//60)
        self.buckets = {k:v for k,v in self.buckets.items() if minute-1440 < k <= minute}
        values = list(self.buckets.values())
        counts = {key:sum(r[i] for r in values) for i,key in enumerate(CATEGORIES,4)}
        return dict(codes={key:n for key,n in counts.items() if n},total=sum(r[0] for r in values), hits=sum(r[1] for r in values),
                    errors=sum(r[2] for r in values),
                    saved=-1 if any(r[3]<0 for r in values) else sum(r[3] for r in values))

    def persist(self, now, force=False):
        if self.path and (force or now-self.last>=30):
            with tempfile.NamedTemporaryFile("w",dir=self.path.parent,delete=False) as f:
                json.dump(self.buckets,f)
            Path(f.name).replace(self.path)
            self.last=now
