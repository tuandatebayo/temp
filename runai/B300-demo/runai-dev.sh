#!/usr/bin/env bash
# Native Run:ai job, run after the admin has prepared demo. No kubectl privileges.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
image=${B300_IMAGE:-nvcr.io/nvidia/pytorch:26.04-py3}
help=$(runai training pytorch submit --help)
for flag in workers no-master extended-resource annotation gpu-devices-request image-pull-policy large-shm capability restart-policy; do
  grep -qw -- "--$flag" <<<"$help" || { echo "CLI thiếu --$flag. Dùng UI theo README.md."; exit 1; }
done
opts=()
nets=''
for r in a b c d e f g h; do
  opts+=(--extended-resource "nvidia.com/sriovib_resource_$r=1")
  nets+="${nets:+,}demo-ib-$r@rail$r"
done
if [[ -n ${RUNAI_NODE_POOL:-} ]]; then opts+=(--node-pools "$RUNAI_NODE_POOL"); fi
if [[ $# -eq 0 ]]; then
  bootstrap='import os,sys,tempfile,subprocess,pathlib
e=os.environ.copy()
assert e["WORLD_SIZE"]=="2" and e["RANK"] in ("0","1")
e["B300_TEST_PORT"]=e["MASTER_PORT"]
with tempfile.TemporaryDirectory() as d:
    f=pathlib.Path(d)/"worker.py"
    f.write_text(sys.argv[1])
    subprocess.run([sys.executable,"-u",str(f),e["RANK"],e["MASTER_ADDR"]],env=e,check=True)'
  set -- python3 -c "$bootstrap" "$(cat "$here/worker.py")"
fi
exec runai training pytorch submit "${RUNAI_JOB:-b300-ib-$(date +%m%d%H%M%S)}" \
  --project demo --workers 2 --no-master --gpu-devices-request 8 \
  --image "$image" --image-pull-policy IfNotPresent --large-shm --capability IPC_LOCK \
  --restart-policy Never "${opts[@]}" --annotation "k8s.v1.cni.cncf.io/networks=$nets" --command -- "$@"
