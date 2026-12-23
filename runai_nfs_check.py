#!/usr/bin/env python3
"""Compare Run:ai PostgreSQL on temporary storage. No production PVC is mounted.
Default: fresh generic ephemeral local-path PVC, verified against the NFS export
of the original pod. --local uses emptyDir. --subpath adds the chart's data/16.
Run on the BCM head node using the same kubeconfig as the installer.
"""
import argparse, json, re, secrets, subprocess, sys, time

NS = 'runai-backend'
ORIG = 'runai-backend-postgresql-0'
IMG = 'nvcr.io/nvidia/runai/postgresql:2.26.81'
MOUNT = '/bitnami/postgresql'
K = ['kubectl', '--kubeconfig', '/root/.kube/config-default', '-n', NS]
TEST = 'pg-fscheck-' + secrets.token_hex(5)

def check(ok, why):
    if not ok:
        raise RuntimeError(why)

def k(*args, body=None, timeout=25):
    result = subprocess.run(K+list(args), input=body, capture_output=True,
                            text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError('kubectl '+args[0]+': '+result.stderr.strip()[-600:])
    return result.stdout.strip()

def obj(kind, name):
    return json.loads(k('get',kind,name,'-o','json'))

def make_pod(src, node, local, subpath):
    c = next(x for x in src['containers'] if x['name']=='postgresql')
    check(c['image']==IMG,'Unexpected source image. Review version before testing.')
    check(c['securityContext'].get('runAsUser')==1001,'Unexpected PostgreSQL UID')
    vol={'name':'scratch'}
    if local:
        vol['emptyDir']={}
    else:
        vol['ephemeral']={'volumeClaimTemplate':{'spec':{
            'storageClassName':'local-path','accessModes':['ReadWriteOnce'],
            'resources':{'requests':{'storage':'1Gi'}}}}}
    mount={'name':'scratch','mountPath':MOUNT}
    if subpath:
        mount['subPath']='data/16'
    env={'POSTGRESQL_USERNAME':'user','POSTGRESQL_DATABASE':'backend',
         'POSTGRESQL_PASSWORD':secrets.token_hex(24),
         'POSTGRESQL_POSTGRES_PASSWORD':secrets.token_hex(24),
         'POSTGRESQL_VOLUME_DIR':MOUNT,'PGDATA':MOUNT+'/data','BITNAMI_DEBUG':'true'}
    return {'apiVersion':'v1','kind':'Pod','metadata':{'name':TEST,'namespace':NS},
        'spec':{'nodeSelector':{'kubernetes.io/hostname':node},
        'serviceAccountName':src['serviceAccountName'],'automountServiceAccountToken':False,
        'imagePullSecrets':src.get('imagePullSecrets',[]),'tolerations':src.get('tolerations',[]),
        'activeDeadlineSeconds':240,'restartPolicy':'Never','securityContext':{'fsGroup':1001},
        'volumes':[vol],'containers':[{
        'name':'postgresql','image':IMG,'imagePullPolicy':'IfNotPresent',
        'securityContext':{'runAsUser':1001,'runAsGroup':0,'runAsNonRoot':True,
                           'allowPrivilegeEscalation':False,'capabilities':{'drop':['ALL']},
                           'seccompProfile':{'type':'RuntimeDefault'}},
        'env':[{'name':key,'value':value} for key,value in env.items()],
        'volumeMounts':[mount],
        'readinessProbe':{'exec':{'command':['pg_isready','-h','127.0.0.1','-U','user','-d','backend']},
          'initialDelaySeconds':10,'periodSeconds':4,'timeoutSeconds':3,'successThreshold':2}}]}}

def host(node, path):
    check(re.fullmatch(r'dgx2-k8s-mt0[123]',node),'Unexpected node')
    check(re.fullmatch(r'/cm/shared/apps/kubernetes/default/var/volumes/[a-zA-Z0-9_-]+',path),
          'PV path differs from expected /cm/shared layout: '+path)
    cmd = 'uname -r; findmnt -T '+path+' -no FSTYPE,SOURCE,OPTIONS'
    r = subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=6',node,cmd],
                       text=True,capture_output=True,timeout=20)
    print('HOST',node,path,r.stdout.strip(),flush=True)
    check(r.returncode==0,'Cannot verify mount via SSH: '+r.stderr.strip()[-250:])
    items=r.stdout.strip().splitlines()[-1].split() if r.stdout.strip() else []
    check(len(items)>=3 and items[0] in ('nfs','nfs4') and 'hard' in items[2].split(','),
              'Expected an NFS hard mount')
    return items[0:2]

def diagnostic():
    try:
        lines=k('logs',TEST,'-c','postgresql','--tail=150','--timestamps').splitlines()
        for line in lines:
            if re.search('FATAL|ERROR|PANIC|initdb:|bootstrap|setup finished|ready to accept|denied|operation not permitted|failed|No space|syncing data|HINT:',line,re.I) and not re.search('password|token|secret',line,re.I):
                print(line[:500])
        if any('unexpected data beyond EOF' in l for l in lines):
            print('RESULT: EOF reproduced on the test volume. Check the PV mapping above.')
    except Exception as e:
        print(e)
    try:
        print(k('get','events','--field-selector','involvedObject.name='+TEST,
                '-o','custom-columns=TYPE:.type,REASON:.reason,MESSAGE:.message')[-1600:])
    except Exception as e:
        print(e)

def main(args):
    source=obj('pod',ORIG)['spec']
    node=args.node
    print('Context:',k('config','current-context'),'Node:',node,'Test:',TEST,flush=True)
    ref=None
    if not args.local:
        check(any(v.get('persistentVolumeClaim',{}).get('claimName')=='data-'+ORIG for v in source['volumes']),
              'Original pod is using a different claim')
        claim=obj('pvc','data-'+ORIG)
        check(claim['spec']['storageClassName']=='local-path','Unexpected original StorageClass')
        pv=obj('pv',claim['spec']['volumeName'])
        path=pv['spec']['hostPath']['path']
        ref=host(source['nodeName'],path)
        check(node==source['nodeName'] or host(node,path)==ref,'Different NFS source on requested node')
        sc=obj('storageclass','local-path')
        check(sc.get('reclaimPolicy','Delete')=='Delete','Test StorageClass would retain scratch volumes')
        print('Original volume:',pv['metadata']['name'],'NFS:',ref)
    doc=make_pod(source,node,args.local,args.subpath)
    created=k('create','-f','-','-o','jsonpath={.metadata.uid}',body=json.dumps(doc))
    check(created,'Test pod UID unavailable')
    try:
        limit=time.monotonic()+150
        verified=args.local
        while True:
            p=obj('pod',TEST)
            check(p['metadata']['uid']==created,'Unexpected test pod UID')
            status=p.get('status',{})
            if not verified:
                claim_name=TEST+'-scratch'
                bound=k('get','pvc',claim_name,'--ignore-not-found','-o','jsonpath={.spec.volumeName}')
                if bound:
                    check(bound!=pv['metadata']['name'],'Unexpected PV collision')
                    scratch=obj('pv',bound)
                    testpath=scratch['spec']['hostPath']['path']
                    check(testpath!=path and scratch['spec']['claimRef']['name']==claim_name,
                          'Test volume is not independent')
                    check(host(node,testpath)==ref,'Test volume is not on the original NFS export')
                    print('Verified temporary PV:',bound,flush=True)
                    verified=True
            check(status.get('phase') not in ('Failed','Succeeded'),'PostgreSQL exited before readiness')
            if verified and any(c['type']=='Ready' and c['status']=='True' for c in status.get('conditions',[])):
                break
            check(time.monotonic()<limit,'Timeout waiting for the test pod')
            time.sleep(3)
        check(p['spec']['nodeName']==node,'Pod scheduled on unexpected node')
        print('Image ID:',next(c['imageID'] for c in status['containerStatuses'] if c['name']=='postgresql'))
        df=k('exec',TEST,'-c','postgresql','--','df','-PT',MOUNT)
        print(df,flush=True)
        expect={'xfs','ext4'} if args.local else {'nfs','nfs4'}
        check(bool(set(df.split()) & expect),'Unexpected filesystem inside test pod')
        sql="""SELECT version();
SHOW fsync;
SHOW synchronous_commit;
CREATE TABLE fs_probe AS SELECT i, repeat('x',100) AS payload FROM generate_series(1,20000) AS i;
SELECT count(*),sum(i) FROM fs_probe;
"""
        result=k('exec','-i',TEST,'-c','postgresql','--','sh','-ec',
                 'export PGPASSWORD="$POSTGRESQL_PASSWORD"; exec psql -X -w -At -v ON_ERROR_STOP=1 -h 127.0.0.1 -U user -d backend',
                 body=sql,timeout=40)
        print(result)
        check(result.splitlines()[-1]=='20000|200010000','SQL read-back mismatch')
        print('RESULT: PASS', 'LOCAL' if args.local else 'NFS',node,
              'data/16' if args.subpath else 'volume root','initdb + SQL write/read')
    except Exception:
        diagnostic()
        raise
    finally:
        try:
            if obj('pod',TEST)['metadata']['uid']==created:
                print(k('delete','pod',TEST,'--wait=false'))
                if not args.local:
                    scratch_name=TEST+'-scratch'
                    for _ in range(12):
                        if not k('get','pvc',scratch_name,'--ignore-not-found','-o','name'):
                            print('Ephemeral PVC absent:',scratch_name)
                            break
                        time.sleep(2)
                    else:
                        print('PVC cleanup pending:',scratch_name)
        except Exception as e:
            print('Check cleanup of test pod',TEST,':',e)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--local',action='store_true',help='Repeat using local emptyDir')
    parser.add_argument('--subpath',action='store_true',help='Mount data/16 like the original chart')
    parser.add_argument('--node',choices=['dgx2-k8s-mt01','dgx2-k8s-mt02','dgx2-k8s-mt03'],default='dgx2-k8s-mt03')
    try:
        main(parser.parse_args())
    except Exception as e:
        print('STOP:',e,flush=True)
        sys.exit(1)
