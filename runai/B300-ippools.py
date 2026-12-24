#!/usr/bin/env python3
"""BCM headnode, Python >=3.8. plan (default), create, status.
Only persistent Kubernetes write: create missing B300 IPPools in create mode.
No labels, VF policies, image pulls, pods, restarts or changes to H200.
Refs:
https://docs.nvidia.com/dgx-superpod/dgx-explained/network-operator/latest/network-operator-installation.html#ip-pools
https://github.com/Mellanox/nvidia-k8s-ipam
"""
import argparse,datetime,ipaddress as ip,json,os,subprocess,sys
from pathlib import Path
CTX='kubernetes-admin@default'
NS='network-operator'
KIND='ippools.nv-ipam.nvidia.com'
API='nv-ipam.nvidia.com/v1alpha1'
PILOT=['hl3-dgx-b300-02g','hl3-dgx-b300-02h']
NET=ip.ip_network('172.28.0.0/18')
RESERVED=ip.ip_network('172.28.64.0/18')
LABEL='rdma-fabric'
def manifest(letter,subnet):
    term=dict(matchExpressions=[dict(key=LABEL,operator='In',values=['b300'])])
    return dict(apiVersion=API,kind='IPPool',metadata=dict(name='b300-ib-pool-'+letter,namespace=NS),
        spec=dict(subnet=str(subnet),perNodeBlockSize=32,nodeSelector=dict(nodeSelectorTerms=[term])))
pools=[manifest(r,n) for r,n in zip('abcdefgh',NET.subnets(new_prefix=21))]
wanted={p['metadata']['name']:p for p in pools}
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def say(*parts):
    print(*parts,flush=True)
    print(*parts,file=log,flush=True)
def cmd(args,data=None):
    p=subprocess.run(args,input=data,text=True,capture_output=True,timeout=50)
    if p.stderr and not p.returncode: say('NOTICE',p.stderr.strip()[:320])
    need(p.returncode==0,(p.stderr or p.stdout or str(p.returncode)).strip()[-750:])
    return p.stdout.strip()
def k(*args,body=None):
    return json.loads(cmd(['kubectl','--context',CTX,*args,'-o','json'],json.dumps(body) if body else None))
def ls(*args): return k('get',*args)['items']
def same(obj):
    name=obj['metadata']['name']
    need(obj['metadata'].get('namespace')==NS and name in wanted and not obj['metadata'].get('deletionTimestamp'),'Tên, namespace hoặc trạng thái pool không hợp lệ '+name)
    spec=dict(obj['spec'])
    # Some CRDs set harmless explicit boolean/empty defaults.
    if spec.get('defaultGateway') is False: spec.pop('defaultGateway')
    if spec.get('gateway') in ('',None): spec.pop('gateway',None)
    need(spec==wanted[name]['spec'],'Spec khác dự kiến, không ghi đè '+name+' '+str(spec)[:500])
def create(p,trial):
    need(p['kind']=='IPPool' and p['apiVersion']==API and p==wanted[p['metadata']['name']],'Sai manifest')
    result=k('create',*(['--dry-run=server'] if trial else []),'--validate=strict','-f','-',body=p)
    same(result)
    say('DRY-RUN OK' if trial else 'CREATED',p['metadata']['name'],p['spec']['subnet'])
def checknet(src,txt):
    if not txt or txt=='default': return
    if '-' in txt:
        a,b=map(ip.ip_address,txt.split('-',1))
        need(a.version==b.version and a<=b,'Range không hợp lệ '+txt)
        for n in ip.summarize_address_range(a,b): checknet(src,str(n))
        return
    n=ip.ip_network(txt,strict=False)
    if n.version!=4 or n.prefixlen==0: return
    need(not n.overlaps(NET),'Trùng dải B300 với '+src+' '+txt)
    if n.overlaps(RESERVED): say('REVIEW H200 sau này',src,txt)
def existing():
    seen=set()
    for obj in ls(KIND,'-A'):
        meta=obj['metadata']
        name=meta['name']
        if name in wanted and meta['namespace']==NS:
            same(obj)
            seen.add(name)
            s=obj.get('status') or {}
            say('EXISTS',name,obj['spec']['subnet'],'allocations',len(s.get('allocations') or []))
        else:
            checknet('NV-IPAM '+name,obj['spec']['subnet'])
            need(name not in wanted,'Trùng tên NV-IPAM '+name)
    return seen
def nodes():
    allnodes=ls('nodes')
    byname={n['metadata']['name']:n for n in allnodes}
    need(set(PILOT)<=set(byname),'Thiếu 02g/02h, kiểm tra lại cluster')
    return byname
def inactive(byname):
    for n,v in byname.items():
        tags=v['metadata'].get('labels',{})
        need(tags.get(LABEL)!='b300' and tags.get('b300-ib-pilot')!='enabled','Đã có nhãn trên '+n+'. Chỉ dùng status để kiểm tra trước.')
def controllers():
    ncps=ls('nicclusterpolicies.mellanox.com')
    need(len(ncps)==1 and ncps[0].get('status',{}).get('state','').lower()=='ready' and 'nvIpam' in ncps[0]['spec'],'Kiểm tra NCP/nvIpam')
    crd=k('get','crd',KIND)
    need(any(c['type']=='Established' and c['status']=='True' for c in crd['status']['conditions']),'CRD IPPool chưa Established')
    for typ,name in [('ds','nv-ipam-node'),('ds','kube-multus-ds'),('ds','cni-plugins-ds'),('deploy','nv-ipam-controller')]:
        v=k('get',typ,name,'-n',NS)
        s=v['status']
        count=s.get('desiredNumberScheduled') if typ=='ds' else v['spec']['replicas']
        ready=s.get('numberReady' if typ=='ds' else 'availableReplicas',0)
        say(name,ready,'/',count)
        need(ready==count and ready>0,'Kiểm tra '+name)
def network_checks(byname):
    for n in ['10.64.105.0/24','10.64.106.0/24','10.65.0.0/16','10.126.0.0/16','10.150.0.0/16']:
        checknet('BCM baseline',n)
    for name,v in byname.items():
        for x in v['spec'].get('podCIDRs',[]): checknet('podCIDR '+name,x)
        for x in v['status'].get('addresses',[]):
            if x['type'] in ('ExternalIP','InternalIP'): checknet(name,x['address'])
    for v in ls('ippools.crd.projectcalico.org'): checknet('Calico',v['spec']['cidr'])
    for v in ls('servicecidrs.networking.k8s.io'):
        for n in v['spec']['cidrs']: checknet('Service',n)
    for v in ls('ipaddresspools.metallb.io','-A'):
        for n in v['spec']['addresses']: checknet('MetalLB',n)
    # Inspect connected networks and non-default routes. No remote changes.
    for host in ['headnode']+sorted(byname):
        if host=='headnode':
            addresses=json.loads(cmd(['ip','-j','-4','addr','show']))
            routes=json.loads(cmd(['ip','-j','-4','route','show','table','all']))
        else:
            need(all(c in 'abcdefghijklmnopqrstuvwxyz0123456789.-' for c in host) and not host.startswith('-'),'Tên node không hợp lệ')
            raw=cmd(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',host,
                     'set -e; ip -j -4 addr show; echo __ROUTES__; ip -j -4 route show table all'])
            a,b=raw.split('__ROUTES__')
            addresses,routes=json.loads(a),json.loads(b)
        for a in addresses:
            for rec in a.get('addr_info',[]): checknet(host,rec['local']+'/'+str(rec['prefixlen']))
        for r in routes: checknet(host,r.get('dst'))
        say('IP/route OK',host)
def show_status():
    seen=existing()
    say('B300 IPPool',str(len(seen))+'/8')
    need(len(seen)==8,'Thiếu pool '+', '.join(sorted(set(wanted)-seen)))
    say('PASS 8/8 IPPool đúng spec. Chưa xác nhận cấp IP cho Pod hoặc RDMA.')
def main(mode):
    say('Log',folder/'headnode.log','|',mode)
    need(cmd(['kubectl','config','current-context'])==CTX,'Sai context, cần '+CTX)
    byname=nodes()
    say('Context',CTX,'| nodes',len(byname))
    say('Nodes rdma-fabric=b300',[n for n,v in byname.items() if v['metadata'].get('labels',{}).get(LABEL)=='b300'])
    if mode=='status':
        show_status()
        return
    inactive(byname)
    controllers()
    need(not ls('sriovnetworknodepolicies.sriovnetwork.openshift.io','-A'),'Đã có SR-IOV policy, rà soát selector trước.')
    network_checks(byname)
    seen=existing()
    for name,p in wanted.items():
        if name not in seen: create(p,True)
    (folder/'b300-pools.json').write_text(json.dumps(dict(apiVersion='v1',kind='List',items=pools),indent=2)+'\n')
    say('PASS kiểm tra 8 pool. Đã lưu bản đối chiếu ở',folder/'b300-pools.json')
    if mode=='plan':
        say('Không thay đổi cluster. Chưa kiểm tra được các dải bên ngoài bảng route, VPN, hoặc IPAM ngoài Kubernetes.')
        return
    inactive(nodes())
    for name,p in wanted.items():
        if name not in seen: create(p,False)
    show_status()
if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('mode',nargs='?',choices=['plan','create','status'],default='plan')
    mode=ap.parse_args().mode
    os.umask(0o077)
    folder=Path('b300-pools-'+mode+'-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    folder.mkdir(mode=0o700)
    with (folder/'headnode.log').open('x') as log:
        try: main(mode)
        except Exception as e:
            say('DỪNG',str(e))
            if mode=='create': say('Có thể đã tạo một số pool. Chạy status, xử lý lỗi rồi chạy lại create. Không tự xóa pool.')
            sys.exit(1)
