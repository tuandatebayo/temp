"""Helpers for demo. No node or IPPool changes."""
import datetime,json,os,shlex,subprocess,time
from pathlib import Path
CTX='kubernetes-admin@default'
OP='network-operator'
NS='runai-demo'
NODES=['hl3-dgx-b300-02'+x for x in 'gh']
ROOT=Path(__file__).resolve().parent
IMAGE=os.environ.get('B300_IMAGE','nvcr.io/nvidia/pytorch:26.04-py3')
BDF=['0000:'+s+':00.0' for s in 'ed 97 dc b9 17 70 39 5f'.split()]
SELECT={'rdma-fabric':'b300','b300-ib-pilot':'enabled'}
RAILS='abcdefgh'
NAD='network-attachment-definitions.k8s.cni.cncf.io'
IP='ippools.nv-ipam.nvidia.com'
DOMAIN='.sriovnetwork.openshift.io'
TYPES={'SriovNetworkPoolConfig':'sriovnetworkpoolconfigs'+DOMAIN,
       'SriovNetworkNodePolicy':'sriovnetworknodepolicies'+DOMAIN,
       'SriovIBNetwork':'sriovibnetworks'+DOMAIN}
def resource(r): return 'sriovib_resource_'+r
def pool(r): return 'b300-ib-pool-'+r
def name(r): return 'demo-ib-'+r
def obj(kind,n,s):
    return dict(apiVersion='sriovnetwork.openshift.io/v1',kind=kind,metadata=dict(namespace=OP,name=n),spec=s)
def desired():
    for r in RAILS:
        yield obj('SriovIBNetwork',name(r),dict(networkNamespace=NS,resourceName=resource(r),
            linkState='enable',ipam=json.dumps(dict(type='nv-ipam',poolName=pool(r),poolType='IPPool'))))
def key(o): return o['kind'],o['metadata']['name']
WANT={key(o):o for o in desired()}
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def say(*a):
    print(*a,flush=True)
    print(*a,file=log,flush=True)
def command(args,stdin=None,timeout=60):
    p=subprocess.run(args,input=stdin,capture_output=True,text=True,timeout=timeout)
    need(p.returncode==0,((p.stderr or '')+' '+(p.stdout or '')).strip()[-850:] or 'Lỗi '+args[0])
    if p.stderr.strip(): say('NOTICE',p.stderr.strip()[:300])
    return p.stdout.strip()
def k(*a,body=None):
    return json.loads(command(['kubectl','--context',CTX,*a,'-o','json'],json.dumps(body) if body else None))
def ls(*a): return k('get',*a)['items']
def inspect_pools():
    found={a['metadata']['name']:a for a in ls(IP,'-n',OP)}
    for i,r in enumerate(RAILS):
        x=found.get(pool(r),{})
        s=x.get('spec',{})
        selector=dict(nodeSelectorTerms=[dict(matchExpressions=[dict(key='rdma-fabric',operator='In',values=['b300'])])])
        need(not x.get('metadata',{}).get('deletionTimestamp') and s.get('subnet')=='172.28.%d.0/21'%(8*i)
             and s.get('perNodeBlockSize')==32 and s.get('nodeSelector')==selector
             and not s.get('gateway') and not s.get('defaultGateway'),'Sai hoặc thiếu '+pool(r))
    say('PASS 8 IPPool, rdma-fabric=b300')
def same(v):
    typ,n=key(v)
    need((typ,n) in WANT and v['metadata'].get('namespace')==OP and not v['metadata'].get('deletionTimestamp'),
        'Có cấu hình khác. Xem lại '+typ+' '+n)
    a=v['spec']
    for field,expected in WANT[typ,n]['spec'].items():
        val=a.get(field)
        if field=='ipam': val,expected=json.loads(val),json.loads(expected)
        need(val==expected,'Khác spec '+typ+' '+n+' '+field)
    extra={f:x for f,x in a.items() if f not in WANT[typ,n]['spec'] and x not in (False,0,None,'',[],{})}
    need(not extra,'Rà soát trường bổ sung '+typ+' '+n+' '+str(extra)[:250])
def nad_count(seen):
    nads={x['metadata']['name']:x for x in ls(NAD,'-n',NS)}
    total=0
    for r in RAILS:
        n=name(r)
        if n not in nads: continue
        need(('SriovIBNetwork',n) in seen,'NAD đã tồn tại ngoài mạng dự kiến '+n)
        x=nads[n]
        need(not x['metadata'].get('deletionTimestamp'),'NAD đang xóa '+n)
        annotation=x['metadata'].get('annotations',{}).get('k8s.v1.cni.cncf.io/resourceName')
        need(annotation=='nvidia.com/'+resource(r),'Kiểm tra resourceName/prefix ở '+n+' '+str(annotation))
        conf=json.loads(x['spec']['config'])
        plugins=conf.get('plugins',[conf])
        need(any(p.get('type')=='ib-sriov' and p.get('ipam',{}).get('type')=='nv-ipam'
                 and p['ipam'].get('poolName')==pool(r) for p in plugins),'Sai ánh xạ CNI/IPAM ở '+n)
        total+=1
    return total
def isready(n):
    return any(c['type']=='Ready' and c['status']=='True' for c in n.get('status',{}).get('conditions',[]))
CACHE=r"""
set -eu
ref=$1
cache_image() {
  crictl images -o json | python3 -c 'import json,sys;sys.exit(0 if any(sys.argv[1] in (i.get("repoTags") or []) for i in json.load(sys.stdin)["images"]) else 1)' "$ref"
}
if command -v crictl >/dev/null && crictl images -q >/dev/null 2>&1; then
  if cache_image; then echo CACHED; exit 0; fi
elif command -v ctr >/dev/null && ctr -n k8s.io images ls -q >/dev/null 2>&1; then
  if ctr -n k8s.io images ls -q | grep -Fxq "$ref"; then echo CACHED; exit 0; fi
  echo 'MISSING: cần import image qua containerd hoặc cấu hình crictl'; exit 0
else
  echo 'Cần kiểm tra CRI endpoint trên node'; exit 2
fi
echo MISSING
"""
def selected(x):
    return all(x['metadata']['labels'].get(a)==b for a,b in SELECT.items())
def cache(n,ref):
    result=command(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',n,shlex.join(['bash','-s','--',ref])],CACHE,200)
    say('IMAGE',n,ref,result)
    return result.splitlines()[-1] =='CACHED'
def state(n):
    return k('get','sriovnetworknodestates'+DOMAIN,n,'-n',OP)['status']
def amounts(x):
    return [int(x['status']['allocatable'].get('nvidia.com/'+resource(r),0)) for r in RAILS]
def stable(n):
    x=k('get','node',n)
    s=state(n)
    dp=ls('pods','-n',OP,'-l','app=sriov-device-plugin','--field-selector','spec.nodeName='+n)
    plug=any(not p['metadata'].get('deletionTimestamp') and isready(p) for p in dp)
    v=amounts(x)
    ok=isready(x) and not x['spec'].get('unschedulable') and s.get('syncStatus')=='Succeeded' and not s.get('lastSyncError') and plug and selected(x) and v==[16]*8 and int(x['status']['allocatable'].get('nvidia.com/gpu',0))==8
    say(datetime.datetime.now().strftime('%H:%M:%S'),n,'selected',selected(x),'Ready',isready(x),'cordon',x['spec'].get('unschedulable',False),'sync',s.get('syncStatus'),'plugin',plug,'A-H',v,'err',str(s.get('lastSyncError',''))[:250])
    need(s.get('syncStatus')!='Failed','Sync Failed '+n)
    return ok

def inventory():
    seen=set()
    for item in ls(TYPES['SriovIBNetwork'],'-n',OP):
        if key(item) in WANT:
            same(item)
            seen.add(key(item))
    return seen

def setup(write):
    need(k('get','namespace',NS)['status']['phase']=='Active','Namespace chưa Active '+NS)
    inspect_pools()
    seen=inventory()
    count=nad_count(seen)
    missing=[v for x,v in WANT.items() if x not in seen]
    for v in missing:
        same(k('create','--dry-run=server','-f','-',body=v))
    say('Demo CR',len(seen),'/8 NAD',count,'/8. Dry-run OK, cần thêm',len(missing))
    if not write: return
    for v in missing:
        created=k('create','-f','-',body=v)
        same(created)
        say('CREATED',key(created))
    for attempt in range(31):
        seen=inventory()
        if len(seen)==8 and nad_count(seen)==8:
            say('DEMO_NETWORKS_OK 8/8',NS)
            return
        if attempt<30: time.sleep(3)
    raise RuntimeError('Thiếu NAD trong runai-demo, kiểm tra SR-IOV operator.')
