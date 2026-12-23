#!/usr/bin/env python3
"""Test Run:ai PostgreSQL on a disposable NFSv4.1 directory. Run on BCM.
Does not edit existing mounts, Kubernetes storage objects or production pods.
Only a temporary NFS mount on the selected master and one test pod are used.
"""
import argparse, json, os, re, secrets, shlex, subprocess, sys, time
from pathlib import Path

NS = "runai-backend"
ORIG = "runai-backend-postgresql-0"
IMAGE = "nvcr.io/nvidia/runai/postgresql:2.26.81"
SERVER = "10.64.105.72:/dgx/cmshared"
DEST = "/bitnami/postgresql"
K = ["kubectl","--kubeconfig","/root/.kube/config-default","-n",NS]
NAME = "pg41-check-"+secrets.token_hex(7)
MNT = "/mnt/"+NAME
WORK = MNT+"/apps/kubernetes/default/var/volumes/"+NAME
UID = None

def require(cond, text):
    if not cond:
        raise RuntimeError(text)

def run(cmd, data=None, seconds=35):
    p=subprocess.run(cmd,input=data,text=True,capture_output=True,timeout=seconds)
    if p.stdout and cmd[0]=="ssh":
        print(p.stdout.rstrip(),flush=True)
    if p.returncode:
        raise RuntimeError(cmd[0]+" failed: "+p.stderr.strip()[-700:])
    return p.stdout.strip()

def kub(*cmd, data=None, seconds=35):
    return run(K+list(cmd),data,seconds)

def remote(node,script,seconds=55):
    variables="set -eu\n"+''.join(key+'='+shlex.quote(value)+'\n' for key,value in
        [('mnt',MNT),('work',WORK),('src',SERVER),('node',node)])
    return run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',node,'bash','-se'],
               variables+script,seconds)

verify = """
test "$(hostname -s)" = "$node"
test "$(findmnt -rn -M "$mnt" -o SOURCE)" = "$src"
test "$(findmnt -rn -M "$mnt" -o FSTYPE)" = nfs4
opts=$(findmnt -rn -M "$mnt" -o OPTIONS)
for option in rw vers=4.1 hard; do
  case ",$opts," in *,"$option",*) ;; *) echo "Missing $option" >&2; exit 1 ;; esac
done
test "$(realpath -e "$(dirname "$work")")" = "$(dirname "$work")"
"""
prepare = """
test "$(hostname -s)" = "$node"
umask 077
mkdir -m 0700 "$mnt"
cleanup_error() {
    if mountpoint -q "$mnt"; then
        if [ "${made:-0}" = 1 ]; then rmdir -- "$work" 2>/dev/null || true; fi
        umount "$mnt" || return
    fi
    rmdir "$mnt" || true
}
trap cleanup_error EXIT
echo 'Current /cm/shared (unchanged)'
findmnt -n -T /cm/shared -o TARGET,SOURCE,FSTYPE,OPTIONS
timeout 30 mount -t nfs -o rw,hard,nfsvers=4.1,proto=tcp,retry=0,nosuid,nodev,noexec "$src" "$mnt"
echo 'Separate test mount'
findmnt -n -M "$mnt" -o TARGET,SOURCE,FSTYPE,OPTIONS
"""+verify+"""
aspg() { setpriv --reuid=1001 --regid=0 --groups=1001 --no-new-privs "$@"; }
if aspg mkdir -m 0700 "$work" 2>/dev/null; then
    made=1
else
    mkdir -m 0700 "$work"
    made=1
    chown 1001:1001 "$work"
fi
test "$(stat -c %u "$work")" = 1001
test "$(realpath -e "$work")" = "$work"
aspg sh -ec 'cd "$1"; printf test > .writeprobe; test "$(cat .writeprobe)" = test; rm .writeprobe' sh "$work"
stat -c "Directory owner=%u group=%g mode=%a inode=%i" "$work"
trap - EXIT
"""
cleanup = verify+"""
test -d "$work" && test ! -L "$work"
test "$(realpath -e "$work")" = "$work"
test "$(stat -c %u "$work")" = 1001
test "$(stat -c %i "$work")" = "$expected"
test "$(findmnt -rn -T "$work" -o TARGET)" = "$mnt"
setpriv --reuid=1001 --regid=0 --groups=1001 --no-new-privs python3 - "$work" <<'END'
import os,shutil,sys
root=sys.argv[1]
assert shutil.rmtree.avoids_symlink_attacks
for name in os.listdir(root):
    p=os.path.join(root,name)
    if os.path.isdir(p) and not os.path.islink(p):
        shutil.rmtree(p)
    else:
        os.unlink(p)
END
rmdir -- "$work" || setpriv --reuid=1001 --regid=0 --groups=1001 rmdir -- "$work"
umount "$mnt"
rmdir "$mnt"
echo 'Test directory removed and test mount unmounted'
findmnt -n -T /cm/shared -o TARGET,SOURCE,FSTYPE,OPTIONS
"""
pod_verify = r"""
set -eu
awk '$2=="/bitnami/postgresql" {print; if($3=="nfs4" && $4 ~ /(^|,)vers=4[.]1(,|$)/ && $4 ~ /(^|,)rw(,|$)/ && $4 ~ /(^|,)hard(,|$)/) good=1} END {exit !good}' /proc/mounts
test "$(id -u)" = 1001
test -w /bitnami/postgresql
echo NFS41_RW_VERIFIED
"""
def manifest(src,node):
    c=next(x for x in src["containers"] if x["name"]=="postgresql")
    require(c["image"]==IMAGE and c["securityContext"].get("runAsUser")==1001,
            "Check source image and UID before running this diagnostic")
    common={"image":IMAGE,"imagePullPolicy":"IfNotPresent","securityContext":{
        "runAsUser":1001,"runAsGroup":0,"runAsNonRoot":True,"allowPrivilegeEscalation":False,
        "capabilities":{"drop":["ALL"]},"seccompProfile":{"type":"RuntimeDefault"}},
        "volumeMounts":[{"name":"scratch","mountPath":DEST}]}
    env={"BITNAMI_DEBUG":"true","POSTGRESQL_USERNAME":"user","POSTGRESQL_DATABASE":"backend",
         "POSTGRESQL_PASSWORD":secrets.token_hex(24),"POSTGRESQL_POSTGRES_PASSWORD":secrets.token_hex(24),
         "POSTGRESQL_VOLUME_DIR":DEST,"PGDATA":DEST+"/data"}
    pg=dict(common,name="postgresql",env=[{"name":k,"value":v} for k,v in env.items()],
        readinessProbe={"exec":{"command":["pg_isready","-h","127.0.0.1","-U","user","-d","backend"]},
                        "initialDelaySeconds":10,"periodSeconds":4,"successThreshold":2,"timeoutSeconds":3})
    return {"apiVersion":"v1","kind":"Pod","metadata":{"name":NAME,"namespace":NS},
        "spec":{"nodeSelector":{"kubernetes.io/hostname":node},"restartPolicy":"Never",
            "activeDeadlineSeconds":260,"serviceAccountName":src["serviceAccountName"],
            "automountServiceAccountToken":False,"imagePullSecrets":src.get("imagePullSecrets",[]),
            "securityContext":{"fsGroup":1001},"tolerations":src.get("tolerations",[]),
            "initContainers":[dict(common,name="verify",command=["/bin/sh","-ec",pod_verify])],
            "containers":[pg],"volumes":[{"name":"scratch","hostPath":{"path":WORK,"type":"Directory"}}]}}

def current():
    result=kub('get','pod',NAME,'--ignore-not-found','-o','json')
    return json.loads(result) if result else None

def diagnostics():
    for c in ['verify','postgresql']:
        try:
            logs=kub('logs',NAME,'-c',c,'--tail=140',seconds=14)
            for line in logs.splitlines():
                if re.search('FATAL|ERROR|PANIC|bootstrap|initdb:|syncing data|setup finished|ready to accept|denied|not permitted|NFS41|nfs4|HINT:',line,re.I) and not re.search('password|token|secret',line,re.I):
                    print(line[:550])
        except Exception as e:
            print(str(e)[:250])
    try:
        print(kub('get','events','--field-selector','involvedObject.name='+NAME,
                  '-o','custom-columns=TYPE:.type,REASON:.reason,MESSAGE:.message')[-1100:])
    except Exception as e:
        print(e)

def test(node):
    global UID
    print('Context',kub('config','current-context'),'node',node,'pod',NAME,'mount',MNT,'scratch',WORK,flush=True)
    source=json.loads(kub('get','pod',ORIG,'-o','json'))['spec']
    labels=json.loads(kub('get','node',node,'-o','json'))['metadata']['labels']
    require(labels.get('kubernetes.io/hostname')==node,'Check hostname label')
    doc=json.dumps(manifest(source,node))
    kub('create','--dry-run=server','-f','-','-o','name',data=doc)
    output=remote(node,prepare)
    inode=re.search(r'inode=(\d+)',output)
    require(inode,'Could not identify scratch directory')
    try:
        UID=kub('create','-f','-','-o','jsonpath={.metadata.uid}',data=doc)
        require(UID,'Could not verify test pod UID')
        deadline=time.monotonic()+180
        while True:
            p=current()
            require(p and p["metadata"]["uid"]==UID,"Unexpected test pod UID")
            status=p.get('status',{})
            require(status.get('phase') not in ('Failed','Succeeded'),'Pod exited before readiness')
            if any(i['type']=='Ready' and i['status']=='True' for i in status.get('conditions',[])):
                break
            require(time.monotonic()<deadline,'Pod readiness timeout')
            time.sleep(3)
        require(p['spec']['nodeName']==node,'Unexpected node')
        print(kub('logs',NAME,'-c','verify'))
        print('Image ID:',next(i['imageID'] for i in status['containerStatuses'] if i['name']=='postgresql'))
        print(kub('exec',NAME,'-c','postgresql','--','df','-PT',DEST))
        sql="""SELECT version();
SHOW fsync;
SHOW synchronous_commit;
CREATE TABLE fs_probe AS SELECT i, repeat('x',100) AS payload FROM generate_series(1,20000) AS i;
SELECT count(*),sum(i) FROM fs_probe;
"""
        out=kub('exec','-i',NAME,'-c','postgresql','--','sh','-ec',
                'export PGPASSWORD="$POSTGRESQL_PASSWORD"; exec psql -X -w -At -v ON_ERROR_STOP=1 -h 127.0.0.1 -U user -d backend',
                data=sql,seconds=55)
        print(out)
        require(out.splitlines()[-1]=='20000|200010000','SQL check failed')
        print('PASS NFSv4.1: initdb + 20000 SQL rows verified',flush=True)
    except Exception:
        if UID:
            diagnostics()
        raise
    finally:
        try:
            live=current()
            if live:
                require(UID and live['metadata']['uid']==UID,'Pod identity mismatch')
                print(kub('delete','pod',NAME,'--wait=true','--timeout=80s',seconds=95))
            require(not current(),'Test pod still exists')
            remote(node,'expected='+inode.group(1)+'\n'+cleanup,seconds=90)
        except Exception as e:
            print('CHECK CLEANUP on',node,NAME,MNT,WORK,e,file=sys.stderr)
            raise

if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--node',default='dgx2-k8s-mt03',choices=['dgx2-k8s-mt01','dgx2-k8s-mt02','dgx2-k8s-mt03'])
    try:
        test(ap.parse_args().node)
    except (Exception,KeyboardInterrupt) as e:
        print('STOP:',e,file=sys.stderr)
        sys.exit(1)
