"""Run inside NGC PyTorch container. No package downloads."""
import os,sys,time,socket,datetime,subprocess
from pathlib import Path
def read(p):
    try: return p.read_text().strip()
    except OSError: return ''
def check(ok,msg):
    if not ok: raise RuntimeError(msg)
def railmap():
    names=[]
    for r in 'abcdefgh':
        dev=Path('/sys/class/net/rail'+r)
        check(dev.exists(),'Missing rail'+r)
        matches=list((dev/'device/infiniband').glob('*'))
        if not matches:
            matches=[h for h in Path('/sys/class/infiniband').glob('*')
                if any(read(f)=='rail'+r for f in h.glob('ports/1/gid_attrs/ndevs/*'))]
        if len(matches)==1: names.append(matches[0].name)
    verbs=list(Path('/dev/infiniband').glob('uverbs*'))
    check(len(verbs)>=8,'Less than 8 /dev/infiniband/uverbs devices')
    if len(set(names))!=8:
        names=[read(Path('/sys/class/infiniband_verbs')/d.name/'ibdev') for d in verbs]
        check(len(names)==8 and all(names) and len(set(names))==8,'Cannot resolve 8 unique VF HCAs. Check device isolation.')
        print('HCA list from uverbs, rail order not established',flush=True)
    for h in names:
        p=Path('/sys/class/infiniband')/h/'ports/1'
        st=read(p/'state')
        print('VF',h,st,'LID',read(p/'lid'),'PKey',read(p/'pkeys/0'),flush=True)
        check(st.split()[-1:] == ['ACTIVE'],'VF is not ACTIVE '+h)
    return names
def counters(hcas):
    return {(h,t):read(Path('/sys/class/infiniband')/h/'ports/1/counters'/t) for h in hcas for t in ('port_xmit_data','port_rcv_data')}
def master():
    print('DNS',socket.gethostbyname('kubernetes.default.svc'),flush=True)
    names=railmap()
    env=os.environ.copy()
    env.update(NCCL_NET='IB',NCCL_IB_DISABLE='0', NCCL_SOCKET_IFNAME='=eth0',
      NCCL_IB_HCA='='+','.join(x+':1' for x in names),NCCL_DEBUG='INFO',
      NCCL_DEBUG_SUBSYS='INIT,NET,GRAPH',OMP_NUM_THREADS='1',PYTHONUNBUFFERED='1')
    env.pop('NCCL_DEBUG_FILE',None)
    print('HCA filter',env['NCCL_IB_HCA'],flush=True)
    before=counters(names)
    subprocess.run([sys.executable,'-m','torch.distributed.run','--nnodes=2','--nproc-per-node=8',
        '--node-rank='+sys.argv[1],'--master-addr='+sys.argv[2],'--master-port='+os.environ.get('B300_TEST_PORT','29579'),
        '--max-restarts=0',__file__,'rank'],env=env,timeout=420,check=True)
    after=counters(names)
    for h in names:
        results=[]
        for t in ('port_xmit_data','port_rcv_data'):
            a,b=before[h,t],after[h,t]
            results.append(str(int(b)-int(a)) if a.isdecimal() and b.isdecimal() else 'NA')
        print('COUNTER_DELTA',h,'tx/rx (raw)',*results,flush=True)
    print('WORKER_OK',sys.argv[1],flush=True)
def rank():
    import torch,torch.distributed as dist
    l=int(os.environ['LOCAL_RANK'])
    check(torch.cuda.device_count()==8,'Need exactly 8 GPUs')
    torch.cuda.set_device(l)
    dist.init_process_group('nccl',timeout=datetime.timedelta(seconds=150))
    check(dist.get_world_size()==16,'Need 16 ranks')
    r=dist.get_rank()
    x=torch.empty(16*1024*1024,dtype=torch.float32,device='cuda')
    for _ in range(8):
        x.fill_(r+1)
        dist.all_reduce(x)
        check((x==136).all().item(),'Incorrect all_reduce')
    print('ALLREDUCE_OK rank=%d sum=136'%r,flush=True)
    dist.destroy_process_group()
if __name__=='__main__':
    if sys.argv[1]=='rank': rank()
    else: master()
