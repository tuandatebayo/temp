#!/usr/bin/env python3
"""DGX B300, BCM 11.34, Network Operator 26.1.2. See README.md before rollout."""
import fcntl,shutil,concurrent.futures,signal
import argparse,datetime,json,os,shlex,subprocess,sys,time
from pathlib import Path

CTX='kubernetes-admin@default'
OP='network-operator'
NS='runai-test-project'
NODES=['hl3-dgx-b300-02'+x for x in 'ghacdf']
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
    if read(d/'sriov_numvfs')=='0':
        report=call(['mlxconfig','-d',d.resolve().name,'-e','q']) if shutil.which('mlxconfig') else None
        conf={}
        for row in (report or '').splitlines():
            cols=row.lstrip(' *').split()
            if len(cols)>=4 and cols[0] in ('SRIOV_EN','NUM_OF_VFS','LINK_TYPE_P1'):
                conf[cols[0]]=[x.split('(')[0] for x in cols[-2:]]
        out['ports'][n]['firmware']=conf
out['ib_storage']=[s.split()[1] for s in Path('/proc/mounts').read_text().splitlines()
                   if s.split()[2]=='lustre' or 'proto=rdma' in s or '@o2ib' in s]
if shutil.which('lnetctl'):
    l=call(['lnetctl','net','show'])
    if l: out['lnet']=[p for p in out['ports'] if p in l]
if shutil.which('nvidia-smi'):
    p=call(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader,nounits'])
    if p is not None: out['compute_pids']=[v.strip() for v in p.splitlines() if v.strip()]
out.update(slurm=False,steps=[],infinity=[],squeue=shutil.which("squeue"))
for comm in Path('/proc').glob('[0-9]*/comm'):
    proc=comm.parent
    label=read(comm)
    if label not in ('slurmd','slurmstepd'): continue
    out['slurm']=True
    try:
        if label=='slurmd':
            candidate=Path('/proc',proc.name,'exe').resolve().parent.parent/'bin/squeue'
            if candidate.is_file(): out['squeue']=str(candidate)
            continue
        argv=[x.decode(errors='replace') for x in (proc/'cmdline').read_bytes().rstrip(b'\0').split(b'\0')]
        if len(argv)==2 and Path(argv[0]).name=='slurmstepd' and argv[1]=='infinity':
            out['infinity'].append(proc.name)
        else:
            out['steps'].append(proc.name)
    except (ProcessLookupError, FileNotFoundError): continue
out['boot_id']=read(Path('/proc/sys/kernel/random/boot_id'))
print(json.dumps(out))
"""
def host(expected):
    v=json.loads(command(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',NODE,'python3 -'],REMOTE,210))
    say('Boot ID',v['boot_id'],'GPU compute PIDs',v['compute_pids'],'Slurm process',v['slurm'],
        'IB storage mounts',v['ib_storage'],'LNet',v.get('lnet',[]))
    good=True
    for i,bdf in enumerate(BDF):
        pf='ibo'+str(i+6)
        a=v['ports'].get(pf,{})
        say(pf,a)
        if not expected:
            need(a.get('firmware')==dict(SRIOV_EN=['True']*2,NUM_OF_VFS=['16']*2,LINK_TYPE_P1=['IB']*2),NODE+' '+pf+' xác nhận mlxconfig Current/Next trước khi triển khai')
        need(a.get('rate','').startswith('800 ') and a.get('pkey','').lower()=='0xffff',NODE+' '+pf+' kiểm tra rate/P_Key')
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
def isready(n):
    return any(c['type']=='Ready' and c['status']=='True' for c in n['status']['conditions'])
def guard(n):
    m=n['metadata']
    need(not n['spec'].get('unschedulable') and isready(n),'Node chưa Ready hoặc đã cordon, xem lại bảo trì')
    need(all(m['labels'].get(x) in (None,y) for x,y in SELECT.items()),'Nhãn fabric/pilot đang xung đột')
    need(int(n['status']['allocatable'].get('nvidia.com/gpu',0))==8,'Kiểm tra 8 GPU')
    need(not int(n['status']['allocatable'].get('rdma/ib_compute',0)),'Kiểm tra shared RDMA trên PF')
def label(node,trial):
    # One conditional write. No overwrite, only the current allowlisted node.
    need(NODE in NODES[1:] and node['metadata']['name']==NODE,'Sai đích')
    args=['kubectl','--context',CTX,'label','node',NODE,'rdma-fabric=b300','b300-ib-pilot=enabled',
          '--resource-version='+node['metadata']['resourceVersion']]
    if trial: args.append('--dry-run=server')
    say(command(args))
CACHE=r"""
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
def snapshot():
    nodes={x['metadata']['name']:x for x in ls('nodes')}
    need(set(NODES)<=set(nodes),'Không đúng danh sách 6 worker đã kiểm tra.')
    for n,x in nodes.items():
        if x['metadata']['labels'].get('b300-ib-pilot')=='enabled':
            need(n in NODES and selected(x),'Nhãn pilot ngoài phạm vi '+n)
    need(selected(nodes[NODES[0]]),'02g chưa có đủ hai nhãn')
    return nodes
def selected(x):
    return all(x['metadata']['labels'].get(a)==b for a,b in SELECT.items())
def cache(n,ref,pull=False):
    result=command(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',n,shlex.join(['bash','-s','--','cache' if pull else 'plan',ref])],CACHE,200)
    say('IMAGE',n,ref,result)
    return result.splitlines()[-1] in ('CACHED','PULLED')
def validate():
    need(command(['kubectl','config','current-context'])==CTX,'Sai context')
    snapshot()
    inspect_pools()
    seen=inventory()
    need(len(seen)==17 and nad_count(seen)==8,'Kiểm tra 17 CR và 8 NAD')
    need(not k('get','sriovoperatorconfigs'+DOMAIN,'default','-n',OP)['spec'].get('disableDrain',False),'Kiểm tra disableDrain')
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
def settle(n):
    end=time.monotonic()+1500
    while not stable(n):
        need(time.monotonic()<end,'Timeout 25 phút '+n+'; kiểm tra config daemon. Chạy lại sẽ tiếp tục.')
        time.sleep(15)
    host(16)
    say('PASS',n,'8 x 16 VF đã bind. Chưa kết luận NCCL.')
def check_slurm(n,v):
    if not v['slurm']: return
    say('SLURM',n,'infinity PID',v.get('infinity',[]),'other step PIDs',v.get('steps',[]))
    opts=['-a','-h','-w',n,'-t','RUNNING,COMPLETING,CONFIGURING,SUSPENDED','-o','%i %T %N']
    cli=shutil.which('squeue')
    if cli:
        jobs=command([cli,*opts],timeout=20)
    elif v.get('squeue'):
        jobs=command(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',n,shlex.join([v['squeue'],*opts])],timeout=25)
    else:
        raise RuntimeError('Không thấy squeue. Nạp module Slurm trên headnode và chạy lại.')
    need(not jobs,'Slurm job '+n+' '+jobs[:250])
    need(not v.get('steps'),'Kiểm tra slurmstepd ngoài infinity trên '+n+' PID '+str(v.get('steps')))
    say('Slurm OK',n,'không có allocation đang chạy')
def precheck(n,ref,write):
    x=snapshot()[n]; guard(x)
    need(not selected(x) and amounts(x)==[0]*8,'Node đang được cấu hình '+n)
    s=state(n)
    need(s.get('syncStatus')=='Succeeded','Sync chưa sẵn sàng '+n)
    ports={p.get('name'):p for p in s.get('interfaces',[])}
    for i,bdf in enumerate(BDF):
        pf='ibo'+str(i+6)
        p=ports.get(pf,{})
        need(p.get('pciAddress')==bdf and p.get('linkType')=='IB' and int(p.get('numVfs') or 0)==0,'Kiểm tra PCI/IB '+n+' '+pf)
    for image in (ref,ref.replace('/sriov-network-device-plugin:', '/ib-sriov-cni:'),ref.replace('/sriov-network-device-plugin:', '/sriov-cni:')):
        cached=cache(n,image,write)
        if write: need(cached,'Thiếu image '+image+' trên '+n)
    v=host(0)
    need(v['compute_pids']==[],'GPU đang dùng hoặc không đọc được nvidia-smi trên '+n)
    need(not v['ib_storage'] and not v.get('lnet'),'Kiểm tra phụ thuộc IB storage '+n)
    check_slurm(n,v)
    blockers=workloads()
    need(not blockers,'BLOCK '+str(blockers))
    validate()
    nodes=snapshot()
    for other,node in nodes.items():
        if selected(node): need(stable(other),'Đang xử lý '+other)
    x2=k('get','node',n); guard(x2)
    need(x2['metadata']['uid']==x['metadata']['uid'] and not selected(x2),'Node thay đổi')
    label(x2,True)
    if write:
        check_slurm(n,v)
        x3=k('get','node',n); guard(x3)
        need(x3['metadata']['uid']==x['metadata']['uid'] and not selected(x3),'Node thay đổi')
        label(x3,False)
def main(args):
    global NODE
    say('Log',folder/'fleet.log','mode',args.mode)
    write=args.mode in ['fast','rollout']
    need(not write or args.maintenance,'Cần --maintenance cho cụm mới, phải ngừng job Slurm trước.')
    need(command(['kubectl','config','current-context'])==CTX,'Sai context')
    if args.mode=='status':
        ready=[stable(n) for n in NODES]
        say('Ready',sum(ready),'/ 6')
        return 0 if all(ready) else 2
    validate()
    if write:
        lock=(ROOT/'.fleet.lock').open('a')
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    nodes=snapshot()
    for NODE in NODES:
        say('===',NODE,'===')
        if selected(snapshot()[NODE]):
            if write: settle(NODE)
            else: stable(NODE)
        else:
            need(NODE!=NODES[0],'Không kích hoạt lại 02g')
            precheck(NODE,controllers(),write)
            if write: settle(NODE)
    if not write:
        say('Kiểm tra xong. Không tạo Pod hoặc ghi nhãn.')
        return 0
    checks=[stable(n) for n in NODES]
    need(all(checks),'Một node chưa sẵn sàng khi tổng kiểm tra')
    say('FLEET PASS 6/6, tổng allocatable 768 VF. Không kết luận kết quả RDMA từ số VF.')
    if args.mode=='fast':
        say('Bắt đầu NCCL qua Run:ai scheduler, lần lượt gh, ac, df')
        rc=subprocess.call([sys.executable,str(ROOT/'test.py'),'all'])
        need(rc==0,'Xem log nccl-all-*/test.log. Không chạy lại rollout chỉ để test.')
    return 0
if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('mode',nargs='?',choices=['plan','fast','rollout','status'],default='status')
    ap.add_argument('--maintenance',action='store_true',help='Dành riêng 6 DGX, đã chấp nhận drain/reboot từng node và ngừng cấp job Slurm')
    args=ap.parse_args()
    os.umask(0o077)
    folder=Path('fleet-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    folder.mkdir(mode=0o700)
    with (folder/'fleet.log').open('x') as log:
        try: sys.exit(main(args))
        except Exception as e:
            say('DỪNG',NODE,str(e),'Không tự gỡ nhãn hoặc ép drain. Dùng status để kiểm tra.')
            sys.exit(1)
