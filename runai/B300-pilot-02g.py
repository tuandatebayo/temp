#!/usr/bin/env python3
"""BCM head node. check = read-only plus label server dry-run. status/wait = read only.
activate --maintenance-02g sets both labels on 02g only. Operator may drain/reboot!
Confirm UFM/SM virtualization, Slurm exclusion, storage, service availability and a
maintenance window first. No forced eviction, reboot or automatic rollback.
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
            need(v['metadata']['labels'].get('b300-ib-pilot')!='enabled','Đã có nhãn pilot trên '+n+'. Dùng status, không kích hoạt lại.')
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

NODE=NODES[0]
REMOTE=r"""
from pathlib import Path
import json,subprocess,shutil
def read(p):
    try: return p.read_text().strip() if p.is_file() else ''
    except (FileNotFoundError,ProcessLookupError): return ''
def call(a):
    r=subprocess.run(a,text=True,capture_output=True,timeout=15)
    return r.stdout.strip() if r.returncode==0 else None
out=dict(ports={},ib_storage=[],compute_pids=None,slurm=False)
for i in range(6,14):
    n='ibo'+str(i)
    d=Path('/sys/class/net')/n/'device'
    ports=list(d.glob('infiniband/*/ports/1'))
    if not ports: continue
    p=ports[0]
    vf=list(d.glob('virtfn*'))
    out['ports'][n]=dict(bdf=d.resolve().name,device=read(d/'device'),vendor=read(d/'vendor'),
      layer=read(p/'link_layer'),state=read(p/'state'),rate=read(p/'rate'),pkey=read(p/'pkeys/0'),
      count=read(d/'sriov_numvfs'),limit=read(d/'sriov_totalvfs'),virtfn=len(vf),
      bound=sum((v/'driver').exists() for v in vf))
out['ib_storage']=[s.split()[1] for s in Path('/proc/mounts').read_text().splitlines()
                   if s.split()[2]=='lustre' or 'proto=rdma' in s or '@o2ib' in s]
if shutil.which('lnetctl'):
    l=call(['lnetctl','net','show'])
    if l: out['lnet']=[p for p in out['ports'] if p in l]
if shutil.which('nvidia-smi'):
    p=call(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader,nounits'])
    if p is not None: out['compute_pids']=[v.strip() for v in p.splitlines() if v.strip()]
out['slurm']=any(read(p) in ('slurmd','slurmstepd') for p in Path('/proc').glob('[0-9]*/comm') if p.exists())
out['boot_id']=read(Path('/proc/sys/kernel/random/boot_id'))
print(json.dumps(out))
"""
def host(expected):
    v=json.loads(command(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',NODE,'python3 -'],REMOTE))
    say('Boot ID',v['boot_id'],'GPU compute PIDs',v['compute_pids'],'Slurm process',v['slurm'],
        'IB storage mounts',v['ib_storage'],'LNet',v.get('lnet',[]))
    good=True
    for i,bdf in enumerate(BDF):
        pf='ibo'+str(i+6)
        a=v['ports'].get(pf,{})
        say(pf,a)
        good=good and (a.get('bdf')==bdf and a.get('vendor')=='0x15b3' and a.get('device')=='0x1023'
          and a.get('limit')=='16' and a.get('count')==str(expected) and a.get('virtfn')==expected
          and a.get('bound')==expected and a.get('layer')=='InfiniBand' and 'ACTIVE' in a.get('state',''))
    need(good,'Kiểm tra map PCI, IB Active, số VF hoặc driver VF.')
    return v
def matches(sel,labels):
    if sel is None: return False
    if any(labels.get(a)!=v for a,v in sel.get('matchLabels',{}).items()): return False
    for e in sel.get('matchExpressions',[]):
        x=e['key']; op=e['operator']; inc=labels.get(x) in e.get('values',[])
        if not {'In':inc,'NotIn':not inc,'Exists':x in labels,'DoesNotExist':x not in labels}[op]: return False
    return True
def workloads():
    reasons=[]
    budgets=ls('pdb','-A')
    peers={}
    for typ in ['replicasets.apps','statefulsets.apps','deployments.apps']:
        for c in ls(typ,'-A'):
            m=c['metadata']
            peers[(m['namespace'],c['kind'],m['name'])]=c
    for p in ls('pods','-A','--field-selector','spec.nodeName='+NODE):
        if p['status'].get('phase') in ('Succeeded','Failed'): continue
        m=p['metadata']; ns=m['namespace']; desc=ns+'/'+m['name']
        c=next((o for o in m.get('ownerReferences',[]) if o.get('controller')),{})
        if c.get('kind')=='DaemonSet': continue
        if 'kubernetes.io/config.mirror' in m.get('annotations',{}): continue
        spec=p['spec']
        controller=peers.get((ns,c.get('kind'),c.get('name')),{})
        if c.get('kind')=='ReplicaSet':
            d=next((o for o in controller.get('metadata',{}).get('ownerReferences',[]) if o['kind']=='Deployment'),{})
            controller=peers.get((ns,'Deployment',d.get('name')),controller)
        replicas=controller.get('status',{}).get('readyReplicas',0)
        flags=[]
        if replicas<2: flags.append('REVIEW replicas<2 hoặc chưa rõ')
        if not c or c.get('kind') in ('Job','Pod'): reasons.append('Pod cần xử lý trước '+desc)
        if m.get('deletionTimestamp'): reasons.append('Đang terminate '+desc)
        for container in spec.get('containers',[])+spec.get('initContainers',[]):
            for group in ['limits','requests']:
                for key_,value in container.get('resources',{}).get(group,{}).items():
                    if any(a in key_.lower() for a in ('gpu','sriov','rdma','nvidia.com/mig')) and str(value)!='0':
                        reasons.append('Đang dùng '+key_+' '+desc)
        for vol in spec.get('volumes',[]):
            for t in ('emptyDir','hostPath','persistentVolumeClaim','ephemeral'):
                if t in vol: flags.append(t+':'+vol[t].get('claimName',vol['name']))
        pb=[b for b in budgets if b['metadata']['namespace']==ns and matches(b['spec'].get('selector'),m.get('labels',{}))]
        if len(pb)>1: reasons.append('Nhiều PDB '+desc)
        for b in pb:
            allowed=b.get('status',{}).get('disruptionsAllowed',0)
            flags.append('PDB '+b['metadata']['name']+' allowed='+str(allowed))
            if allowed<1 or b.get('status',{}).get('observedGeneration',0)<b['metadata'].get('generation',0):
                reasons.append('PDB hết budget/chưa đồng bộ '+desc)
        if not pb: flags.append('no PDB')
        say(desc,c.get('kind','unmanaged'),'readyReplicas='+str(replicas) if controller else 'replicas=?',*flags)
    return sorted(set(reasons))
def checkvfs(nodes):
    for n in NODES:
        state=k('get','sriovnetworknodestates'+DOMAIN,n,'-n',OP)['status']
        a=nodes[n]['status']['allocatable']
        need(state.get('syncStatus')=='Succeeded' and all(int(a.get('nvidia.com/'+resource(r),0))==0 for r in RAILS),n+' đã có VF hoặc sync chưa thành công')
        ports={p.get('name'):p for p in state.get('interfaces',[])}
        for i,bdf in enumerate(BDF):
            p=ports.get('ibo'+str(i+6),{})
            need(p.get('pciAddress')==bdf and p.get('linkType')=='IB' and int(p.get('numVfs') or 0)==0,n+' sai mapping hoặc đã có VF')
def isready(n):
    return any(c['type']=='Ready' and c['status']=='True' for c in n['status']['conditions'])
def guard(n):
    m=n['metadata']
    need(not n['spec'].get('unschedulable') and isready(n),'02g chưa Ready hoặc đã cordon, xem lại bảo trì')
    need(all(m['labels'].get(x) in (None,y) for x,y in SELECT.items()),'Nhãn fabric/pilot đang xung đột')
    need(int(n['status']['allocatable'].get('nvidia.com/gpu',0))==8,'Kiểm tra 8 GPU')
    need(not int(n['status']['allocatable'].get('rdma/ib_compute',0)),'Kiểm tra shared RDMA trên PF')
def label(node,trial):
    # One conditional write. No overwrite, never target 02h.
    args=['kubectl','--context',CTX,'label','node',NODE,'rdma-fabric=b300','b300-ib-pilot=enabled',
          '--resource-version='+node['metadata']['resourceVersion']]
    if trial: args.append('--dry-run=server')
    say(command(args))
def preflight(activate):
    nodes=snapshot()
    guard(nodes[NODE])
    inspect_pools()
    seen=inventory()
    need(len(seen)==17 and nad_count(seen)==8,'Thiếu CR hoặc NAD')
    controllers()
    checkvfs(nodes)
    cfg=k('get','sriovoperatorconfigs'+DOMAIN,'default','-n',OP)['spec']
    need(not cfg.get('disableDrain',False),'disableDrain=true, cần xem lại vận hành')
    v=host(0)
    problems=workloads()
    if v['compute_pids']!=[]: problems.append('GPU có process hoặc không xác định được')
    if v['ib_storage'] or v.get('lnet'): problems.append('Xác minh phụ thuộc storage/LNet trước khi thay đổi PF')
    if v['slurm']:
        say('REVIEW Slurm. Xác nhận node đã ngừng nhận job từ Slurm và không còn job.')
        if __import__('shutil').which('squeue'):
            try:
                jobs=command(['squeue','-h','-w',NODE,'-t','RUNNING,COMPLETING,CONFIGURING,SUSPENDED','-o','%i %T'])
                if jobs: problems.append('Slurm '+jobs[:200])
            except Exception as exc: say('REVIEW squeue',str(exc)[:200])
    say('REVIEW Kiểm tra replica, data emptyDir/PVC, khả năng chuyển Pod, Slurm và UFM. Không bảo đảm drain thành công.')
    for b in problems: say('BLOCK',b)
    need(not problems,'Còn mục BLOCK. Chưa kích hoạt.')
    n=snapshot()[NODE]; guard(n)
    need(n['metadata']['uid']==nodes[NODE]['metadata']['uid'],'Node đã thay đổi')
    label(n,True)
    say('PASS kiểm tra tự động và dry-run label 02g. Cần đánh giá REVIEW trước bảo trì.')
    if activate:
        n=snapshot()[NODE]; guard(n)
        need(n['metadata']['uid']==nodes[NODE]['metadata']['uid'],'Node đã thay đổi')
        label(n,False)
        say('Đã gửi hai nhãn cho 02g. Theo dõi bằng wait. Không gỡ label khi đang xử lý.')
def observe():
    nodes=snapshot(False)
    n=nodes[NODE]
    labels=n['metadata']['labels']
    state=k('get','sriovnetworknodestates'+DOMAIN,NODE,'-n',OP)
    s=state['status']
    sync=s.get('syncStatus')
    a=n['status']['allocatable']
    val=[int(a.get('nvidia.com/'+resource(r),0)) for r in RAILS]
    pods=ls('pods','-n',OP,'-l','app=sriov-device-plugin','--field-selector','spec.nodeName='+NODE)
    plugin=any(not p['metadata'].get('deletionTimestamp') and any(c['type']=='Ready' and c['status']=='True' for c in p['status'].get('conditions',[])) for p in pods)
    active=[h for h,o in nodes.items() if all(o['metadata']['labels'].get(x)==y for x,y in SELECT.items())]
    cordon=n['spec'].get('unschedulable',False)
    say(datetime.datetime.now().strftime('%H:%M:%S'),'selected',active,'ready',isready(n),'cordon',cordon,
        'sync',sync,'device-plugin',plugin,'allocatable A-H',val,'lastError',str(s.get('lastSyncError',''))[:400])
    need(active==[NODE],'Cần đúng 02g khớp policy. Kiểm tra nhãn trước khi tiếp tục.')
    need(sync!='Failed','Operator báo Failed. Xem log config-daemon.')
    return (isready(n) and not cordon and sync=='Succeeded' and plugin and val==[16]*8
            and int(a.get('nvidia.com/gpu',0))==8 and not s.get('lastSyncError'))
def monitor(wait):
    end=time.monotonic()+(1200 if wait else 0)
    while True:
        if observe():
            host(16)
            say('PASS 02g: 8 PF Active, 128 VF PCI đã bind, 16 resource/rail, 8 GPU. Chưa kiểm chứng VF Active trong Pod, UFM hoặc NCCL.')
            return
        need(time.monotonic()<end,'Chưa hội tụ. Kiểm tra trạng thái và events. Không kích hoạt 02h.')
        time.sleep(15)
def main(args):
    say('Log',folder/'headnode.log',args.mode)
    need(command(['kubectl','config','current-context'])==CTX,'Sai context')
    if args.mode in ('status','wait'): return monitor(args.mode=='wait')
    need(args.mode!='activate' or args.maintenance_02g,'Chỉ dùng activate --maintenance-02g trong cửa sổ bảo trì đã kiểm tra')
    preflight(args.mode=='activate')
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',nargs='?',default='check',choices=['check','activate','status','wait'])
    p.add_argument('--maintenance-02g',action='store_true',help='Operator có thể drain/reboot 02g. Đã rà soát dịch vụ, Slurm, storage, UFM và chấp nhận bảo trì.')
    args=p.parse_args()
    os.umask(0o077)
    folder=Path('b300-02g-'+args.mode+'-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    folder.mkdir(mode=0o700)
    with (folder/'headnode.log').open('x') as log:
        try: main(args)
        except Exception as exc:
            say('DỪNG',str(exc))
            if args.mode!='check': say('Kiểm tra nhãn và trạng thái node. Không tự retry activate, reboot hoặc gỡ nhãn.')
            sys.exit(1)
