#!/usr/bin/env python3
"""Offline renderer. No kubectl calls. Python >=3.8, standard library."""
import ipaddress as ip
import re, json, sys
from pathlib import Path

def check(test, msg):
    if not test:
        raise SystemExit("DỪNG: "+msg)

def yaml(v, indent=0):
    pad=' '*indent
    if isinstance(v,dict) and v:
        pairs=[(k+':',x) for k,x in v.items()]
    elif isinstance(v,list) and v:
        pairs=[('-',x) for x in v]
    else:
        return pad+json.dumps(v,ensure_ascii=False)
    lines=[]
    for k,x in pairs:
        if isinstance(x,(list,dict)) and x:
            lines.append(pad+k+'\n'+yaml(x,indent+2))
        else:
            lines.append(pad+k+' '+json.dumps(x,ensure_ascii=False))
    return '\n'.join(lines)

check(len(sys.argv)==3,"python3 02-render.py site.json out")
s=json.loads(Path(sys.argv[1]).read_text())
out=Path(sys.argv[2])
check(not out.exists(),"Chọn thư mục đầu ra mới")
op,ns=s['operatorNamespace'],s['projectNamespace']
nodes=s['nodes']
prefix=s['resourcePrefix']
check(s['context'] and 'REPLACE' not in s['context'],"Điền context thật")
check(len(nodes)==len(set(nodes))==2,"Chọn 2 node riêng biệt")
for x in [op,ns,prefix,*nodes]:
    check(re.fullmatch(r'[a-z0-9][a-z0-9.-]*[a-z0-9]',x),"Tên không hợp lệ: "+x)
check(ns!=op and ns not in ['default','kube-system','runai','runai-backend'],"Chọn namespace project thử riêng")
vf=s['vfPerPF']
block=s['blockSize']
check(type(vf)==int and 1<=vf<=8,"Pilot hỗ trợ 1..8 VF/PF")
check(type(block)==int and block>=vf and (block & (block-1))==0,"blockSize cần đủ lớn và là lũy thừa của 2")
check(s['reservedCIDRs'],"Nhập các CIDR đang dùng và cần tránh")
reserved=[ip.IPv4Network(x) for x in s['reservedCIDRs']]
rails=s['rails']
check([r[0] for r in rails]==list('abcdefgh'),"Cần đúng 8 rail a..h")
check(len({r[1] for r in rails})==8,"Trùng PF")
for r,pf,cidr,gw in rails:
    check(re.fullmatch(r'[A-Za-z0-9_.-]{1,15}',pf) and not pf.startswith('PF_'),"Chưa điền PF "+r)
    net=ip.IPv4Network(cidr); g=ip.IPv4Address(gw)
    check(net.num_addresses>=15*block+3,"Subnet quá nhỏ cho 15 node: "+cidr)
    check(g in net and g not in (net.network_address,net.broadcast_address),"Gateway sai "+gw)
    for other in reserved:
        check(not net.overlaps(other),f"{net} chồng lấn {other}")
    reserved.append(net)
image=s['testImage']
check('REPLACE' not in image and '/' in image and not re.search(r'\s',image),"Điền image PyTorch offline")
check(s['repo'] and not s['repo'].endswith('/'),"Kiểm tra repo")
out.mkdir(mode=0o700)
def write(name,*items):
    (out/name).write_text('\n---\n'.join(yaml(i) for i in items)+'\n')
def obj(kind,name,spec,api='sriovnetwork.openshift.io/v1',namespace=op):
    meta={'name':name}
    if namespace: meta.update(namespace=namespace)
    return dict(apiVersion=api,kind=kind,metadata=meta,spec=spec)
sel={'b300-ib-pilot':'enabled'}
def plugin(name):
    return dict(image=name,repository=s['repo'],version='network-operator-v26.1.2')
# Overlay for new SR-IOV subchart only. Do not override existing config daemon placement.
write('10-enable-sriov.yaml',{'sriovNetworkOperator':{'enabled':True}})
network=dict(secondaryNetwork=dict(cniPlugins=plugin('plugins'),multus=plugin('multus-cni')),
             nvIpam=dict(**plugin('nvidia-k8s-ipam'),enableWebhook=False))
write('11-new-nic-policy.yaml',obj('NicClusterPolicy','nic-cluster-policy',network,'mellanox.com/v1alpha1',None))
(out/'11-merge.json').write_text(json.dumps(dict(spec=network),indent=2)+'\n')
write('20-rollout.yaml',obj('SriovNetworkPoolConfig','b300-ib-serial',dict(maxUnavailable=1,nodeSelector=dict(matchLabels=sel))))
pools=[]; policies=[]; nets=[]; limits={}; attachments=[]
for r,pf,cidr,gw in rails:
    pool='b300-ib-pool-'+r; res='sriovib_resource_'+r; name='b300-ib-'+r
    term={'matchExpressions':[dict(key='b300-ib-pilot',operator='In',values=['enabled'])]}
    pools.append(obj('IPPool',pool,dict(subnet=cidr,perNodeBlockSize=block,gateway=gw,
                nodeSelector=dict(nodeSelectorTerms=[term])),'nv-ipam.nvidia.com/v1alpha1'))
    policies.append(obj('SriovNetworkNodePolicy',name,dict(deviceType='netdevice',nodeSelector=sel,
                nicSelector=dict(vendor='15b3',pfNames=[pf]),linkType='IB',isRdma=True,
                numVfs=vf,priority=90,resourceName=res)))
    nets.append(obj('SriovIBNetwork',name,dict(networkNamespace=ns,linkState='enable',resourceName=res,
                ipam=json.dumps(dict(type='nv-ipam',poolName=pool,poolType='IPPool')))))
    limits[prefix+'/'+res]='1'
    attachments.append(name)
write('21-pools.yaml',*pools)
write('30-policies.yaml',*policies)
write('31-networks.yaml',*nets)
ann={'k8s.v1.cni.cncf.io/networks':','.join(attachments)}
(out/'runai.txt').write_text('Project namespace = '+ns+'\nGPU devices = 8\n'+
    '\n'.join(k+' = '+v for k,v in limits.items())+'\n\nPod annotation\n'+
    '\n'.join(k+' = '+v for k,v in ann.items())+'\n')
# torchrun pods use Kubernetes primary IP for rendezvous, RDMA for NCCL collectives.
vol=[dict(name='shm',emptyDir=dict(medium='Memory',sizeLimit='8Gi'))]
mounts=[dict(name='shm',mountPath='/dev/shm')]
def worker_container(name):
    return dict(name=name,image=image,imagePullPolicy='IfNotPresent',
        securityContext=dict(capabilities=dict(add=['IPC_LOCK'])),
        resources=dict(limits={'nvidia.com/gpu':'8',**limits}),volumeMounts=mounts)
for i,n in enumerate(nodes):
    c=worker_container('test')
    c.update(command=['/bin/bash','-lc','sleep 3600'])
    affinity={'nodeAffinity':{'requiredDuringSchedulingIgnoredDuringExecution':
      {'nodeSelectorTerms':[{'matchFields':[{'key':'metadata.name','operator':'In','values':[n]}]}]}}}
    pod=obj('Pod','b300-ib-test-'+str(i),dict(restartPolicy='Never',nodeSelector=sel,affinity=affinity,
          activeDeadlineSeconds=3600,containers=[c],volumes=vol),'v1',ns)
    pod['metadata']['annotations']=ann
    write(f'40-test-{i}.yaml',pod)
# Optional benchmark using an offline image with MPI, sshd and nccl-tests already installed.
c=worker_container('mpi-worker')
c['securityContext'].update(runAsUser=0)
c.update(command=['/bin/bash','-lc'],args=['set -e; mkdir -p /run/sshd; ssh-keygen -A; exec /usr/sbin/sshd -De -p 2222 -o StrictModes=no'])
launcher=dict(name='mpi-launcher',image=image,imagePullPolicy='IfNotPresent',securityContext=dict(runAsUser=0),
    command=['/bin/bash','-lc'],args=['set -e; export NCCL_DEBUG=INFO NCCL_DEBUG_SUBSYS=INIT,NET,GRAPH NCCL_SOCKET_IFNAME="=eth0" NCCL_NET=IB; mpirun --allow-run-as-root -np 16 --map-by ppr:8:node --bind-to none -mca pml ob1 -mca btl ^openib -mca btl_tcp_if_include eth0 -mca oob_tcp_if_include eth0 -mca plm_rsh_args "-p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i /root/.ssh/id_rsa" -x NCCL_DEBUG -x NCCL_DEBUG_SUBSYS -x NCCL_SOCKET_IFNAME -x NCCL_NET /usr/local/bin/all_reduce_perf_mpi -b 16 -e 16G -f 2 -g 1'])
job=obj('MPIJob','b300-ib-nccl',dict(slotsPerWorker=8,launcherCreationPolicy='WaitForWorkersReady',
     runPolicy=dict(cleanPodPolicy='Running',backoffLimit=0,activeDeadlineSeconds=1800),
     sshAuthMountPath='/root/.ssh',mpiReplicaSpecs=dict(
     Launcher=dict(replicas=1,template=dict(spec=dict(restartPolicy='Never',containers=[launcher]))),
     Worker=dict(replicas=2,template=dict(metadata=dict(annotations=ann),spec=dict(restartPolicy='Never',nodeSelector=sel,
         containers=[c],volumes=vol,affinity={'nodeAffinity':{'requiredDuringSchedulingIgnoredDuringExecution':
         {'nodeSelectorTerms':[{'matchFields':[dict(key='metadata.name',operator='In',values=nodes)]}]}}}))))),
     'kubeflow.org/v2beta1',ns)
write('50-mpi-optional.yaml',job)
(out/'site.json').write_text(json.dumps(s,indent=2)+'\n')
print("Đã tạo vào",out,". Chưa thay đổi cluster. Đọc README.md, không apply cả thư mục.")
