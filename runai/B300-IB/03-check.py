#!/usr/bin/env python3
"""Read-only preflight and readiness gate. Run once per target. No writes to cluster."""
import json, subprocess as sp, sys, re, ipaddress
from pathlib import Path
def need(ok,msg):
    if not ok: raise SystemExit("DỪNG: "+msg)
need(len(sys.argv)==4 and sys.argv[2] in ('before','ready'),"python3 03-check.py out before|ready NODE")
s=json.loads((Path(sys.argv[1])/'site.json').read_text())
node=sys.argv[3]; ready=sys.argv[2]=='ready'
op,ns=s['operatorNamespace'],s['projectNamespace']
need(node in s['nodes'] and re.fullmatch('[a-z0-9][a-z0-9.-]*',node),'Sai tên node')
def run(*args,**kw):
    return sp.check_output(args,text=True,**kw)
need(run('kubectl','config','current-context').strip()==s['context'],'Sai kube context')
def get(*args):
    return json.loads(run('kubectl','--context',s['context'],'get',*args,'-o','json'))
get('namespace',ns)
active={o['metadata']['name'] for o in get('node','-l','b300-ib-pilot=enabled')['items']}
need(active<=set(s['nodes']),f"Label đang chọn cả node ngoài pilot: {active}")
need((node in active)==ready,'Kiểm tra lại label pilot và chế độ before/ready')
n=get('node',node)
need(any(c['type']=='Ready' and c['status']=='True' for c in n['status']['conditions']),'Node chưa Ready')
resources=n['status']['allocatable']
need(int(resources.get('nvidia.com/gpu','0'))==8,'Cần node 8 GPU nguyên, kiểm tra MIG và GPU sharing')
pol=get('nicclusterpolicies.mellanox.com')['items']
need(len(pol)==1,'Kiểm tra NicClusterPolicy')
spec=pol[0]['spec']
need('multus' in spec.get('secondaryNetwork',{}) and 'nvIpam' in spec,'Kiểm tra Multus và nvIPAM. Nếu Multus do hệ thống khác quản lý, kiểm tra riêng trước khi điều chỉnh điều kiện này.')
need(pol[0].get('status',{}).get('state','').lower()=='ready','NicClusterPolicy chưa ready')
need(int(resources.get('rdma/ib_compute',0))==0,'Node còn quảng bá rdma/ib_compute. Phải tách các PF dùng chung trước.')
for field in ['rdmaSharedDevicePlugin','sriovDevicePlugin']:
    if field in spec:
        print('Rà soát selector của',field)
        need(s.get('verifiedDisjointPlugins',False) is True,'Dừng để loại trừ trùng PF. Xem hướng dẫn nếu plugin chỉ phục vụ card khác.')
for z in ('sriovnetworknodepolicies.sriovnetwork.openshift.io','sriovibnetworks.sriovnetwork.openshift.io','ippools.nv-ipam.nvidia.com'):
    for a in get(z,'-A')['items']:
        meta=a['metadata']
        if meta['name'].startswith('b300-ib-') and meta.get('namespace')==op: continue
        cfg=a['spec']
        if z.startswith('ippools.') and 'subnet' in cfg:
            for _,_,net,_ in s['rails']:
                need(not ipaddress.ip_network(net).overlaps(ipaddress.ip_network(cfg['subnet'],strict=False)), 'Chồng IP Pool '+meta['name'])
        if z.startswith('sriovnetworknode') and cfg.get('resourceName') in {'sriovib_resource_'+r[0] for r in s['rails']}:
            need(False,'Resource đã dùng bởi policy '+meta['name'])
if not ready:
    if node==s['nodes'][1] and s['nodes'][0] in active:
        prev=get('sriovnetworknodestates.sriovnetwork.openshift.io',s['nodes'][0],'-n',op)
        need(prev.get('status',{}).get('syncStatus')=='Succeeded','Node đầu chưa Succeeded')
    o=get('sriovnetworknodepolicies.sriovnetwork.openshift.io','-A')['items']
    for p in o:
        sel=p['spec'].get('nodeSelector',{})
        if all(n['metadata']['labels'].get(k)==v for k,v in sel.items()):
            need(False,'Node đã khớp policy khác: '+p['metadata']['name'])
    for pod in get('pods','-A','--field-selector','spec.nodeName='+node)['items']:
        if pod['status'].get('phase') in ['Succeeded','Failed']: continue
        if any(x['kind']=='DaemonSet' for x in pod['metadata'].get('ownerReferences',[])): continue
        for c in pod['spec'].get('containers',[]):
            req=c.get('resources',{})
            for a in ['requests','limits']:
                for k in req.get(a,{}):
                    need(not re.search('gpu|sriov|rdma',k,re.I),'Còn workload: '+pod['metadata']['name'])
else:
    st=get('sriovnetworknodestates.sriovnetwork.openshift.io',node,'-n',op)['status']
    need(st.get('syncStatus')=='Succeeded','SR-IOV chưa Succeeded')
    nad=get('network-attachment-definitions.k8s.cni.cncf.io','-n',ns)['items']
    byname={x['metadata']['name']:x for x in nad}
    for r,*_ in s['rails']:
        k=s['resourcePrefix']+'/sriovib_resource_'+r
        need(int(resources.get(k,0))==s['vfPerPF'],'Thiếu VF '+k)
        a=byname.get('b300-ib-'+r,{}).get('metadata',{}).get('annotations',{})
        need(a.get('k8s.v1.cni.cncf.io/resourceName')==k,'Kiểm tra NAD và prefix '+r)
remote=r"""
from pathlib import Path
import subprocess as sp,json,shutil
def cmd(*args):
    return sp.check_output(args,text=True)
def read(f):
    return f.read_text().strip() if f.exists() else ''
out=dict(ports={},lnet='',mounts='',networks=[])
out['mounts']=Path('/proc/mounts').read_text()
if shutil.which('lnetctl'): out['lnet']=cmd('lnetctl','net','show')
for rec in json.loads(cmd('ip','-j','-4','addr','show')):
    for a in rec['addr_info']:
        out['networks'].append(a['local']+'/'+str(a['prefixlen']))
for x in Path('/sys/class/net').iterdir():
    d=x/'device'
    if read(d/'vendor')!='0x15b3' or (d/'physfn').exists() or read(x/'type')!='32': continue
    bdf=d.resolve().name
    ports=list((d/'infiniband').glob('*/ports/*'))
    out['ports'][x.name]=dict(bdf=bdf,card=cmd('lspci','-Dnn','-s',bdf).strip(),
        total=read(d/'sriov_totalvfs'),now=read(d/'sriov_numvfs'),
        active=any('ACTIVE' in read(p/'state') and 'InfiniBand' in read(p/'link_layer') for p in ports))
print(json.dumps(out))
"""
h=json.loads(run('ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',node,'python3 -',input=remote))
need(' lustre ' not in h['mounts'] or h['lnet'],'Lustre đang mount nhưng không xác định được LNet')
for r,pf,cidr,_ in s['rails']:
    net=ipaddress.ip_network(cidr)
    for other in h['networks']:
        need(not net.overlaps(ipaddress.ip_interface(other).network),'Đụng mạng host '+other)
    p=h['ports'].get(pf,{})
    print(r,pf,p)
    need(p and p['active'] and re.search('ConnectX[- ]?8|15b3:1023',p['card'],re.I),'Cần PF ConnectX-8 IB Active, xác minh cả phiên bản pci.ids')
    need(not re.search(r'(?<![\w.-])'+re.escape(pf)+r'(?![\w.-])',h['lnet']),'PF đang dùng LNet '+pf)
    need(int(p['total'] or 0)>=s['vfPerPF'],'Firmware / PCI chưa sẵn sàng cho số VF yêu cầu')
    if ready: need(int(p['now'] or 0)==s['vfPerPF'],'Sai số VF đang hoạt động')
    else: need(int(p['now'] or 0) in [0,s['vfPerPF']],'Kiểm tra VF hiện hữu trước khi đổi số lượng')
print('Đạt các kiểm tra tự động',node,sys.argv[2],'. Vẫn cần đối chiếu cáp, firmware Current/Next Boot, UFM, Slurm, CIDR và cửa sổ bảo trì.')
