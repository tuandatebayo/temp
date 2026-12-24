#!/usr/bin/env python3
"""Headnode BCM 11, phase 1 only. Python 3.8+. No writes by default.
check: inventory, server dry-run, image cache and CNI checks (no pulls).
cache: same, additionally pull missing images via configured worker CRI.
deploy: repeat checks, create exactly one NEW NicClusterPolicy, wait.
status: read-only, including when policy was created by another admin.
smoke: temporary test pod on each pilot, one at a time, deleted by UID check.
No SR-IOV policy, label, drain, firmware, OFED, MTU or UFM changes.
"""
import argparse, datetime, json, os, re, shlex, subprocess, sys, time
from pathlib import Path

CTX='kubernetes-admin@default'
OP='network-operator'
NS='runai-test-project'
NCP='nicclusterpolicies.mellanox.com'
NAME='nic-cluster-policy'
CRD='ippools.nv-ipam.nvidia.com'
TAG='network-operator-v26.1.2'
PILOT=['hl3-dgx-b300-02'+x for x in 'gh']
EXPECTED={'hl3-dgx-b300-02'+x for x in 'acdfgh'}|{'dgx2-k8s-mt0'+x for x in '123'}
parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('mode',choices=['check','cache','deploy','status','smoke'],nargs='?',default='check')
parser.add_argument('--repo',default=os.environ.get('IB_REPO','nvcr.io/nvidia/mellanox'),help='Repository prefix, including path, without scheme or trailing slash')
parser.add_argument('--smoke-image',help='Trusted BusyBox image with sh and nslookup for smoke mode')
args=parser.parse_args()
if not re.fullmatch(r'[a-z0-9][a-z0-9.-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)*',args.repo):
    parser.error('Kiểm tra lại --repo')
if args.mode=='smoke' and (not args.smoke_image or re.search(r'\s',args.smoke_image)):
    parser.error('smoke cần --smoke-image với sh và nslookup')
os.umask(0o077)
base=Path('b300-'+args.mode+'-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
base.mkdir(mode=0o700)
log=(base/'headnode.log').open('x')
def say(*parts):
    print(*parts,flush=True)
    print(*parts,file=log,flush=True)
def need(test,msg):
    if not test: raise RuntimeError(msg)
def run(cmd,stdin=None,timeout=60):
    p=subprocess.run(cmd,input=stdin,text=True,capture_output=True,timeout=timeout)
    if p.returncode:
        raise RuntimeError(('exit '+str(p.returncode)+' '+p.stderr.strip()+' '+p.stdout.strip())[-1400:])
    if p.stderr.strip(): say(p.stderr.strip()[:400])
    return p.stdout.strip()
def k(*a,data=None,timeout=60):
    return run(['kubectl','--context',CTX,*a],json.dumps(data) if data else None,timeout)
def get(*a): return json.loads(k('get',*a,'-o','json'))
def items(*a): return get(*a)['items']
def plugin(x): return dict(image=x,repository=args.repo,version=TAG)
spec=dict(secondaryNetwork=dict(cniPlugins=plugin('plugins'),multus=plugin('multus-cni')),
          nvIpam=dict(**plugin('nvidia-k8s-ipam'),enableWebhook=False))
policy=dict(apiVersion='mellanox.com/v1alpha1',kind='NicClusterPolicy',metadata=dict(name=NAME),spec=spec)
images=[args.repo+'/'+x+':'+TAG for x in ['plugins','multus-cni','nvidia-k8s-ipam']]
def identity():
    need(run(['kubectl','config','current-context'])==CTX,'Sai context. Cần '+CTX)
    nodes=items('nodes')
    names={n['metadata']['name'] for n in nodes}
    say('Context',CTX,'| mode',args.mode,'| nodes',sorted(names))
    need(names==EXPECTED,'Danh sách node khác log gốc. Đối chiếu trước khi triển khai CNI cấp cluster.')
    for n in nodes:
        need(any(x['type']=='Ready' and x['status']=='True' for x in n['status']['conditions']),n['metadata']['name']+' chưa Ready')
    get('namespace',NS)
    return nodes
def report():
    say(k('get',NCP,'-o','wide'))
    say(k('get','ds,deploy,pods','-n',OP,'-o','wide'))
    say(k('get','crd',CRD,'--ignore-not-found') or 'CRD IPPool chưa xuất hiện')
    say(k('get','sriovnetworknodestates','-n',OP))
    say(k('get','pods','-n','calico-system','-o','wide'))
    say(k('get','events','-n',OP,'--field-selector','type=Warning','--sort-by=.metadata.creationTimestamp')[-1800:])
def ready():
    p=items(NCP)
    if len(p)!=1 or p[0]['metadata']['name']!=NAME: return False
    obj=p[0]
    s=obj.get('spec',{})
    if not ('nvIpam' in s and 'multus' in s.get('secondaryNetwork',{}) and 'cniPlugins' in s.get('secondaryNetwork',{})): return False
    if obj.get('status',{}).get('state','').lower()!='ready': return False
    raw=k('get','crd',CRD,'--ignore-not-found','-o','json')
    return bool(raw and any(c['type']=='Established' and c['status']=='True' for c in json.loads(raw)['status']['conditions']))
# Never output CNI config files, credentials, or registry pull error URLs.
REMOTE=r"""
set -eu
mode=$1
shift
echo "CNI /etc/cni/net.d"
test -d /opt/cni/bin
ls -1 /etc/cni/net.d/
ls /etc/cni/net.d/*calico*.conflist /etc/cni/net.d/*calico*.conf 2>/dev/null | grep -q calico || { echo "Cần kiểm tra đường dẫn Calico"; exit 2; }
if ls -1 /etc/cni/net.d | grep -qi multus; then echo "Đã có cấu hình Multus"; exit 3; fi
if command -v crictl >/dev/null && crictl images -q >/dev/null 2>&1; then
  tool=cri
elif command -v ctr >/dev/null && ctr -n k8s.io images ls -q >/dev/null 2>&1; then
  tool=ctr
else echo "Kiểm tra crictl, ctr hoặc runtime endpoint"; exit 4
fi
bad=0
for ref in "$@"; do
  if [ "$tool" = cri ]; then
    if crictl images -o json 2>/dev/null | grep -Fq '"'"$ref"'"'; then echo "CACHE $ref"; continue; fi
    if [ "$mode" = cache ]; then
      if timeout 120 crictl pull "$ref" >/dev/null 2>&1 && crictl images -o json 2>/dev/null | grep -Fq '"'"$ref"'"'; then
        echo "PULLED $ref"; continue
      fi
      echo "PULL FAILED $ref (kiểm tra registry mirror, CA, auth, tag)"
    fi
  elif ctr -n k8s.io images ls -q | grep -Fxq "$ref"; then echo "CTR CACHE $ref"; continue
  fi
  echo "MISSING $ref ($tool)"
  bad=1
done
exit "$bad"
"""
def check(nodes):
    need(not items(NCP),'Đã có NicClusterPolicy. Xem status, không tạo thêm hoặc ghi đè.')
    need(not any(n['metadata']['labels'].get('b300-ib-pilot')=='enabled' for n in nodes),'Đã có nhãn pilot.')
    for typ in ['sriovnetworknodepolicies','sriovibnetworks','network-attachment-definitions.k8s.cni.cncf.io']:
        need(not items(typ,'-A'),'Đã có '+typ+'. Kiểm tra triển khai hiện hữu.')
    for x in items('ds,deploy','-A'):
        name=x['metadata']['name']
        if re.search('multus|nv-?ipam|nvidia-k8s-ipam|rdma-shared|mofed|doca-driver',name,re.I):
            raise RuntimeError('Kiểm tra thành phần hiện hữu '+name)
    for dep in [OP,OP+'-sriov-network-operator']:
        d=get('deploy',dep,'-n',OP)
        need(d.get('status',{}).get('availableReplicas',0)>0,dep+' chưa sẵn sàng')
        say(dep,[c['image'] for c in d['spec']['template']['spec']['containers']])
    helm=run(['helm','--kube-context',CTX,'list','-n',OP,'-o','json'])
    need(any(h['name']==OP and h['chart']=='network-operator-26.1.2' and h['status']=='deployed' for h in json.loads(helm)),'Kiểm tra chart Network Operator 26.1.2')
    vals=json.loads(run(['helm','--kube-context',CTX,'get','values',OP,'-n',OP,'-a','-o','json']))
    for key,default in [('cniBinDirectory','/opt/cni/bin'),('cniNetworkDirectory','/etc/cni/net.d')]:
        value=vals.get('operator',{}).get(key) or default
        say(key,value)
        need(value.rstrip('/')==default,'Cần đối chiếu đường dẫn CNI tùy chỉnh')
    for node in PILOT:
        s=get('sriovnetworknodestates',node,'-n',OP)['status']
        need(s.get('syncStatus')=='Succeeded',node+' chưa đồng bộ SR-IOV')
        for p in s.get('interfaces',[]):
            if p.get('name') in ['ibo'+str(i) for i in range(6,14)] or '1023' in str(p.get('deviceID','')):
                say(node,{f:p.get(f) for f in ('name','pciAddress','linkType','numVfs','totalvfs','linkSpeed')})
    (base/'11-nicclusterpolicy.json').write_text(json.dumps(policy,indent=2)+'\n')
    say(k('create','--dry-run=server','--validate=strict','-f','-',data=policy))
    errors=[]
    for node in sorted(EXPECTED):
        say('===',node,'===')
        try:
            result=run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',node,shlex.join(['bash','-s','--',args.mode,*images])],REMOTE,410)
            say(result)
        except (RuntimeError,subprocess.TimeoutExpired) as exc:
            errors.append(node)
            say(node,'CHECK FAILED',str(exc)[:1200])
    need(not errors,'Kiểm tra CNI, SSH hoặc image cache trên '+', '.join(errors))
    say('PASS preflight. Chưa tạo tài nguyên Kubernetes.')
def smoke(node):
    pod=dict(apiVersion='v1',kind='Pod',metadata=dict(namespace=NS,generateName='b300-cni-smoke-'),
        spec=dict(automountServiceAccountToken=False,activeDeadlineSeconds=100,restartPolicy='Never',
            nodeSelector={'kubernetes.io/hostname':node},
            securityContext=dict(runAsNonRoot=True,runAsUser=65534,seccompProfile=dict(type='RuntimeDefault')),
            containers=[dict(name='dns',image=args.smoke_image,imagePullPolicy='IfNotPresent',
                command=['sh','-ec',"""ip -4 addr show dev eth0
domain=$(awk '/^search /{for(i=2;i<=NF;i++) if ($i ~ /^svc[.]/) {print $i; exit}}' /etc/resolv.conf)
test -n "$domain"
nslookup "kubernetes.default.$domain."
"""],
                securityContext=dict(allowPrivilegeEscalation=False,capabilities=dict(drop=['ALL'])),
                resources=dict(requests=dict(cpu='10m',memory='16Mi'),limits=dict(cpu='100m',memory='64Mi')))]))
    obj=json.loads(k('create','-f','-','-o','json',data=pod))
    name=obj['metadata']['name']
    say('Smoke',node,NS,name)
    try:
        for _ in range(55):
            state=get('pod',name,'-n',NS)
            phase=state.get('status',{}).get('phase')
            if phase in ('Succeeded','Failed'):
                say(k('logs','-n',NS,name,'-c','dns'))
                need(phase=='Succeeded' and state['spec'].get('nodeName')==node,'Lỗi smoke trên '+node)
                return
            time.sleep(2)
        say(k('get','events','-n',NS,'--field-selector','involvedObject.name='+name)[-1600:])
        raise RuntimeError('Smoke timeout trên '+node)
    finally:
        if get('pod',name,'-n',NS)['metadata']['uid']==obj['metadata']['uid']:
            say(k('delete','pod',name,'-n',NS,'--wait=false'))
def main():
    say('Log',log.name)
    nodes=identity()
    if args.mode=='status':
        report()
        need(ready(),'NCP hoặc IPPool CRD chưa sẵn sàng.')
        say('PASS NCP ready, IPPool CRD Established')
    elif args.mode=='smoke':
        need(ready(),'NCP hoặc IPPool CRD chưa sẵn sàng.')
        for n in PILOT: smoke(n)
        say('PASS eth0 và DNS trên hai pod, chưa kiểm tra VF/RDMA.')
    else:
        check(nodes)
        if args.mode!='deploy': return
        need(not items(NCP),'Đã có NCP, dừng.')
        say('CREATE cluster-wide NicClusterPolicy')
        say(k('create','--validate=strict','-f','-',data=policy))
        end=time.monotonic()+480
        while time.monotonic()<end:
            if ready():
                report()
                say('PASS NCP ready, IPPool CRD Established. Kiểm tra pod mới trước bước tiếp theo.')
                return
            time.sleep(8)
        report()
        raise RuntimeError('Hết thời gian chờ, giữ nguyên NCP để chẩn đoán. Chạy status.')
try:
    main()
except (RuntimeError,ValueError,OSError,KeyError,subprocess.TimeoutExpired) as e:
    say('DỪNG',str(e))
    if args.mode=='deploy': say('Kiểm tra lại bằng status trước khi thử tiếp. Không tự xóa NCP hay CRD.')
    sys.exit(1)
