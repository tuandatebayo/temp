#!/usr/bin/env python3
"""BCM headnode, Python 3.8+. Only Kubernetes GET and server dry-run, SSH reads.
No apply, real pod creation, registry pulls, node labels or firmware changes.
Temporary IP values are ONLY serialized on stdin for dry-run, never saved as manifests.
"""
import datetime, ipaddress, json, os, subprocess, sys
from pathlib import Path

CTX='kubernetes-admin@default'
OP='network-operator'
NS='runai-test-project'
PILOT=['hl3-dgx-b300-02g','hl3-dgx-b300-02h']
BDF=['0000:'+x+':00.0' for x in 'ed 97 dc b9 17 70 39 5f'.split()]
KEY='b300-ib-pilot'
SEL={KEY:'enabled'}
DEVKEY='sriovnetwork.openshift.io/device-plugin'
IPPOOL='ippools.nv-ipam.nvidia.com'
# Do not deploy. Synthetic test values, one /23 per rail.
NETS=list(ipaddress.ip_network('198.18.0.0/20').subnets(new_prefix=23))
os.umask(0o077)
file=Path('b300-rails-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.log')
log=file.open('x',encoding='utf-8')
issues=[]
def say(*args):
    print(*args,flush=True)
    print(*args,file=log,flush=True)
def issue(msg):
    issues.append(msg)
    say('REVIEW',msg)
def run(cmd,data=None,timeout=50):
    res=subprocess.run(cmd,input=data,text=True,capture_output=True,timeout=timeout)
    if res.returncode:
        raise RuntimeError((res.stderr or res.stdout or 'exit '+str(res.returncode))[-850:].strip())
    if res.stderr.strip(): say('NOTICE',res.stderr.strip()[:450])
    return res.stdout.strip()
def get(*a):
    return json.loads(run(['kubectl','--context',CTX,'get',*a,'-o','json']))
def items(*a): return get(*a)['items']
def obj(kind,name,spec,api='sriovnetwork.openshift.io/v1'):
    return dict(apiVersion=api,kind=kind,metadata=dict(name=name,namespace=OP),spec=spec)
def drafts():
    yield obj('SriovNetworkPoolConfig','b300-ib-serial',dict(maxUnavailable=1,nodeSelector=dict(matchLabels=SEL)))
    term={'matchExpressions':[dict(key=KEY,operator='In',values=['enabled'])]}
    for i,r in enumerate('abcdefgh'):
        pool='b300-ib-pool-'+r
        res='sriovib_resource_'+r
        name='b300-ib-'+r
        yield obj('IPPool',pool,dict(subnet=str(NETS[i]),gateway=str(NETS[i][1]),
            perNodeBlockSize=32,nodeSelector=dict(nodeSelectorTerms=[term])),'nv-ipam.nvidia.com/v1alpha1')
        yield obj('SriovNetworkNodePolicy',name,dict(resourceName=res,deviceType='netdevice',
            nodeSelector=SEL,priority=90,isRdma=True,linkType='IB',numVfs=16,
            nicSelector=dict(pfNames=['ibo'+str(i+6)],vendor='15b3')))
        yield obj('SriovIBNetwork',name,dict(resourceName=res,networkNamespace=NS,linkState='enable',
            ipam=json.dumps(dict(type='nv-ipam',poolName=pool,poolType='IPPool'))))
def dryrun(o):
    # No flag, environment variable or mode to switch to persistent writes.
    v=run(['kubectl','--context',CTX,'create','--dry-run=server','--validate=strict','-f','-','-o','json'],json.dumps(o))
    ret=json.loads(v)
    if ret['kind']!=o['kind'] or ret['metadata']['name']!=o['metadata']['name']:
        raise RuntimeError('Phản hồi không khớp')
    for key,value in o['spec'].items():
        if ret['spec'].get(key)!=value:
            raise RuntimeError('API đổi hoặc bỏ trường '+key)
REMOTE=r"""
from pathlib import Path
import json,subprocess,shutil
def read(p):
    return p.read_text().strip() if p.is_file() else ''
out={'ports':{},'cni':[],'images':[]}
for i in range(6,14):
    n='ibo'+str(i)
    p=Path('/sys/class/net')/n
    d=p/'device'
    if not d.exists(): continue
    a=dict(pci=d.resolve().name,dev=read(d/'device'),vendor=read(d/'vendor'),
       total=read(d/'sriov_totalvfs'),vfs=read(d/'sriov_numvfs'),pkey=read(p/'pkey'),
       mtu=read(p/'mtu'),isVF=(d/'physfn').exists())
    for h in (d/'infiniband').glob('*/ports/1'):
        a.update(hca=h.parent.parent.name,state=read(h/'state'),layer=read(h/'link_layer'),
          rate=read(h/'rate'),active_mtu=read(h/'active_mtu'),pkey0=read(h/'pkeys/0'))
    out['ports'][n]=a
out['cni']=sorted(p.name for p in Path('/etc/cni/net.d').glob('*') if p.suffix in ('.conf','.conflist','.json'))
for args in (['crictl','images','-o','json'],['ctr','-n','k8s.io','images','ls','-q']):
    if not shutil.which(args[0]): continue
    try:
        s=subprocess.check_output(args,text=True,stderr=subprocess.DEVNULL,timeout=12)
        tags=[t for x in json.loads(s)['images'] for t in x.get('repoTags') or []] if args[0]=='crictl' else s.splitlines()
        out['images']=sorted(t for t in tags if any(x in t.lower() for x in ['busybox','sriov-network-device-plugin','ib-sriov','sriov-cni']) and '@' not in t)
        break
    except Exception: continue
print(json.dumps(out))
"""
def inspect(node,lookup):
    status=get('sriovnetworknodestates.sriovnetwork.openshift.io',node,'-n',OP)['status']
    say(node,'sync',status.get('syncStatus'),'device-plugin label',lookup[node]['metadata']['labels'].get(DEVKEY,'<none>'))
    if status.get('syncStatus')!='Succeeded': issue(node+' chưa Succeeded')
    itf={p.get('pciAddress','').lower():p for p in status.get('interfaces',[])}
    host=json.loads(run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',node,'python3 -'],REMOTE))
    say('CNI',host['cni'],'cached images (chỉ tham khảo)',host['images'])
    if not any('multus' in name for name in host['cni']): issue(node+' kiểm tra đường dẫn Multus')
    for i,bdf in enumerate(BDF):
        pf='ibo'+str(i+6)
        a=host['ports'].get(pf,{})
        p=itf.get(bdf,{})
        say('abcdefgh'[i],pf,'operator=',p.get('name'),p.get('linkType'),'host=',a)
        if p.get('name')!=pf or a.get('pci')!=bdf or a.get('dev')!='0x1023' or a.get('vendor')!='0x15b3' or a.get('isVF')!=False:
            issue(node+' '+pf+' kiểm tra lại PF / PCI với SriovNetworkNodeState')
        if a.get('layer')!='InfiniBand' or 'ACTIVE' not in a.get('state','') or a.get('total')!='16' or a.get('vfs')!='0':
            issue(node+' '+pf+' khác trạng thái IB Active 0/16 VF dự kiến')
    return set(t for t in host['images'] if 'busybox' in t.lower())
def main():
    say('Log',file,'| Chỉ đọc và server dry-run. IP giả lập. Không tạo Pod hoặc VF.')
    if run(['kubectl','config','current-context'])!=CTX: raise RuntimeError('Sai Kubernetes context')
    nodes={n['metadata']['name']:n for n in items('nodes')}
    if not all(n in nodes for n in PILOT): raise RuntimeError('Không đúng cặp node 02g và 02h')
    get('namespace',NS)
    pol=items('nicclusterpolicies.mellanox.com')
    if len(pol)!=1 or pol[0].get('status',{}).get('state','').lower()!='ready': issue('NCP chưa ready')
    else: say('NCP ready',pol[0]['metadata']['name'])
    crd=get('crd',IPPOOL)
    for ver in crd['spec']['versions']:
        if ver['name']=='v1alpha1':
            say('IPPool spec.required',ver.get('schema',{}).get('openAPIV3Schema',{}).get('properties',{}).get('spec',{}).get('required',[]))
    for n,v in nodes.items():
        if v['metadata']['labels'].get(KEY)=='enabled': issue('Đã có label pilot '+n)
    for typ in [IPPOOL,'sriovnetworknodepolicies','sriovnetworkpoolconfigs','sriovibnetworks','network-attachment-definitions.k8s.cni.cncf.io']:
        existing=items(typ,'-A')
        say('Existing',typ,len(existing))
        for v in existing[:25]:
            say(v['metadata'].get('namespace'),v['metadata']['name'],v.get('spec',{}).get('subnet',''))
        if existing: issue('Rà soát đối tượng đã có '+typ)
    for d in items('ds','-n',OP):
        name=d['metadata']['name']
        s=d['status']
        want=s.get('desiredNumberScheduled',0)
        ready=s.get('numberReady',0)
        say(name,ready,'/',want)
        if name=='sriov-device-plugin':
            sel=d['spec']['template']['spec'].get('nodeSelector',{})
            matched=[n for n,v in nodes.items() if all(v['metadata']['labels'].get(k)==x for k,x in sel.items())]
            say('Selector',sel,'matching labels',matched)
            if matched and not want: issue('Đã khớp nhãn nhưng desired=0, kiểm tra affinity và taint')
        elif want==0: issue(name+' desired=0')
        if ready!=want: issue(name+' chưa sẵn sàng')
    caches=[]
    for n in PILOT:
        try: caches.append(inspect(n,nodes))
        except Exception as e: issue(n+' '+str(e))
    if len(caches)==2: say('BusyBox chung (chưa chạy)',sorted(caches[0]&caches[1]))
    count=0
    for o in drafts():
        label=o['kind']+' '+o['metadata']['name']
        try:
            dryrun(o)
            say('DRY-RUN OK',label)
            count+=1
        except Exception as e: issue(label+' '+str(e))
    say('Server dry-run',count,'/ 25 | REVIEW',len(issues))
    say('Chưa thử DNS trong Pod mới, cấp IP, VF, UFM virtualization hoặc NCCL. Không dùng IP giả lập để triển khai.')
    if issues: return 2
    say('PASS kiểm tra sơ bộ, không có thay đổi trên cluster.')
    return 0
try: sys.exit(main())
except Exception as e:
    say('DỪNG',str(e))
    sys.exit(1)
