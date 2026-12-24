#!/usr/bin/env bash
# Chỉ đọc cluster và host, ghi log vào thư mục hiện tại.
set -uo pipefail
umask 077
if [ "$#" -ne 2 ]; then echo "bash 01-precheck.sh <node-1> <node-2>"; exit 2; fi
for n in "$@"; do [[ "$n" =~ ^[a-z0-9][a-z0-9.-]*$ ]] || exit 2; done
[ "$1" != "$2" ] || exit 2
for c in ssh kubectl helm python3; do command -v "$c" >/dev/null || { echo "Thiếu $c"; exit 2; }; done
log="precheck-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee "$log") 2>&1
echo "Log $log"
kubectl config current-context || exit 1
kubectl get nodes -o wide || exit 1
kubectl get node "$1" "$2" -L b300-ib-pilot,network.nvidia.com/operator.mofed.wait || exit 1
helm list -A | grep -Ei 'network-operator|sriov|gpu-operator|mpi-operator|multus|nfd'
kubectl get pods -A -o wide | grep -Ei 'multus|sriov|rdma|network-operator|nv-ipam|nvidia-ipam|node-feature|nic-configuration'
kubectl get ns
if command -v cmsh >/dev/null; then cmsh -c 'network; list'; cmsh -c 'network; use ibnet; show'; fi
for res in nicclusterpolicies.mellanox.com sriovoperatorconfigs.sriovnetwork.openshift.io sriovnetworkpoolconfigs.sriovnetwork.openshift.io sriovnetworknodepolicies.sriovnetwork.openshift.io sriovibnetworks.sriovnetwork.openshift.io; do
  echo "===== $res ====="
  kubectl get "$res" -A -o json | python3 -c 'import sys,json
s=sys.stdin.read()
if s:
 for obj in json.loads(s)["items"]:
  sp=obj["spec"]
  if obj["kind"]=="NicClusterPolicy":
   print("Sections:",list(sp))
   sp={k:sp[k] for k in ("rdmaSharedDevicePlugin","sriovDevicePlugin","nvIpam","secondaryNetwork","nodeAffinity","nodeSelector") if k in sp}
  print(obj["metadata"]["name"],json.dumps(sp,indent=2))'
done
for res in network-attachment-definitions.k8s.cni.cncf.io sriovnetworknodestates.sriovnetwork.openshift.io ippools.nv-ipam.nvidia.com ippools.crd.projectcalico.org servicecidrs ipaddresspools.metallb.io; do
  echo "===== $res ====="; kubectl get "$res" -A -o wide
done
for n in "$@"; do
  echo "===== $n ====="
  if command -v cmsh >/dev/null; then cmsh -c "device; use $n; interfaces; list"; fi
  kubectl get node "$n" -o json | python3 -c 'import sys,json
s=json.load(sys.stdin)
print("Allocatable:",{k:v for k,v in s["status"]["allocatable"].items() if "/" in k})'
  kubectl get pods -A --field-selector "spec.nodeName=$n" -o wide
  ssh -o BatchMode=yes -o ConnectTimeout=8 "$n" 'bash -s' <<'REMOTE' || echo "LỖI kiểm tra SSH, không triển khai khi thiếu dữ liệu"
hostname
ip -br address
ip -4 route show table all
lspci -Dnn | grep -Ei 'Mellanox|ConnectX|BlueField'
ibdev2netdev
rdma link show
nvidia-smi topo -m
ibv_devinfo | grep -E 'hca_id:|port:|state:|active_mtu|max_mtu|link_layer'
lsmod | grep -E 'mlx5|ib_core|nvidia_peermem'
findmnt -t lustre
command -v lnetctl >/dev/null && lnetctl net show
command -v lctl >/dev/null && lctl list_nids
for d in /sys/class/net/*; do
  [ -f "$d/device/vendor" ] || continue
  [ "$(cat "$d/device/vendor")" = 0x15b3 ] || continue
  [ ! -e "$d/device/physfn" ] || continue
  bdf=$(basename "$(readlink -f "$d/device")")
  echo "==== PF ${d##*/} PCI $bdf ===="
  lspci -Dnn -s "$bdf"
  for m in "$d"/device/infiniband/*; do [ -d "$m" ] && echo "HCA=${m##*/}"; done
  for f in mtu mode device/sriov_totalvfs device/sriov_numvfs; do
    [ -r "$d/$f" ] && echo "$f=$(cat "$d/$f")"
  done
  if command -v mlxconfig >/dev/null; then
    mlxconfig -d "$bdf" -e q 2>&1 | grep -Ei 'SRIOV_EN|NUM_OF_VFS|LINK_TYPE|Current|Next Boot|FAILED|error|^-E-' || echo 'Vui lòng chạy mlxconfig thủ công để xác minh'
  else echo 'Thiếu mlxconfig, cần xác minh bằng MFT được hỗ trợ'; fi
done
echo "===== Hết kiểm tra host ====="
REMOTE
done
echo "Đã thu thập dữ liệu. Kiểm tra thủ công cả lỗi, IP, LNet, cáp và Current/Next Boot. Đây không phải kết quả PASS."
