#!/usr/bin/env python3
"""BCM 11, Network Operator 26.1.2. Python >=3.8, kubectl, SSH.
plan: read + server dry-run. cache: pull only the missing device-plugin image on pilots.
stage: create missing inactive CRs only. status: read-only inspection.
Never sets node labels, writes firmware, restarts services or deletes resources.
"""
import argparse,datetime,json,os,shlex,subprocess,sys,time
from pathlib import Path

CTX='kubernetes-admin@default'
OP='network-operator'
NS='runai-test-project'
NODES=['hl3-dgx-b300-02g','hl3-dgx-b300-02h']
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
def name(r): return 'b300-ib-'+r
def obj(kind,n,s):
    return dict(apiVersion='sriovnetwork.openshift.io/v1',kind=kind,metadata=dict(namespace=OP,name=n),spec=s)
def desired():
    yield obj('SriovNetworkPoolConfig','b300-ib-serial',dict(maxUnavailable=1,nodeSelector=dict(matchLabels=SELECT)))
    for i,r in enumerate(RAILS):
        yield obj('SriovNetworkNodePolicy',name(r),dict(
            nodeSelector=SELECT,resourceName=resource(r),deviceType='netdevice',
            nicSelector=dict(pfNames=['ibo'+str(i+6)],vendor='15b3'),linkType='IB',
            numVfs=16,isRdma=True,priority=90))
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
def snapshot(inactive=True):
    nodes={n['metadata']['name']:n for n in ls('nodes')}
    need(set(NODES)<=nodes.keys(),'Sai cluster hoặc thiếu 02g/02h')
    if inactive:
        for n,v in nodes.items():
            need(v['metadata']['labels'].get('b300-ib-pilot')!='enabled','Đã có nhãn pilot trên '+n+'. Dùng status, không stage.')
    return nodes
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
def inventory():
    seen=set()
    for kind,plural in TYPES.items():
        for x in ls(plural,'-A'):
            same(x)
            seen.add(key(x))
    return seen
def nad_count(seen):
    nads={x['metadata']['name']:x for x in ls(NAD,'-n',NS)}
    total=0
    for r in RAILS:
        n=name(r)
        if n not in nads: continue
        need(('SriovIBNetwork',n) in seen,'NAD đã tồn tại ngoài mạng dự kiến '+n)
        x=nads[n]
        annotation=x['metadata'].get('annotations',{}).get('k8s.v1.cni.cncf.io/resourceName')
        need(annotation=='nvidia.com/'+resource(r),'Kiểm tra resourceName/prefix ở '+n+' '+str(annotation))
        conf=json.loads(x['spec']['config'])
        plugins=conf.get('plugins',[conf])
        need(any(p.get('type')=='ib-sriov' and p.get('ipam',{}).get('type')=='nv-ipam'
                 and p['ipam'].get('poolName')==pool(r) for p in plugins),'Sai ánh xạ CNI/IPAM ở '+n)
        total+=1
    return total
def controllers():
    n=k('get','nicclusterpolicies.mellanox.com','nic-cluster-policy')
    need(n.get('status',{}).get('state','').lower()=='ready','NicClusterPolicy chưa ready')
    need(not any(n['spec'].get(x) for x in ('rdmaSharedDevicePlugin','sriovDevicePlugin')),'Rà soát plugin RDMA/SR-IOV trùng PF')
    k('get','namespace',NS)
    for ds in ('kube-multus-ds','cni-plugins-ds','nv-ipam-node','sriov-network-config-daemon'):
        d=k('get','ds',ds,'-n',OP)['status']
        need(d.get('numberReady',0)==d.get('desiredNumberScheduled',0)>0,ds+' chưa Ready')
    d=k('get','ds','sriov-device-plugin','-n',OP)
    refs=[c['image'] for c in d['spec']['template']['spec']['containers'] if c['name']=='sriov-device-plugin']
    need(len(refs)==1 and refs[0].endswith('/sriov-network-device-plugin:network-operator-v26.1.2'),'Rà soát image thực tế '+str(refs))
    say('Device plugin',refs[0])
    return refs[0]

REMOTE=r"""
set -eu
tool=$1
ref=$2
cache_image() {
  crictl images -o json | python3 -c 'import json,sys;sys.exit(0 if any(sys.argv[1] in (i.get("repoTags") or []) for i in json.load(sys.stdin)["images"]) else 1)' "$ref"
}
if command -v crictl >/dev/null && crictl images -q >/dev/null 2>&1; then
  if cache_image; then echo CACHED; exit 0; fi
  if [ "$tool" = cache ]; then
    if timeout 160 crictl pull "$ref" >/dev/null 2>&1 && cache_image; then echo PULLED; exit 0; fi
    echo 'PULL_FAILED: kiểm tra tag, mirror, registry, CA hoặc auth'; exit 2
  fi
elif command -v ctr >/dev/null && ctr -n k8s.io images ls -q >/dev/null 2>&1; then
  if ctr -n k8s.io images ls -q | grep -Fxq "$ref"; then echo CACHED; exit 0; fi
  echo 'MISSING: cần import image qua containerd hoặc cấu hình crictl'; exit 0
else
  echo 'Cần kiểm tra CRI endpoint trên node'; exit 2
fi
echo MISSING
"""
def image_cache(ref,mode):
    ok=True
    for node in NODES:
        msg=command(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',node,shlex.join(['bash','-s','--',mode,ref])],REMOTE,190)
        say(node,msg)
        ok=ok and msg.splitlines()[-1] in ('CACHED','PULLED')
    return ok
def inspect_nodes(nodes,strict=True):
    for node in NODES:
        obj=nodes[node]
        s=k('get','sriovnetworknodestates'+DOMAIN,node,'-n',OP)['status']
        if strict:
            need(s.get('syncStatus')=='Succeeded' and any(c['type']=='Ready' and c['status']=='True' for c in obj['status']['conditions']),node+' chưa Ready/Succeeded')
        ports={p.get('name'):p for p in s.get('interfaces',[])}
        alloc=obj['status']['allocatable']
        values=[]
        for i,r in enumerate(RAILS):
            pf='ibo'+str(i+6)
            p=ports.get(pf,{})
            if strict:
                need(p.get('pciAddress','').lower()==BDF[i] and p.get('linkType')=='IB'
                     and int(p.get('numVfs') or 0)==0 and int(p.get('totalvfs',p.get('totalVfs',16)))>=16,
                     node+' kiểm tra '+pf+' PCI, IB hoặc numVfs')
                need(int(alloc.get('nvidia.com/'+resource(r),0))==0 and int(alloc.get('rdma/ib_compute',0))==0,'Resource đang dùng trên '+node)
            values.append(r+'='+str(alloc.get('nvidia.com/'+resource(r),0)))
        tags=obj['metadata']['labels']
        say(node,s.get('syncStatus'),'fabric',tags.get('rdma-fabric'),'pilot',tags.get('b300-ib-pilot'),'allocatable',' '.join(values))
def send(o,trial):
    need(o==WANT[key(o)],'Sai manifest')
    v=k('create',*(['--dry-run=server'] if trial else []),'--validate=strict','-f','-',body=o)
    same(v)
    say('DRY-RUN OK' if trial else 'CREATED',*key(o))
def report(wait=False):
    seen=inventory()
    count=nad_count(seen)
    if wait:
        end=time.monotonic()+90
        while count!=8 and time.monotonic()<end:
            time.sleep(3)
            count=nad_count(seen)
    say('CR',len(seen),'/ 17 | NAD',count,'/ 8 |',NS)
    nodes=snapshot(wait)
    inspect_nodes(nodes,wait)
    need(len(seen)==17 and count==8,'Kiểm tra status, events và log SR-IOV Operator. Không gắn nhãn.')
    say('PASS 17/17 CR và 8/8 NAD. Chưa chứng minh VF Active, DNS, GPUDirect hoặc NCCL.')
def main(mode):
    say('Log',folder/'headnode.log','|',mode)
    need(command(['kubectl','config','current-context'])==CTX,'Sai context')
    nodes=snapshot(mode!='status')
    inspect_pools()
    if mode=='status':
        report()
        return
    ref=controllers()
    inspect_nodes(nodes)
    seen=inventory()
    nad_count(seen)
    if mode=='cache':
        need(image_cache(ref,mode),'Còn thiếu image trên pilot')
        say('PASS cache. Chưa tạo policy.')
        return
    cached=image_cache(ref,mode)
    for pair,o in WANT.items():
        if pair not in seen: send(o,True)
        else: say('EXISTS',*pair)
    (folder/'review.json').write_text(json.dumps(list(WANT.values()),indent=2)+'\n')
    if mode=='plan':
        say('PASS kiểm tra cấu hình.','Đủ image.' if cached else 'Cần chạy cache trước stage.')
        return
    need(cached,'Chưa thấy image cache trên cả hai node. Chạy cache hoặc nạp image bằng quy trình air-gap.')
    snapshot()
    for pair,o in WANT.items():
        if pair in seen: continue
        if pair[0]=='SriovNetworkNodePolicy': snapshot()
        send(o,False)
    report(True)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['plan','cache','stage','status'],nargs='?',default='plan')
    mode=p.parse_args().mode
    os.umask(0o077)
    folder=Path('b300-stage-'+mode+'-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    folder.mkdir(mode=0o700)
    with (folder/'headnode.log').open('x') as log:
        try: main(mode)
        except Exception as e:
            say('DỪNG',str(e))
            if mode=='stage': say('Có thể đã tạo một phần. Kiểm tra status. Không xóa CR hoặc gắn nhãn khi chưa rõ trạng thái.')
            sys.exit(1)
