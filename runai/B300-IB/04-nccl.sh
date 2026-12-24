#!/usr/bin/env bash
set -euo pipefail
umask 077
DIR=${1:-out}
value() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$DIR/site.json" "$1"; }
CTX=$(value context)
NS=$(value projectNamespace)
[[ $(kubectl config current-context) == "$CTX" ]] || { echo 'Sai context'; exit 1; }
kube_project() { kubectl --context "$CTX" -n "$NS" "$@"; }
LOG="nccl-$(date +%Y%m%d-%H%M%S)"
mkdir "$LOG"
for i in 0 1; do
  pod=b300-ib-test-$i
  kube_project wait "pod/$pod" --for=condition=Ready --timeout=240s
  kube_project get pod "$pod" -o json | python3 -c '
import json,sys
p=json.load(sys.stdin)
s=json.load(open(sys.argv[1]))
assert p["spec"]["nodeName"]==s["nodes"][int(sys.argv[2])]
net=json.loads(p["metadata"]["annotations"]["k8s.v1.cni.cncf.io/network-status"])
for x in net: print(x.get("name"),x.get("interface"),x.get("ips"))
for r in "abcdefgh":
 if not any(x.get("name","").split("/")[-1]=="b300-ib-"+r and x.get("ips") for x in net):
  sys.exit("Thiếu interface/IP rail "+r)' "$DIR/site.json" "$i"
  kube_project exec "$pod" -- bash -ec 'nvidia-smi -L; ls /dev/infiniband; command -v torchrun; if command -v ibv_devices; then ibv_devices; fi; if command -v ip; then ip -br addr; fi'
done
addr=$(kube_project get pod b300-ib-test-0 -o jsonpath='{.status.podIP}')
[[ "$addr" =~ ^[0-9.]+$ ]] || exit 1
# No SSH required between pods. Rendezvous on the primary pod network.
for i in 0 1; do
  timeout 360 kubectl --context "$CTX" -n "$NS" exec -i "b300-ib-test-$i" -- bash -ec '
    set -eu
    file=$(mktemp /tmp/b300-check-XXXXXX)
    cat > "$file"
    export NCCL_DEBUG=INFO NCCL_DEBUG_SUBSYS=INIT,NET,GRAPH NCCL_NET=IB
    export NCCL_SOCKET_IFNAME="=eth0" OMP_NUM_THREADS=1
    unset NCCL_IB_DISABLE NCCL_IB_HCA
    torchrun --nnodes=2 --nproc-per-node=8 --node-rank="$1" --master-addr="$2" --master-port=29579 "$file"
    rm -f "$file"
  ' _ "$i" "$addr" > "$LOG/node-$i.log" 2>&1 <<'PY' &
import datetime,os,torch,torch.distributed as dist
local=int(os.environ['LOCAL_RANK'])
torch.cuda.set_device(local)
dist.init_process_group("nccl",timeout=datetime.timedelta(seconds=150))
assert dist.get_world_size()==16
x=torch.empty(16*1024*1024,device='cuda',dtype=torch.float32)
for _ in range(5):
    x.fill_(dist.get_rank()+1)
    dist.all_reduce(x)
    if not (x==136).all().item(): raise RuntimeError("sai ket qua")
print("ALLREDUCE_OK",dist.get_rank(),flush=True)
dist.destroy_process_group()
PY
  pids[$i]=$!
done
rc=0
for p in "${pids[@]}"; do wait "$p" || rc=1; done
for f in "$LOG"/node-*.log; do
  echo "$f"; grep -E 'NET/IB|GDRDMA|ALLREDUCE_OK|WARN|ERROR|Traceback' "$f" | tail -25 || true
  [ "$(grep -c 'ALLREDUCE_OK' "$f" || true)" = 8 ] || rc=1
done
if [ "$rc" = 0 ]; then echo "16 rank trả đúng. Kiểm tra thêm GDRDMA và counter 8 rail. Log tại $LOG"; else echo "Lỗi hoặc timeout, xem $LOG. Dọn 2 pod để dừng tiến trình còn lại."; fi
exit "$rc"
