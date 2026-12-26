#!/usr/bin/env bash
# Native Run:ai training. Pass the project name linked to runai-test-project.
set -euo pipefail
cd "$(dirname "$0")"
: "${RUNAI_PROJECT:?Set RUNAI_PROJECT to the project mapped to runai-test-project}"
IMAGE=${B300_IMAGE:-nvcr.io/nvidia/pytorch:26.04-py3}
[[ $(kubectl config current-context) == kubernetes-admin@default ]] || { echo 'Wrong kube context'; exit 1; }
help=$(runai training standard submit --help)
for field in extended-resource annotation gpu-devices-request image-pull-policy; do
  grep -q -- "--$field" <<<"$help" || { echo "CLI thiếu --$field. Kiểm tra version, không gửi job thiếu VF."; exit 1; }
done
opts=()
nets=''
for r in a b c d e f g h; do
  res="nvidia.com/sriovib_resource_$r"
  actual=$(kubectl -n runai-test-project get network-attachment-definitions.k8s.cni.cncf.io "b300-ib-$r" -o 'go-template={{index .metadata.annotations "k8s.v1.cni.cncf.io/resourceName"}}')
  [[ "$actual" == "$res" ]] || { echo "NAD sai $r"; exit 1; }
  opts+=(--extended-resource "$res=1")
  nets+="${nets:+,}b300-ib-$r@rail$r"
done
if [[ -n ${RUNAI_NODE_POOL:-} ]]; then opts+=(--node-pools "$RUNAI_NODE_POOL"); fi
if [[ $# -eq 0 ]]; then
  # Verify assigned devices and IPoIB inside one native Training workload.
  probe=$(sed '/^def counters/,$d' worker.py)
  probe+=$'\nimport torch,fcntl,struct\ncheck(torch.cuda.device_count()==8,"need 8 GPUs")\nrailmap()\ns=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\nfor r in "abcdefgh":\n    iface="rail"+r\n    print(iface,socket.inet_ntoa(fcntl.ioctl(s,0x8915,struct.pack("256s",iface.encode()))[20:24]))\nprint("RUNAI_VF_OK")'
  set -- python3 -c "$probe"
fi
exec runai training standard submit "${RUNAI_JOB:-b300-ib-$(date +%m%d%H%M%S)}" \
  --project "$RUNAI_PROJECT" --image "$IMAGE" --image-pull-policy IfNotPresent \
  --gpu-devices-request 8 "${opts[@]}" --annotation "k8s.v1.cni.cncf.io/networks=$nets" --command -- "$@"
