import collections as C, math

def finish(rows,metric,headwaters=None):
    nodes={n for f,u,v,l in rows for n in (u,v)}
    # Cyclic blocks use computational SEGMENTS, never whole source FIDs.
    und=C.defaultdict(list)
    for i,(fid,u,v,l) in enumerate(rows):und[u].append(i);und[v].append(i)
    disc={};low={};parent_edge={};clock=0;estack=[];blocks=[]
    for start in nodes:
        if start in disc:continue
        disc[start]=low[start]=clock;clock+=1;stack=[(start,0)]
        while stack:
            u,k=stack[-1]
            if k<len(und[u]):
                e=und[u][k];stack[-1]=(u,k+1)
                if parent_edge.get(u)==e:continue
                _,a,b,_=rows[e];v=b if u==a else a
                if v==u:continue
                if v not in disc:
                    parent_edge[v]=e;disc[v]=low[v]=clock;clock+=1;estack.append(e);stack.append((v,0))
                elif disc[v]<disc[u]:low[u]=min(low[u],disc[v]);estack.append(e)
            else:
                stack.pop();e=parent_edge.get(u)
                if e is not None:
                    _,a,b,_=rows[e];p=b if u==a else a;low[p]=min(low[p],low[u])
                    if low[u]>=disc[p]:
                        block=[]
                        while True:
                            z=estack.pop();block.append(z)
                            if z==e:break
                        if len(block)>1:blocks.append(block)
    raw={f:1+max(0,math.floor(math.log2(max(value/1000,1)))) for f,value in metric.items()}
    # Only the first river segment uses the headwater rule; unique length remains intact.
    if headwaters:raw.update(headwaters)
    ranks=raw.copy();block_ids={}
    for k,block in enumerate(blocks,1):
        value=max(raw[rows[i][0]] for i in block)
        for i in block:ranks[rows[i][0]]=value;block_ids[rows[i][0]]=k
    # Continuity constraints plus block equality. Record every forced raise.
    incoming=C.defaultdict(list);outgoing=C.defaultdict(list)
    for f,u,v,l in rows:incoming[v].append(f);outgoing[u].append(f)
    follow=C.defaultdict(set)
    for n in nodes:
        for a in incoming[n]:follow[a].update(outgoing[n])
    for block in blocks:
        fs=[rows[i][0] for i in block]
        # A bidirectional star implements block equality without O(k²) edges.
        a=fs[0]
        for b in fs[1:]:follow[a].add(b);follow[b].add(a)
    q=C.deque(ranks);queued=set(q)
    while q:
        a=q.popleft();queued.remove(a)
        for b in follow[a]:
            if ranks[b]<ranks[a]:
                ranks[b]=ranks[a]
                if b not in queued:queued.add(b);q.append(b)
    violations=[(a,b) for n in nodes for a in incoming[n] for b in outgoing[n] if ranks[a]>ranks[b]]
    if violations:raise AssertionError(violations[:10])
    if any(len({ranks[rows[i][0]] for i in block})!=1 for block in blocks):raise AssertionError('Braid mismatch')
    return metric,raw,ranks,block_ids,[[rows[i][0] for i in b] for b in blocks]

def calculate(rows, headwaters=None):
    """Exact edge ancestry; SCC interior counted once, marked downstream."""
    adj=C.defaultdict(list); rev=C.defaultdict(list); nodes=set()
    for i,(f,u,v,l) in enumerate(rows):
        if not math.isfinite(l) or l<0: raise ValueError('Invalid length')
        adj[u].append(v);rev[v].append(u);nodes.update((u,v))
    seen=set(); order=[]
    for root in sorted(nodes):
        if root in seen:continue
        seen.add(root);stack=[(root,iter(adj[root]))]
        while stack:
            u,it=stack[-1];v=next(it,None)
            if v is None:order.append(u);stack.pop()
            elif v not in seen:seen.add(v);stack.append((v,iter(adj[v])))
    comp={};sizes=[]
    for root in reversed(order):
        if root in comp:continue
        c=len(sizes);comp[root]=c;stack=[root];n=0
        while stack:
            u=stack.pop();n+=1
            for v in rev[u]:
                if v not in comp:comp[v]=c;stack.append(v)
        sizes.append(n)
    del adj,rev,seen,order
    adj=C.defaultdict(list);internal=C.defaultdict(list);degree=C.Counter()
    for i,(f,u,v,l) in enumerate(rows):
        a,b=comp[u],comp[v]
        if a==b:internal[a].append(i)
        else:adj[a].append(i);degree[b]+=1
    queue=C.deque(c for c in range(len(sizes)) if not degree[c])
    ancestors={};mass={};metric={};tainted=set();flags={};processed=0
    lengths=[r[3] for r in rows]
    def weight(bits):
        value=0.0
        while bits:
            low=bits & -bits;value+=lengths[low.bit_length()-1];bits-=low
        return value
    while queue:
        c=queue.popleft();processed+=1;bits=ancestors.pop(c,0);base=mass.pop(c,0)
        cycle=bool(internal[c]); affected=cycle or c in tainted
        for i in internal[c]:bits |= 1<<i;base+=lengths[i]
        for i in internal[c]:metric[rows[i][0]]=base;flags[rows[i][0]]='cycle_component'
        for i in adj[c]:
            f,u,v,l=rows[i];d=comp[v];value=base+l;metric[f]=value
            flags[f]='downstream_of_cycle' if affected else 'normal'
            contribution=bits|(1<<i);old=ancestors.get(d,0)
            mass[d]=value if not old else mass[d]+weight(contribution & ~old)
            ancestors[d]=old|contribution
            if affected:tainted.add(d)
            degree[d]-=1
            if not degree[d]:queue.append(d)
    if processed!=len(sizes) or len(metric)!=len(rows):raise AssertionError('Incomplete SCC calculation')
    result=finish(rows,metric,headwaters)
    stats={'cycle_components':sum(bool(v) for v in internal.values()),'cycle_segments':sum(map(len,internal.values())),'downstream_of_cycle':sum(v=='downstream_of_cycle' for v in flags.values())}
    return (*result,flags,stats)
