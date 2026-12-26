#!/usr/bin/env python3
"""Two temporary Run:ai-scheduled Pods in runai-test-project."""
import os,sys,uuid,time,datetime,ipaddress,json,shlex,re,concurrent.futures,signal,subprocess
from pathlib import Path
import fleet as f
from fleet import say,need,command,k,ls,CTX,NS,RAILS,IMAGE,ROOT
QUEUE=os.getenv('RUNAI_QUEUE','')
ANNO='k8s.v1.cni.cncf.io/networks'
NETS=','.join(f.name(r)+'@rail'+r for r in RAILS)
def manifest(n,ident,index):
    labels={'b300-nccl-check':ident}
    if QUEUE: labels['runai/queue']=QUEUE
    req={'nvidia.com/gpu':'8',**{'nvidia.com/'+f.resource(r):'1' for r in RAILS}}
    c=dict(name='trainer',image=IMAGE,imagePullPolicy='IfNotPresent',command=['sleep','1800'],
        resources=dict(requests=req.copy(),limits=req.copy()),securityContext=dict(capabilities=dict(add=['IPC_LOCK'])),
        volumeMounts=[dict(name='shm',mountPath='/dev/shm')])
    return dict(apiVersion='v1',kind='Pod',metadata=dict(name='b300-nccl-'+ident+'-'+str(index),
        namespace=NS,labels=labels,annotations={ANNO:NETS}),spec=dict(
        nodeSelector={**f.SELECT,'kubernetes.io/hostname':n},schedulerName='runai-scheduler',
        restartPolicy='Never',terminationGracePeriodSeconds=5,activeDeadlineSeconds=1800,
        volumes=[dict(name='shm',emptyDir=dict(medium='Memory',sizeLimit='8Gi'))],containers=[c]))
def checkspec(p,n,source):
    s=p['spec']
    need(s.get('schedulerName')=='runai-scheduler' and s.get('nodeSelector',{}).get('kubernetes.io/hostname')==n,'Kiểm tra scheduler/selector')
    c=next(x for x in s['containers'] if x['name']=='trainer')
    for key,count in source['spec']['containers'][0]['resources']['limits'].items():
        need(c['resources']['limits'][key]==count,'Admission đổi '+key)
def addresses(p,n):
    need(p['spec']['nodeName']==n,'Sai worker '+n)
    status=json.loads(p['metadata']['annotations']['k8s.v1.cni.cncf.io/network-status'])
    addrs=[]
    for i,r in enumerate(RAILS):
        net=ipaddress.ip_network('172.28.%d.0/21'%(i*8))
        vals=[ipaddress.ip_interface(ip).ip for info in status if info.get('interface')=='rail'+r and
              info.get('name','').split('/')[-1]==f.name(r) for ip in info.get('ips',[])]
        need(len(vals)==1 and vals[0] in net,n+' kiểm tra IP '+r)
        addrs.extend(vals)
    say('NETWORK_OK',n,'eth0',p['status']['podIP'],'VF',*[str(x) for x in addrs])
    return addrs
def events(name):
    try: say(command(['kubectl','--context',CTX,'-n',NS,'get','events','--field-selector','involvedObject.name='+name,'--sort-by=.metadata.creationTimestamp'])[-1800:])
    except Exception as e: say(str(e))
def run_worker(i,pod,addr):
    path=f.folder/('node-'+str(i)+'.log')
    shell='set -eu; t=$(mktemp /tmp/b300-nccl-XXXXXX); trap \'rm -f "$t"\' EXIT; cat > "$t"; python3 -u "$t" "$1" "$2"'
    with path.open('w') as out:
        result=subprocess.run(['kubectl','--context',CTX,'-n',NS,'exec','-i',pod,'-c','trainer','--',
            'bash','-ec',shell,'_',str(i),addr],text=True,input=(ROOT/'worker.py').read_text(),
            stdout=out,stderr=subprocess.STDOUT,timeout=465)
    data=path.read_text(errors='replace')
    ranks=set(map(int,re.findall(r'ALLREDUCE_OK rank=(\d+) sum=136',data)))
    say('Worker',i,path,'ranks',sorted(ranks),'GDRDMA log lines',sum('GDRDMA' in x for x in data.splitlines()))
    for line in data.splitlines():
        if line.startswith(('COUNTER_DELTA','VF ','HCA filter','WORKER_OK')): say(line)
    if result.returncode or ranks!=set(range(i*8,i*8+8)) or 'WORKER_OK '+str(i) not in data:
        say(data[-1400:]); return False
    return True
def pair(code):
    nodes=['hl3-dgx-b300-02'+x for x in code]
    ident=uuid.uuid4().hex[:10]
    say('Pair',code,'Run:ai scheduler',NS,'queue',QUEUE or '(namespace default)','image',IMAGE)
    f.inspect_pools()
    need(f.nad_count(f.inventory())==8,'Thiếu NAD')
    for n in nodes:
        need(f.stable(n),'Node chưa sẵn sàng '+n)
        if not f.cache(n,IMAGE): say('Chưa có image. Kubelet sẽ dùng IfNotPresent qua registry/mirror.')
        obj=k('get','node',n)
        need(obj['metadata']['labels'].get('kubernetes.io/hostname')==n,'Kiểm tra hostname')
        for p in ls('pods','-A','--field-selector','spec.nodeName='+n):
            if p.get('status',{}).get('phase') in ('Succeeded','Failed'): continue
            for c in p['spec']['containers']:
                for section in ['requests','limits']:
                    need(not int(c.get('resources',{}).get(section,{}).get('nvidia.com/gpu','0')),n+' đã có GPU workload')
        pids=command(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',n,'nvidia-smi --query-compute-apps=pid --format=csv,noheader,nounits'])
        need(not pids,'GPU đang chạy trên '+n)
    specs=[manifest(n,ident,i) for i,n in enumerate(nodes)]
    for spec,n in zip(specs,nodes):
        checkspec(k('create','--dry-run=server','-f','-',body=spec),n,spec)
    created={}
    try:
        for spec,n in zip(specs,nodes):
            pod=k('create','-f','-',body=spec)
            created[pod['metadata']['name']]=pod['metadata']['uid']
            say('POD',pod['metadata']['name'])
            checkspec(pod,n,spec)
        deadline=time.monotonic()+900
        while True:
            pods=[k('get','pod',pn,'-n',NS) for pn in created]
            for p in pods:
                m=p['metadata']
                need(m['uid']==created[m['name']] and p['status'].get('phase') not in ('Failed','Succeeded'),'Pod đổi UID hoặc đã dừng')
            if all(f.isready(p) for p in pods): break
            say('Chờ quota/scheduler, image hoặc CNI',*[p['status'].get('phase') for p in pods])
            need(time.monotonic()<deadline,'Timeout, kiểm tra events')
            time.sleep(10)
        addrs=addresses(pods[0],nodes[0])+addresses(pods[1],nodes[1])
        need(len(set(addrs))==16,'Trùng IP')
        master=str(ipaddress.IPv4Address(pods[0]['status']['podIP']))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            runs=[ex.submit(run_worker,i,pn,master) for i,pn in enumerate(created)]
            passed=[task.result() for task in runs]
        need(all(passed),'NCCL chưa đạt, xem node-0.log và node-1.log')
        say('PASS NCCL/IB',code,'16/16 ranks sum=136. Kiểm tra riêng GDRDMA và lưu lượng trên từng rail.')
    except BaseException:
        for pn in created: events(pn)
        raise
    finally:
        for pn,uid in created.items():
            try:
                m=k('get','pod',pn,'-n',NS)['metadata']
                if uid==m['uid'] and m['labels'].get('b300-nccl-check')==ident:
                    say(command(['kubectl','--context',CTX,'-n',NS,'delete','pod',pn,'--wait=false']))
            except Exception as e: say('Kiểm tra dọn Pod',pn,e)
def main():
    os.umask(0o077)
    code=sys.argv[1] if len(sys.argv)>1 else 'gh'
    need(code in ('gh','ac','df','all','rest'),'Chọn gh, ac, df, rest hoặc all')
    need(command(['kubectl','config','current-context'])==CTX,'Sai context')
    f.folder=Path('nccl-'+code+'-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    f.folder.mkdir(mode=0o700)
    with (f.folder/'test.log').open('x') as f.log:
        say('Log',f.folder)
        try:
            for group in {'all':['gh','ac','df'],'rest':['ac','df']}.get(code,[code]): pair(group)
        except Exception as e:
            say('TEST FAILED',e);sys.exit(1)
if __name__=='__main__':
    signal.signal(signal.SIGTERM,lambda *_: sys.exit(143))
    main()
