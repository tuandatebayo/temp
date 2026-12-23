#!/usr/bin/env python3
"""Run on the BCM head node with python3 -u. No third-party Python modules.
A private NFSv4.1 test directory, static PV/PVC, Secret and sequential pods.
No production data, pods, PVCs or mount settings are changed. No forced deletions.
Requires kubectl, root SSH from the head node to the masters and NFS mount support.
"""
import argparse, json, os, re, secrets, shlex, subprocess, sys, time

NS='runai-backend'
CTL=['kubectl','--kubeconfig','/root/.kube/config-default','--namespace',NS]
IP='10.64.105.72'
EXP='/dgx/cmshared'
PARENT='apps/kubernetes/default/var/volumes'
MOUNT='/bitnami/postgresql'
IMG='nvcr.io/nvidia/runai/postgresql:2.26.81'
MASTERS=['dgx2-k8s-mt03','dgx2-k8s-mt01','dgx2-k8s-mt02']
ORDER=MASTERS+[MASTERS[0]]
LABEL='pg41-test-id'
BATCH=20000

def check(ok,why):
    if not ok:
        raise RuntimeError(why)

def run(args,body=None,limit=45):
    try:
        p=subprocess.run(args,input=body,text=True,capture_output=True,timeout=limit)
    except subprocess.TimeoutExpired:
        raise RuntimeError('Timeout: '+' '.join(args[:8])) from None
    if p.returncode:
        msg=re.sub(r'[A-Fa-f0-9]{48,}', '[redacted]',p.stderr.strip())
        raise RuntimeError(args[0]+': '+msg[-800:])
    return p.stdout.strip()

def k(*args,**kw):
    return run(CTL+list(args),**kw)

def read(kind,name):
    s=k('get',kind,name,'--ignore-not-found','-o','json')
    return json.loads(s) if s else None

def poll(action,seconds,message):
    deadline=time.monotonic()+seconds
    while True:
        result=action()
        if result:
            return result
        check(time.monotonic()<deadline,message)
        time.sleep(3)

def ssh(node,shell,limit=45):
    check(node in MASTERS,'Unexpected node name')
    return run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',node,'bash','-se'],
               'set -eu\ntest "$(hostname -s)" = '+node+'\n'+shell,limit)

def ready_node(node):
    n=read('node',node)
    check(n and n['metadata']['labels'].get('kubernetes.io/hostname')==node,'Check hostname label '+node)
    check(any(x['type']=='Ready' and x['status']=='True' for x in n['status']['conditions']),node+' not Ready')
    return n

# Only the prepare/cleanup helper mounts the root export, in a private namespace.
# The pods receive only a PVC whose NFS path is the generated scratch directory.
ADMIN=r"""
umask 077
t=$(mktemp -d /mnt/pg41-admin-XXXXXXXX)
trap 'if mountpoint -q "$t"; then umount "$t"; fi; rmdir "$t"' EXIT
timeout 35 mount -t nfs -o nfsvers=4.1,hard,proto=tcp,rw,nosuid,nodev,noexec,retry=0 "$export_src" "$t"
test "$(findmnt -n -r -M "$t" -o FSTYPE)" = nfs4
opts=$(findmnt -n -r -M "$t" -o OPTIONS)
for opt in rw hard vers=4.1; do
  case ",$opts," in *,"$opt",*) ;; *) echo "Missing $opt on admin mount" >&2; exit 1;; esac
done
base="$t/$parent"
test "$(realpath -e "$base")" = "$base"
d="$base/$name"
if [ "$action" = create ]; then
    mkdir -m 0755 -- "$d"
    printf '%s\n' "$name" > "$d/.pg41-owner"
    mkdir -m 0755 "$d/data"
    mkdir -m 0700 "$d/data/16"
    chown 1001:1001 "$d/data/16"
    test "$(stat -c %u "$d/data/16")" = 1001
    echo "Test folder created, subPath data/16 UID=1001"
else
    if [ ! -e "$d" ] && [ ! -L "$d" ]; then echo 'No scratch folder'; exit 0; fi
    test "$(realpath -e "$d")" = "$d"
    test "$(findmnt -rn -T "$d" -o TARGET)" = "$t"
    test ! -L "$d/.pg41-owner"
    test "$(cat "$d/.pg41-owner")" = "$name"
    if [ -e "$d/data/16" ]; then
        test "$(realpath -e "$d/data/16")" = "$d/data/16"
        test ! -e "$d/data/16/data/postmaster.pid" || { echo 'postmaster.pid remains: refusing data cleanup' >&2; exit 1; }
        setpriv --reuid=1001 --regid=0 --groups=1001 --no-new-privs python3 - "$d/data/16" <<'CLEAN'
import os,sys,shutil
path=sys.argv[1]
if not shutil.rmtree.avoids_symlink_attacks or os.path.realpath(path)!=path:
    sys.exit('Unsafe cleanup path')
for entry in os.scandir(path):
    if entry.is_dir(follow_symlinks=False):
        shutil.rmtree(entry.path)
    else:
        os.unlink(entry.path)
CLEAN
        rmdir "$d/data/16"
    fi
    if [ -d "$d/data" ]; then rmdir "$d/data"; fi
    test "$(find "$d" -mindepth 1 -maxdepth 1 ! -name .pg41-owner -print -quit)" = ""
    rm -- "$d/.pg41-owner"
    rmdir -- "$d"
    echo "Scratch directory removed"
fi
"""

VERIFY=r"""
set -eu
awk -v id="$PROBE_ID" '$2=="/bitnami/postgresql" {
 print
 if ($3=="nfs4" && index($1,id)>0 && $4 ~ /(^|,)vers=4[.]1(,|$)/ && $4 ~ /(^|,)rw(,|$)/ && $4 ~ /(^|,)hard(,|$)/) ok=1
} END {exit !ok}' /proc/mounts
test "$(id -u)" = 1001
test -w /bitnami/postgresql
cd /bitnami/postgresql
test ! -e data/postmaster.pid || { echo "Existing postmaster.pid; stop" >&2; exit 1; }
if [ "$FIRST" = yes ]; then
    test ! -e data
else
    test -s data/PG_VERSION && test "$(cat data/PG_VERSION)" = 16 || { echo "Missing PG_VERSION" >&2; exit 1; }
    test -s data/global/pg_control
fi
echo NFS41_RW_HARD_OK
"""

class Probe:
    def __init__(self,name):
        check(re.fullmatch(r'pg41-pvc-[a-f0-9]{14}',name),'Invalid test ID')
        self.name=name
        self.path=EXP+'/'+PARENT+'/'+name
        self.created={}
        self.started=False
        self.source={}
        self.dbid=None
        self.digest=None

    def admin(self,action):
        check(action in ['create','clean'],'Invalid operation')
        vals={'name':self.name,'parent':PARENT,'export_src':IP+':'+EXP,'action':action}
        script='set -eu\n'+''.join(key+'='+shlex.quote(v)+'\n' for key,v in vals.items())+ADMIN
        print(ssh(MASTERS[0],"unshare --mount --propagation private bash -se <<'PRIVATE'\n"+script+"\nPRIVATE\n",160))

    def meta(self,name,cluster=False):
        m={'name':name,'labels':{LABEL:self.name}}
        if not cluster:
            m['namespace']=NS
        return m

    def storage(self):
        common={'accessModes':['ReadWriteOnce'],'storageClassName':'','volumeMode':'Filesystem'}
        pv={'apiVersion':'v1','kind':'PersistentVolume','metadata':self.meta(self.name,True),
            'spec':dict(common,capacity={'storage':'8Gi'},persistentVolumeReclaimPolicy='Retain',
              claimRef={'name':self.name,'namespace':NS},
              mountOptions=['nfsvers=4.1','proto=tcp','hard','rw','nosuid','nodev','noexec'],
              nfs={'server':IP,'path':self.path,'readOnly':False})}
        pvc={'apiVersion':'v1','kind':'PersistentVolumeClaim','metadata':self.meta(self.name),
             'spec':dict(common,resources={'requests':{'storage':'8Gi'}},volumeName=self.name)}
        secret={'apiVersion':'v1','kind':'Secret','metadata':self.meta(self.name),'type':'Opaque',
                'stringData':{'app':secrets.token_hex(24),'admin':secrets.token_hex(24)}}
        return [pv,pvc,secret]

    def pod(self,i):
        node=ORDER[i]
        common={'image':IMG,'imagePullPolicy':'IfNotPresent',
                'securityContext':{'runAsUser':1001,'runAsGroup':0,'runAsNonRoot':True,'allowPrivilegeEscalation':False,
                'capabilities':{'drop':['ALL']},'seccompProfile':{'type':'RuntimeDefault'}},
                'volumeMounts':[{'name':'data','mountPath':MOUNT,'subPath':'data/16'}]}
        env=[{'name':key,'value':v} for key,v in {
              'POSTGRESQL_DATABASE':'backend','POSTGRESQL_USERNAME':'user','PGDATA':MOUNT+'/data',
              'POSTGRESQL_VOLUME_DIR':MOUNT,'BITNAMI_DEBUG':'true'}.items()]
        for key,field in [('POSTGRESQL_PASSWORD','app'),('POSTGRESQL_POSTGRES_PASSWORD','admin')]:
            env.append({'name':key,'valueFrom':{'secretKeyRef':{'name':self.name,'key':field}}})
        verify=dict(common,name='check-nfs',command=['/bin/sh','-ec',VERIFY],
                 env=[{'name':'PROBE_ID','value':self.name},{'name':'FIRST','value':'yes' if i==0 else 'no'}])
        pg=dict(common,name='postgresql',env=env,readinessProbe={
            'exec':{'command':['pg_isready','-h','127.0.0.1','-U','user','-d','backend']},
            'initialDelaySeconds':10,'periodSeconds':4,'timeoutSeconds':3,'successThreshold':2})
        return {'apiVersion':'v1','kind':'Pod','metadata':self.meta(self.name+'-'+str(i)),
           'spec':{'nodeSelector':{'kubernetes.io/hostname':node},'serviceAccountName':self.source['serviceAccountName'],
            'automountServiceAccountToken':False,'imagePullSecrets':self.source.get('imagePullSecrets',[]),
            'tolerations':self.source.get('tolerations',[]),'restartPolicy':'Never','activeDeadlineSeconds':600,
            'terminationGracePeriodSeconds':90,'securityContext':{'fsGroup':1001},
            'initContainers':[verify],'containers':[pg],
            'volumes':[{'name':'data','persistentVolumeClaim':{'claimName':self.name}}]}}

    def create(self,doc,dry=False):
        opts=['--dry-run=server'] if dry else []
        uid=k('create',*opts,'-f','-','-o','jsonpath={.metadata.uid}',body=json.dumps(doc))
        if not dry:
            require_uid=bool(uid)
            check(require_uid,'Missing UID for '+doc['kind'])
            self.created[doc['kind'],doc['metadata']['name']]=uid

    def owned(self,kind,name):
        v=read(kind,name)
        if v is None:
            return None
        meta=v['metadata']
        check(meta.get('labels',{}).get(LABEL)==self.name and
              self.created.get((v['kind'],name),meta['uid'])==meta['uid'],'Identity mismatch '+name)
        if kind=='pv':
            check(v['spec'].get('nfs',{}).get('path')==self.path and v['spec']['nfs']['server']==IP
              and v['spec']['persistentVolumeReclaimPolicy']=='Retain','Unexpected PV')
        if kind=='pvc':
            check(v['spec'].get('volumeName')==self.name,'Unexpected PVC')
        return v

    def remove(self,kind,name):
        if self.owned(kind,name):
            print(k('delete',kind,name,'--wait=true','--timeout=130s',limit=145))
            check(not read(kind,name),'Unexpected remaining object '+name)

    def verify_binding(self):
        pvc=self.owned('pvc',self.name)
        pv=self.owned('pv',self.name)
        return pv and pvc and pvc.get('status',{}).get('phase')=='Bound' and pv.get('status',{}).get('phase')=='Bound' and pv['spec']['claimRef'].get('uid')==pvc['metadata']['uid']

    def clear_mount(self,node):
        ready_node(node)
        poll(lambda:ssh(node,'if grep -Fq -- "'+self.name+'" /proc/self/mountinfo; then echo busy; else echo clear; fi')=='clear',
             75,'Kubelet mount still in use on '+node)

    def no_other_pods(self):
        pods=json.loads(k('get','pods','-o','json'))['items']
        check(not any(v.get('persistentVolumeClaim',{}).get('claimName')==self.name
              for p in pods for v in p['spec'].get('volumes',[])),'Another pod still references the scratch PVC')

    def cleanup(self):
        print('Cleanup of test ID',self.name)
        for i in range(len(ORDER)):
            self.remove('pod',self.name+'-'+str(i))
        self.no_other_pods()
        for node in MASTERS:
            self.clear_mount(node)
        self.remove('secret',self.name)
        self.remove('pvc',self.name)
        self.remove('pv',self.name)
        self.admin('clean')
        print('CLEANUP PASS')

    def sql(self,text,admin=False):
        args='export PGPASSWORD="$POSTGRESQL_POSTGRES_PASSWORD"; exec psql -U postgres' if admin else 'export PGPASSWORD="$POSTGRESQL_PASSWORD"; exec psql -U user'
        args+=' -X -qAt -w -v ON_ERROR_STOP=1 -h 127.0.0.1 -d backend'
        return k('exec','-i',self.current,'-c','postgresql','--','sh','-ec',args,body=text+'\n',limit=95)

    def verify_rows(self,n):
        out=self.sql("""SELECT count(*),min(id),max(id),sum(id),
            count(*) FILTER (WHERE payload IS DISTINCT FROM repeat(id::text || '-pg41-',12))
            FROM fs_probe;""")
        expected=f'{n}|1|{n}|{n*(n+1)//2}|0'
        check(out==expected,'Mismatch: expected '+expected+' received '+out)
        print('READBACK PASS rows='+str(n)+' sum='+str(n*(n+1)//2)+' payload_errors=0')

    def workload(self,i):
        dbid=self.sql('SELECT system_identifier FROM pg_control_system();',True)
        check(dbid.isdigit() and self.dbid in (None,dbid),'PostgreSQL system identifier changed')
        self.dbid=dbid
        settings=self.sql('SHOW fsync; SHOW synchronous_commit; SHOW server_version;').splitlines()
        check(settings[:2]==['on','on'] and settings[2].startswith('16.'),'Unexpected DB settings '+str(settings))
        print('PostgreSQL',settings[2],'system_identifier='+dbid,'fsync=on synchronous_commit=on')
        if i==0:
            self.sql('CREATE TABLE fs_probe(id integer PRIMARY KEY, payload text NOT NULL);')
        else:
            self.verify_rows(i*BATCH)
        if i<len(ORDER)-1:
            self.sql(f"""BEGIN;
              INSERT INTO fs_probe SELECT j, repeat(j::text || '-pg41-',12)
              FROM generate_series({i*BATCH+1},{(i+1)*BATCH}) AS j;
              COMMIT;""")
            self.sql('CHECKPOINT;',True)
            self.verify_rows((i+1)*BATCH)
            print('COMMIT + CHECKPOINT PASS')

    def diagnose(self):
        for c in ['check-nfs','postgresql']:
            try:
                out=k('logs',self.current,'-c',c,'--tail=130',limit=15)
                for line in out.splitlines():
                    if re.search('FATAL|ERROR|PANIC|bootstrap|initdb:|ready to accept|denied|not permitted|NFS41|nfs4|HINT:|PG_VERSION|postmaster.pid',line,re.I) and not re.search('password|token|secret',line,re.I):
                        print(line[:450])
            except Exception as ex:
                print(str(ex)[:240])
        try:
            print(k('get','events','--field-selector','involvedObject.name='+self.current,'-o',
               'custom-columns=TYPE:.type,REASON:.reason,MESSAGE:.message')[-1500:])
        except Exception as ex:
            print(ex)

    def stage(self,i):
        node=ORDER[i]
        self.current=self.name+'-'+str(i)
        print(f'===== {i+1}/4 {node} pod={self.current} =====',flush=True)
        ready_node(node)
        check(self.verify_binding(),'Binding changed')
        self.no_other_pods()
        self.create(self.pod(i))
        def up():
            p=self.owned('pod',self.current)
            check(p and p.get('status',{}).get('phase') not in ['Failed','Succeeded'],'Test pod exited')
            if any(x['type']=='Ready' and x['status']=='True' for x in p.get('status',{}).get('conditions',[])):
                return p
        try:
            p=poll(up,210,'Readiness timeout')
            check(p['spec']['nodeName']==node,'Wrong node')
            log=k('logs',self.current,'-c','check-nfs')
            check('NFS41_RW_HARD_OK' in log,'Mount check missing')
            print(log)
            ident=next(x['imageID'] for x in p['status']['containerStatuses'] if x['name']=='postgresql')
            digest=ident.split('@')[-1]
            check(digest and self.digest in (None,digest),'Image changed across nodes')
            self.digest=digest
            print('Image:',ident)
            line=k('exec',self.current,'-c','postgresql','--','cat','/proc/mounts')
            m=next(x.split() for x in line.splitlines() if x.split()[1]==MOUNT)
            check(self.name in m[0] and m[2]=='nfs4' and {'rw','hard','vers=4.1'}<=set(m[3].split(',')),
                  'Main container mount mismatch')
            print('PostgreSQL mount:',m[0],m[2],m[3])
            self.workload(i)
        except Exception:
            self.diagnose()
            raise
        self.remove('pod',self.current)
        self.no_other_pods()
        self.clear_mount(node)
        print('Pod stopped, mount released on',node)

    def execute(self):
        src=read('sts','runai-backend-postgresql')
        check(src,'Source StatefulSet missing')
        self.source=src['spec']['template']['spec']
        c=next(x for x in self.source['containers'] if x['name']=='postgresql')
        check(c['image']==IMG and c['securityContext'].get('runAsUser')==1001,'Source version or UID mismatch')
        orig=read('pod','runai-backend-postgresql-0')
        if orig and orig['spec'].get('imagePullSecrets'):
            self.source['imagePullSecrets']=orig['spec']['imagePullSecrets']
        for node in MASTERS:
            check(not ready_node(node)['spec'].get('unschedulable'),node+' is cordoned')
            print(node,ssh(node,'findmnt -n -T /cm/shared -o SOURCE,FSTYPE'))
        for resource in ('persistentvolumes','persistentvolumeclaims','pods','secrets'):
            for verb in ('create','get','delete'):
                check(k('auth','can-i',verb,resource)=='yes','Insufficient RBAC '+verb+' '+resource)
        storage=self.storage()
        for doc in storage+[self.pod(0)]:
            self.create(doc,dry=True)
        print('Admission preflight PASS. Scratch NFS:',IP+':'+self.path)
        self.started=True
        self.admin('create')
        for d in storage:
            self.create(d)
        poll(self.verify_binding,75,'PV/PVC binding timeout')
        print('Temporary static PV and PVC Bound')
        for i in range(len(ORDER)):
            self.stage(i)
        print('PASS NFS41 PVC: mt03 -> mt01 -> mt02 -> mt03, same database, 60000 rows verified')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cleanup',metavar='TEST_ID',help='Resume cleanup of a previous test ID after interruption')
    args=p.parse_args()
    q=Probe(args.cleanup or 'pg41-pvc-'+secrets.token_hex(7))
    print('Context:',k('config','current-context'),'namespace:',NS,'test ID:',q.name,flush=True)
    try:
        if args.cleanup:
            q.started=True
        else:
            q.execute()
    finally:
        if q.started:
            try:
                q.cleanup()
            except BaseException:
                print('Cleanup incomplete. Inspect before retrying: python3 -u runai_pg41_pvc_test.py --cleanup '+q.name, file=sys.stderr)
                raise

if __name__=='__main__':
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        print('STOP:',type(e).__name__,str(e),file=sys.stderr)
        sys.exit(1)
