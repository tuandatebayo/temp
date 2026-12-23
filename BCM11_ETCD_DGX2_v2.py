#!/usr/bin/env python3
"""Version 2. DGX2 only. Run on dgx2-bcm-hn01a as root. Default --check is read-only on the masters.
--apply repeats checks, pauses static API servers, stops etcd via BCM, saves MT03,
activates the staged data, starts etcd concurrently, returns manifests after quorum.
--status never switches data. --resume-api only returns saved manifests after quorum.
Never mix the old and restored Raft directories. Keep the protected backups.
"""
import concurrent.futures as cf
import fcntl, hashlib, json, os, re, shlex, shutil, subprocess as sp
import sys, tarfile, time
from pathlib import Path

ROOT = Path('/root/etcd-emergency-20261222-164046')
DB = ROOT/'mt03-etcd.db'
RUN = ROOT/'production-7171183'
TAG = 'dgx2-7171183'
OLD = '/var/lib/etcd.before-' + TAG
HOLD = '/etc/kubernetes/.hold-' + TAG
NEW3 = '/var/lib/etcd-stage-' + TAG
NODES = (1, 2, 3)
HOST = {i:f'dgx2-k8s-mt0{i}' for i in NODES}
IP = {i:f'10.64.105.{102+i}' for i in NODES}
EP = {i:'https://'+IP[i]+':2379' for i in NODES}
PKI = '/etc/kubernetes/pki/default'
CTL = '/cm/local/apps/etcd/current/bin/etcdctl'
REV = 7171183
TARGET = REV + 1000000000
MT03_ID = 0x5b5fe12112278841
# Only MT03's live identity is pinned. Check all restored identities by membership/URL.
SSH = ['ssh','-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
       '-o','ConnectTimeout=7','-o','ServerAliveInterval=10','-o','ServerAliveCountMax=3']
LOG = None
def say(*args):
    print(*args, flush=True)
    if LOG: print(*args, file=LOG, flush=True)
def require(ok, msg):
    if not ok: raise RuntimeError(msg)
def run(cmd, timeout=60, quiet=False, data=None, env=None):
    p=sp.run(cmd,input=data if data is not None else b'',stdout=sp.PIPE,
             stderr=sp.PIPE,timeout=timeout,env=env)
    out=p.stdout.decode(errors='replace').strip()
    err=p.stderr.decode(errors='replace').strip()
    if err: say(err[-1200:])
    if out and (not quiet or p.returncode): say(out[-3000:])
    require(p.returncode==0, f'{cmd[0]} exit {p.returncode}: {cmd[1:3]}')
    return out
def ssh(i,cmd):
    return SSH+['root@'+HOST[i],cmd]
def remote(i,script,*args,quiet=False,timeout=70):
    cmd='bash -s -- '+' '.join(map(shlex.quote,map(str,args)))
    pre='set -Eeuo pipefail\numask 077\ntrap \'echo "REMOTE STOP line $LINENO" >&2\' ERR\n'
    pre+=f'test "$(hostname -s)" = {HOST[i]}\n'
    try: return run(ssh(i,cmd),timeout,quiet,(pre+script+'\n').encode())
    except Exception as exc: raise RuntimeError(f'{HOST[i]}: {exc}') from exc
# Never retry a mutating operation on a timeout. Its outcome can be unknown.
RPC = re.compile(r'RPC\s+error|CMMon::getLabeledEntities|timeout was reached|timed out|connection refused|failed to connect', re.I)
def bcm_read(query):
    """Discard the entire reply on any BCM RPC failure, including exit status zero."""
    for attempt in range(1,4):
        say(f'BCM read {attempt}/3: {query}')
        try:
            p=sp.run(['cmsh','-c',query],input=b'',stdout=sp.PIPE,stderr=sp.PIPE,timeout=45)
            out=p.stdout.decode(errors='replace').strip()
            err=p.stderr.decode(errors='replace').strip()
            if err: say('cmsh stderr:',err[-2000:])
            if out: say(out[-3000:])
            if p.returncode==0 and out and not RPC.search(out+'\n'+err):
                return out
            say('Discarded incomplete or failed reply. cmsh exit',p.returncode)
        except sp.TimeoutExpired:
            say('No cmsh response within 45s')
        if attempt<3: time.sleep(2*attempt)
    raise RuntimeError('BCM read failed three times: '+query+'. Review CMMon/CMDaemon connectivity. No bypass.')

def check_overlay(overlay):
    reply=bcm_read(f'configurationoverlay; use {overlay}; get nodes')
    names=reply.replace(',',' ').split()
    # cmsh can print one compressed range or one hostname per line.
    if names==[HOST[1]+'..'+HOST[3]]: names=list(HOST.values())
    expected=set(HOST.values())
    missing=sorted(expected-set(names))
    extra=sorted(set(names)-expected)
    require(not missing and not extra and len(names)==3,
            f'Overlay {overlay}: missing={missing}, unexpected={extra}, count={len(names)}')
    say('OVERLAY PASS',overlay,sorted(names))

def bcm(i,op):
    cmd=f'device; use {HOST[i]}; services; {op} etcd'
    if op=='status': return bcm_read(cmd)
    require(op in ('stop','start'),'Unexpected BCM action')
    return run(['cmsh','-c',cmd],timeout=165)
def etc(nodes,*args,quiet=False):
    return run([CTL,'--endpoints='+','.join(EP[i] for i in nodes),
       '--cacert='+PKI+'/etcd/ca.crt','--cert='+PKI+'/apiserver-etcd-client.crt',
       '--key='+PKI+'/apiserver-etcd-client.key','--dial-timeout=3s','--command-timeout=6s',
       *args],timeout=25,quiet=quiet,env={'PATH':'/usr/bin:/bin','ETCDCTL_API':'3'})
def status(i):
    return json.loads(etc([i],'endpoint','status','-w','json',quiet=True))[0]['Status']
def parallel(fn):
    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        jobs={i:pool.submit(fn,i) for i in NODES}
        errors=[]
        for i,f in jobs.items():
            try: f.result()
            except Exception as e: errors.append(f'{HOST[i]} {e}')
        require(not errors,' | '.join(errors))
def original():
    s=status(3)
    say('MT03 live revision',s['header']['revision'],'leader',s.get('leader',0))
    require(s['header']['revision']==REV and not s.get('leader',0)
            and s['header']['member_id']==MT03_ID, 'MT03 state changed. Reassess snapshot.')
    for i in (1,2):
        remote(i,'test "$(systemctl is-active etcd || :)" = failed || test "$(systemctl is-active etcd || :)" = inactive\nif pgrep -x etcd; then exit 1; fi')
def fingerprint(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(2**20),b''): h.update(b)
    return h.hexdigest()
def one(seq,what):
    items=list(seq)
    require(len(items)==1,f'Expected one {what}, found {items}')
    return items[0]
def inspect_files():
    expected=one(set(l.split()[0] for l in (ROOT/'diagnosis.log').read_text().splitlines()
               if l.split()[1:]==[str(DB)] and re.fullmatch('[a-f0-9]{64}',l.split()[0])),'SHA256')
    require(fingerprint(DB)==expected,'Snapshot checksum mismatch')
    table=run([CTL,'snapshot','status',str(DB),'-w','table'],
        env={'PATH':'/usr/bin:/bin','ETCDCTL_API':'3'})
    require(any([v.strip().lower() for v in line.split('|')][1:4] ==
                ['8157dbf1',str(REV),'8161'] for line in table.splitlines()),
            'Unexpected snapshot metadata')
    src=one((p for p in ROOT.glob('mt03-stage-????????') if (p/'check.log').is_file()
         and 'TLS + MT03 OFFLINE PASS' in (p/'check.log').read_text()),'MT03 stage')
    require(not src.is_symlink() and (src/'data/member/snap/db').stat().st_size>0
            and list((src/'data/member/wal').glob('*.wal')),'Incomplete MT03 stage')
    require(not any(p.is_symlink() for p in (src/'data').rglob('*')),'MT03 stage symlink')
    return expected,src

PREFLIGHT=r'''
ip -4 -o addr | grep -F " $1/"
test -d /var/lib/etcd
test ! -L /var/lib/etcd
test ! -e "$2"
test ! -L "$2"
test ! -e "$3"
test ! -L "$3"
if mountpoint -q /var/lib/etcd; then echo "Unexpected dedicated mount"; exit 1; fi
test "$(stat -c %d /var/lib)" = "$(stat -c %d /var/lib/etcd)"
df -h /var/lib
test "$(df -Pk /var/lib | awk 'END{print $4}')" -gt 1048576
id etcd
getent group etcd
c=/cm/local/apps/etcd/var/etc/etcd.conf
grep -F -- "--name=$(hostname -s) " "$c"
grep -F -- "--initial-advertise-peer-urls=https://$1:2380 " "$c"
grep -F -- '--data-dir=/var/lib/etcd ' "$c"
grep -F -- '--initial-cluster-token=kube-default ' "$c"
for k in 1 2 3; do grep -Fq "dgx2-k8s-mt0$k=https://10.64.105.$((102+k)):2380" "$c"; done
cd /etc/kubernetes/pki/default
printf '%s  etcd/ca.crt\n' "$4" | sha256sum -c -
for f in apiserver-etcd-client etcd/etcd-member; do
  openssl verify -CAfile etcd/ca.crt -purpose sslserver -verify_ip "$1" "$f.crt"
  openssl verify -CAfile etcd/ca.crt -purpose sslclient "$f.crt"
  a=$(openssl x509 -in "$f.crt" -pubkey -noout)
  b=$(openssl pkey -in "$f.key" -passin pass: -pubout)
  test "$a" = "$b"
done
test -d /etc/kubernetes/manifests
m=/etc/kubernetes/manifests/kube-apiserver.yaml
if test -s "$m"; then
  test ! -L "$m"
  systemctl is-active kubelet
  echo 'API manifest present'
else
  test "$1" = 10.64.105.104
  if pgrep -x kube-apiserver; then exit 1; fi
  echo 'MT02 has no API manifest'
fi
if test "$1" = 10.64.105.105; then
  test ! -e "$5"
  test ! -L "$5"
  test -s /var/lib/etcd/member/snap/db
  du -sh /var/lib/etcd
fi
'''
STAGE=r'''
test ! -L "$1"
test ! -L "$1/data"
cd "$1"
test -s data/member/snap/db
test "$(stat -c %d data)" = "$(stat -c %d /var/lib)"
test -z "$(find data -type l -print -quit)"
ls -lh data/member/wal/*.wal
du -sh data
if test -n "$2"; then printf '%s  mt03.db\n' "$2" | sha256sum -c -; fi
'''
def check():
    say('Checking original quorum, snapshot, overlays and staged data')
    for name in ['cmsh','ssh','tar',CTL]:
        require(shutil.which(name), 'Missing '+name)
    for overlay in ['kube-default-etcd','kube-default-master']:
        check_overlay(overlay)
    for i in NODES:
        state=bcm(i,'status')
        require(re.search(r'(?im)^\s*etcd\s+\[\s*[^\]]+\]',state),
                'BCM did not return an etcd service state for '+HOST[i])
    require(shutil.disk_usage(ROOT).free>2*1024**3,'Insufficient space on head')
    original()
    digest,src=inspect_files()
    ca=fingerprint(Path(PKI)/'etcd/ca.crt')
    stages={1:'/var/lib/etcd-stage-20261222-165233',3:NEW3}
    stages[2]=remote(2,"printf '%s\\n' /var/lib/etcd-stage-????????",quiet=True)
    require(re.fullmatch('/var/lib/etcd-stage-[A-Za-z0-9]{8}',stages[2]),'Missing/ambiguous MT02 stage')
    for i in NODES:
        say('---',HOST[i],stages[i])
        remote(i,PREFLIGHT,IP[i],OLD,HOLD,ca,NEW3)
        if i!=3: remote(i,STAGE,stages[i],digest)
    say('CHECK PASS. MT03 source on head:',src)
    return src,stages


def copy_stage(src):
    say('Copying staged MT03 data into a new directory on MT03')
    archive=RUN/'mt03-stage.tar'
    run(['tar','-C',str(src),'-cf',str(archive),'data'],timeout=150)
    archive_sum=fingerprint(archive)
    # Stream to a new directory. Verify every regular file after extraction.
    remote(3,'mkdir -m 700 "$1"',NEW3)
    with archive.open('rb') as f:
        sp.run(ssh(3,'cd '+NEW3+' && umask 077 && tar --no-same-owner -xf -'),stdin=f,check=True,timeout=200)
    checks=''.join(fingerprint(p)+'  '+str(p.relative_to(src))+'\n' for p in sorted((src/'data').rglob('*')) if p.is_file())
    require(checks,'Empty archive')
    run(ssh(3,'cd '+NEW3+' && sha256sum -c -'),data=checks.encode(),timeout=90)
    say('Head stage archive SHA256',archive_sum)
    remote(3,STAGE,NEW3,'')
    remote(3,'test "$(df -Pk /var/lib | awk \'END{print $4}\')" -gt 655360')

API_DOWN=r'''
if pgrep -x kube-apiserver; then echo 'API process still running'; exit 1; fi
test ! -e /etc/kubernetes/manifests/kube-apiserver.yaml
'''
PAUSE=r'''
m=/etc/kubernetes/manifests/kube-apiserver.yaml
mkdir -m 700 "$1"
if test -f "$m"; then mv -T "$m" "$1/kube-apiserver.yaml"; fi
for j in {1..45}; do
  if ! pgrep -x kube-apiserver >/dev/null; then break; fi
  sleep 2
done
'''+API_DOWN
RETURN=r'''
m=/etc/kubernetes/manifests/kube-apiserver.yaml
if test -s "$1/kube-apiserver.yaml"; then
  if test -e "$m"; then
    cmp "$1/kube-apiserver.yaml" "$m" || { echo "BCM changed API manifest; review $1"; exit 1; }
  else
    mv -T "$1/kube-apiserver.yaml" "$m"
  fi
fi
ls -l /etc/kubernetes/manifests
'''
OFF=r'''
state=$(systemctl is-active etcd || true)
echo "service state: $state"
[[ "$state" = inactive || "$state" = failed ]]
if pgrep -x etcd; then exit 1; fi
'''
def stopped(i):
    text=bcm(i,'status')
    require(re.search(r'\[\s*STOPPED\s*\]',text,re.I), 'BCM did not confirm STOPPED for '+HOST[i])
    remote(i,OFF+API_DOWN)
def save_original():
    say('Saving cold copy of original MT03 database + WAL to head')
    out=RUN/'mt03-original.tar'
    with out.open('xb') as f:
        sp.run(ssh(3,'tar --numeric-owner -C /var/lib -cf - etcd'),stdout=f,timeout=300,check=True)
        f.flush()
        os.fsync(f.fileno())
    with tarfile.open(out,'r:') as t:
        require(t.getmember('etcd/member/snap/db').size>0 and
                any(m.name.startswith('etcd/member/wal/') and m.name.endswith('.wal') and m.size>0 for m in t),
                'MT03 backup incomplete')
    sha=fingerprint(out)
    (RUN/'mt03-original.tar.sha256').write_text(sha+'  '+out.name+'\n')
    say('Cold copy PASS',out,sha)
def marker(label):
    with (RUN/'progress.log').open('a') as f:
        f.write(time.strftime('%F %T')+' '+label+'\n')
        f.flush()
        os.fsync(f.fileno())
    say(label)
def promote(i,stage):
    remote(i,OFF+API_DOWN+r'''
cd /var/lib
test ! -e "$2"
test ! -L "$2"
test -s "$1/data/member/snap/db"
test -d etcd
test ! -L etcd
test "$(stat -c %d etcd)" = "$(stat -c %d "$1/data")"
chown -R etcd:etcd "$1/data"
chmod 700 "$1/data"
mv -T etcd "$2"
if ! mv -T "$1/data" etcd; then
  if test ! -e etcd; then mv -T "$2" etcd; fi
  exit 1
fi
test -s etcd/member/snap/db
ls -ld "$2" etcd
''',stage,OLD)
    marker('Switched '+HOST[i])
def start(i):
    # The three independent BCM requests must overlap.
    try: bcm(i,'start')
    except Exception as e: say('BCM start warning',HOST[i],str(e))
def consensus():
    good={}
    for i in NODES:
        try:
            s=status(i)
            header=s['header']
            if s.get('leader') and header['revision']>=TARGET and not s.get('isLearner',False):
                key=(header['cluster_id'],s['leader'])
                good.setdefault(key,{})[header['member_id']]=i
        except Exception as e: say(HOST[i],str(e))
    for (cid,leader),voters in good.items():
        if len(voters)<2 or leader not in voters: continue
        j=voters[leader]
        try:
            etc([j],'endpoint','health',quiet=True)
            m=json.loads(etc([j],'member','list','-w','json',quiet=True))
            peers={url for v in m['members'] for url in v['peerURLs']}
            require(len(m['members'])==3 and peers=={'https://'+a+':2380' for a in IP.values()},
                    'Unexpected peers')
            say(f'QUORUM PASS cluster={cid:x} leader={leader:x} responding voters={len(voters)}')
            return True
        except Exception as e: say('Quorum validation:',str(e))
    return False
def enable_api():
    for attempt in range(5):
        if consensus(): break
        if attempt!=4: time.sleep(4)
    else: raise RuntimeError('No verified restored quorum. Keep API manifests on hold.')
    parallel(lambda i: remote(i,RETURN,HOLD))
    marker('API manifests returned')
def summary(wait=False):
    healthy=True
    for args in [('endpoint','status','-w','table'),('endpoint','health'),('member','list','-w','table'),('alarm','list')]:
        try:
            info=etc(NODES,*args)
            if args[0]=='alarm' and info.strip(): healthy=False
        except Exception as e: say(str(e)); healthy=False
    if not RUN.exists() and not healthy:
        say('Pre-recovery status only. No production directory detected. --status never activates etcd.')
    say('ETCD health commands:', 'PASS' if healthy else 'CHECK REQUIRED')
    ready=False
    for j in range(12 if wait else 1):
        try:
            response=run(['kubectl','--request-timeout=6s','get','--raw=/readyz'],timeout=12,quiet=True)
            if response.strip()=='ok':
                ready=True
                break
        except Exception as e: say('API not ready yet',str(e))
        if wait: time.sleep(5)
    try:
        run(['kubectl','--request-timeout=8s','get','--raw=/readyz?verbose'],timeout=15)
        run(['kubectl','--request-timeout=8s','get','nodes','-o','wide'],timeout=15)
    except Exception as e: say(e); ready=False
    say('Check MT02 Ready, control-plane role, pod health and certificate SAN after BCM join.')
    require(healthy and ready,'Check above output. Use --status, never re-apply after activation.')
def apply(src,stages):
    RUN.mkdir(mode=0o700)
    marker('Starting one-time recovery')
    (RUN/'stages.json').write_text(json.dumps(stages))
    copy_stage(src)
    original()
    try:
        marker('Pausing static API servers')
        parallel(lambda i:remote(i,PAUSE,HOLD,timeout=120))
        original()
    except BaseException:
        say('No switch attempted. Returning any paused manifests.')
        parallel(lambda i:remote(i,RETURN,HOLD))
        raise
    try:
        marker('Stopping etcd using BCM')
        for i in (1,2):
            bcm(i,'stop')
            stopped(i)
        original()
        bcm(3,'stop')
        for i in NODES: stopped(i)
        save_original()
    except BaseException:
        say('No data directory switched. Returning paused manifests. Check BCM service states.')
        parallel(lambda i:remote(i,RETURN,HOLD))
        raise
    marker('All members stopped, source preserved')
    for i in NODES:
        stopped(i)
        promote(i,stages[i])
    for i in NODES:
        stopped(i)
        remote(i,'test -d "$1" && test -s /var/lib/etcd/member/snap/db && test "$(stat -c %U /var/lib/etcd)" = etcd',OLD)
    marker('All three switched. Starting etcd through BCM')
    parallel(start)
    enable_api()
    summary(wait=True)

def main():
    global LOG
    mode=sys.argv[1:] or ['--check']
    require(len(mode)==1 and mode[0] in ('--check','--apply','--status','--resume-api'),
            'Use --check | --apply | --status | --resume-api')
    mode=mode[0]
    require(os.geteuid()==0 and os.uname().nodename.split('.')[0]=='dgx2-bcm-hn01a','Wrong head node or account')
    os.umask(0o077)
    os.chdir(ROOT)
    lock=(ROOT/'restore.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    log=ROOT/time.strftime('recovery-%Y%m%d-%H%M%S.log')
    LOG=log.open('a')
    say('DGX2 v2 Mode',mode,'Log',log)
    if mode=='--status': return summary()
    if mode=='--resume-api':
        require('All three switched.' in (RUN/'progress.log').read_text(),'Not all directories switched')
        enable_api()
        return summary(wait=True)
    require(not RUN.exists(),'One-time run directory already exists. Review progress.log and --status.')
    src,stages=check()
    if mode=='--apply': apply(src,stages)
    else: say('Read-only checks complete. No service or master data changed.')
if __name__=='__main__':
    try: main()
    except (Exception,KeyboardInterrupt) as exc:
        say('STOP:',str(exc) or 'interrupted')
        if not RUN.exists() and sys.argv[1:] in ([],['--check'],['--apply']):
            say('Stopped before activation. No service changes in this run. Correct the issue and run --check.')
        if RUN.exists():
            say('Review',RUN/'progress.log','and --status. Do not reboot, mix states or rerun --apply.')
            say('Preserved local directories:',OLD,'API hold:',HOLD)
        sys.exit(1)
