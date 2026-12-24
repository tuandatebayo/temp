# Cài SR-IOV RDMA 8 rail trên DGX B300 InfiniBand

**Phạm vi** là hai node thử nghiệm trong cụm BCM 11.34.1, Run:ai 2.26.x, Network Operator 26.1.2, containerd, Ubuntu 24.04. Dùng trên BCM Head Node quản trị cụm Kubernetes user. Tên dgx14, dgx15, runai-test và network-operator trong hướng dẫn là ví dụ. Chọn node rảnh và project thử thật. Bộ này gồm script, mẫu cấu hình và tài liệu, không chứa chart, image, driver, credential hoặc phần mềm NVIDIA.

**Không chạy `kubectl apply -f out/`**. Chạy từng phần, dừng ngay khi có lỗi hoặc kết quả khác điều kiện trong hướng dẫn. Các bước Helm, NicClusterPolicy, Multus và CRD có thể ảnh hưởng toàn cluster. Label pilot chỉ giới hạn việc cấp IP theo node và các policy VF của bộ này. Cài Multus có thể thay đổi chuỗi CNI của các Pod được tạo mới.

## 1. Xác minh trước khi thay đổi

Yêu cầu trên head node gồm Bash, Python 3.8+, SSH theo tên Kubernetes, kubectl, Helm 3, quyền đọc host và quản trị cluster cho bước triển khai. Cần có chart cục bộ đúng phiên bản và mirror đầy đủ. Dùng shell Bash trong thư mục đã giải nén. Không bật ghi lại toàn bộ phiên chứa thông tin Helm nhạy cảm.

```bash
umask 077
kubectl config current-context
kubectl get nodes -o wide
helm list -A
export N1=dgx14 N2=dgx15 OP=network-operator NS=runai-test REL=network-operator
bash 01-precheck.sh "$N1" "$N2"
```

Đọc file precheck-*.log. Kiểm tra lỗi API, SSH, quyền. Thiếu CRD có thể là bình thường trước khi bật operator. Các file log chứa thông tin hạ tầng nội bộ, cần ẩn dữ liệu nhạy cảm trước khi chia sẻ.

1. Xác minh Kubernetes context là cụm chạy Run:ai. Kiểm tra release, namespace, version, tên NicClusterPolicy, thành phần đã có và nguồn quản lý (BCM, Helm, GitOps). Nếu BCM/GitOps quản lý, cập nhật nguồn cấu hình tương ứng để tránh bị hoàn tác.
2. Trên UFM đang quản lý fabric, kiểm tra SM virtualization, partition/P_Key, VF GUID. Dùng `show ib sm virtualization` nếu CLI hỗ trợ. Kiểm tra yêu cầu `defmember=full` với quản trị fabric, giữ nguyên phân vùng lưu trữ và chính sách tenant. Không khởi động thêm OpenSM trên head node.
3. Lập bảng từng node gồm rail A–H, switch port, PCI BDF, PF netdev, mlx5_x, GPU gần nhất. Dùng sơ đồ cáp, UFM, `ibdev2netdev`, `nvidia-smi topo -m`. Mỗi cổng compute phải là ConnectX-8 InfiniBand Active/LinkUp, kiểm tra XDR 800G và active_mtu 4096. Script giả định cùng tên PF cho cùng rail trên hai máy. Nếu mapping khác nhau, dừng và tách nhóm selector theo phần cứng. Không dùng chỉ số mlx5_x làm pfNames.
4. Loại các cổng BlueField-3, quản trị và LNet khỏi danh sách. Kiểm tra `lnetctl net show`, `lctl list_nids`, `findmnt -t lustre`. Nếu compute và storage dùng chung PF, phải xử lý phụ thuộc Lustre trước. Giữ IP host do BCM quản lý. MTU 4000 là mẫu computenet của B300. Tool không ghi đè MTU của PF hoặc VF. Xác minh MTU hiệu lực của Pod sau khi cấp.
5. Kiểm tra `mlxconfig -d <BDF> -e q` ở từng PF. So sánh Current với Next Boot của SRIOV_EN, NUM_OF_VFS và LINK_TYPE_P1 nếu có. Đọc `sriov_totalvfs` và `sriov_numvfs`. Chỉ tiếp tục khi firmware hiện hành sẵn sàng cho kế hoạch, tốt nhất đã khớp số VF, từng PF có đủ capacity và VF cũ không được ai sử dụng. Không ghi sysfs song song với operator. Nếu firmware chưa đúng, xử lý riêng từng máy trong maintenance window theo quy trình DGX/ConnectX-8 được hỗ trợ, rồi kiểm tra lại. Reboot OS trên B300 có thể chưa reload firmware do BMC vẫn cấp nguồn. Xem tài liệu firmware cuối trang, xác minh feature gate theo bản cài trước khi cân nhắc reset. Không sao chép lệnh reset hoặc địa chỉ PCI từ H200. Bộ này không thay đổi firmware.
6. Kiểm tra cả workload Kubernetes, Slurm và tiến trình chạy trực tiếp. Đưa hai máy vào lịch bảo trì, bảo đảm không có job, PDB bị kẹt hoặc VF dùng bởi VM. Bảo đảm có console BMC. BCM 11.34.1 liệt kê K8s 1.36.6 và Network Operator 26.1.2, còn bảng riêng của operator mới liệt kê upstream 1.31–1.35. Xác nhận hỗ trợ với NVIDIA nếu cần chứng nhận chính thức.

### Nếu đang dùng rdma/ib_compute

```bash
kubectl get nicclusterpolicies.mellanox.com -o yaml
kubectl get ds -A | grep -Ei 'rdma|sriov|multus'
kubectl get pods -A -o custom-columns='NS:.metadata.namespace,POD:.metadata.name,NODE:.spec.nodeName,LIMITS:.spec.containers[*].resources.limits' | grep -Ei 'rdma|sriov'
```

Dừng nếu Shared và SR-IOV sẽ cùng quảng bá 8 PF. Di chuyển workload trước. Với plugin riêng, sửa cấu hình gốc của DaemonSet/Helm để loại hai node khỏi selector hoặc nodeAffinity của **riêng plugin Shared**. Nếu plugin được NicClusterPolicy quản lý toàn cụm, tránh patch DaemonSet con hoặc xóa trường rdmaSharedDevicePlugin trên toàn cụm chỉ để thử hai máy. Cần tách pool bằng selector được bản cài hỗ trợ, dùng cluster thử riêng, hoặc chuyển đổi trong cửa sổ bảo trì toàn bộ phạm vi bị ảnh hưởng. Nếu cùng một NicClusterPolicy quản lý cả mạng, đổi nodeAffinity chung cũng có thể loại nhầm Multus.

Nếu đã có kế hoạch ngừng hẳn plugin Shared cho **toàn cụm**, không còn người dùng nào và policy không do Helm/GitOps ghi đè, sao lưu trước, kiểm tra thay đổi rồi mới thực hiện riêng thao tác dưới đây. Bỏ qua toàn bộ đoạn này nếu chỉ pilot.

```bash
kubectl get nicclusterpolicy nic-cluster-policy -o yaml > saved-shared-policy.yaml
kubectl patch nicclusterpolicy nic-cluster-policy --type=merge -p '{"spec":{"rdmaSharedDevicePlugin":null}}' --dry-run=server -o yaml
# Sau khi đã kiểm tra phạm vi toàn cụm mới dùng thao tác tương ứng bỏ --dry-run=server.
```

Đợi resource cũ trên pilot biến mất hoặc allocatable bằng 0. Nếu plugin khác chỉ phục vụ NIC khác, sau khi xác nhận thủ công selector, thêm `"verifiedDisjointPlugins": true` vào site.json trước khi render. Công cụ vẫn chặn rdma/ib_compute còn số lượng khả dụng trên pilot.

## 2. Chuẩn bị cấu hình site và sao lưu

```bash
kubectl config current-context
cp -n site.example.json site.json
vi site.json
```

- Điền context, nodes, operatorNamespace, projectNamespace và prefix thực tế. Project phải tồn tại và có đủ quota. Ví dụ namespace Run:ai là runai-test. Cả 8 NetworkAttachmentDefinition (NAD) sẽ đặt ngay trong namespace này.
- Mỗi dòng rails là [rail, PF netdev, CIDR VF, IP gateway]. Dùng các giá trị đã phê duyệt. Ví dụ minh họa một dòng `["a","ibp24s0","10.160.0.0/22","10.160.0.1"]`. Không suy ra địa chỉ gateway thực từ ví dụ. Chọn 8 subnet khác nhau, cùng rail trên các node dùng chung pool. Giữ đường mặc định của Pod trên eth0, không đặt default-route cho 8 VF.
- Điền reservedCIDRs là mảng CIDR IPv4 phải tránh gồm mạng host/ibnet, storage, Calico, Service, MetalLB, VPN, mạng liên site và tất cả pool khác. Chuyển các khoảng IP thành CIDR tương ứng. Ví dụ cú pháp `["10.149.0.0/16","192.168.0.0/16"]`. Tool không tự biết các tuyến ngoài cụm.
- Với 15 node và blockSize 32, mỗi rail cần tối thiểu 480 địa chỉ cấp theo block cộng dự phòng. /22 là lựa chọn có dư dung lượng. vfPerPF=8 là phương án thử khi firmware và nhu cầu phù hợp, không phải thông số bắt buộc. Một worker 8 GPU chỉ xin 1 VF mỗi rail.
- repo mặc định nvcr.io/nvidia/mellanox khi containerd có mirror. Nếu dùng registry riêng, điền đường dẫn đúng đến thư mục chứa plugins, multus-cni và nvidia-k8s-ipam. Trường này chỉ áp dụng cho NicClusterPolicy. Image của subchart và các hook phải có mirror tương ứng hoặc cấu hình riêng trong Helm.
- testImage là đường dẫn image nội bộ đã kiểm tra có Bash, PyTorch CUDA, torchrun, NCCL, libibverbs và provider mlx5. Nên có iproute2, ibverbs-utils, perftest. Nếu chạy thêm MPIJob, xem yêu cầu cuối bài.

```bash
python3 02-render.py site.json out
cat out/runai.txt
cat out/20-rollout.yaml out/21-pools.yaml out/30-policies.yaml out/31-networks.yaml
kubectl get nodes -l b300-ib-pilot=enabled
kubectl get namespace "$OP" "$NS"
# Đọc kỹ kết quả trên rồi mới sao lưu
export BK="backup-$(date +%Y%m%d-%H%M%S)"
mkdir -m 700 "$BK"
helm get values "$REL" -n "$OP" -o yaml > "$BK/values.yaml"
helm history "$REL" -n "$OP" > "$BK/history.txt"
helm get manifest "$REL" -n "$OP" > "$BK/helm-manifest.yaml"
kubectl get nicclusterpolicies.mellanox.com -o yaml > "$BK/ncp.yaml"
for r in sriovoperatorconfigs sriovnetworknodepolicies sriovnetworkpoolconfigs sriovibnetworks ippools.nv-ipam.nvidia.com network-attachment-definitions.k8s.cni.cncf.io; do
  kubectl get "$r" -A -o yaml > "$BK/$r.yaml"
done
```

Đợt đầu label phải chưa chọn node nào. Đối chiếu các tên và selector để không chiếm tài nguyên cũ. Nếu tên trùng, dừng trước khi apply. Không commit backup vào Git và không gửi ra ngoài. Tạo thư mục out mới nếu sửa site.json, cập nhật đường dẫn ở các lệnh sau.

## 3. Hoàn thiện Network Operator trên cụm đã cài

Bỏ qua nâng cấp nếu thành phần đã sẵn sàng. Không cài release thứ hai. Ví dụ cho Helm 3 cùng phiên bản đã cài, chạy trong đúng context. Kiểm tra đường dẫn chart, release và namespace thay vì dựa vào mặc định.

```bash
helm list -n "$OP"
kubectl get crd | grep -Ei 'sriov|nv-ipam|network-attachment|niccluster'
kubectl get ds -A | grep -Ei 'multus|sriov|mofed|ipam|nfd|node-feature'
kubectl get sriovoperatorconfigs -A -o yaml
kubectl get nicclusterpolicies.mellanox.com -o yaml
```

Nếu thiếu SR-IOV Operator và release thuộc Helm, đối chiếu NFD, maintenance operator, image mirror, CNI bin/config path, resourcePrefix và configDaemonNodeSelector với nhãn thực tế. Overlay 10 chỉ kích hoạt SR-IOV. Kiểm tra chart có sẵn các CRD và hook. Helm upgrade không tự bổ sung mọi CRD mới của subchart. Nếu thiếu, sử dụng CRD đúng phiên bản theo hướng dẫn nâng cấp hãng. Không dùng URL latest để cài CRD.

```bash
export CHART=/duong-dan-thuc-te/network-operator-26.1.2.tgz
helm show chart "$CHART"
helm show values "$CHART" > "$BK/chart-values.yaml"
helm upgrade "$REL" "$CHART" -n "$OP" --reuse-values -f out/10-enable-sriov.yaml --dry-run > "$BK/preview.txt"
# Chỉ chạy khi preview đúng, đủ image và có cửa sổ bảo trì
helm upgrade "$REL" "$CHART" -n "$OP" --reuse-values -f out/10-enable-sriov.yaml --wait --timeout 15m
```

Xác minh các image sriov-network-operator, config-daemon, device-plugin, ib-sriov-cni, sriov-cni và thành phần phụ theo chart. Kiểm tra webhook, NFD và CNI. Không cài thêm OFED container lên driver BCM đang quản lý. Nếu chart do BCM điều phối, lưu thay đổi vào cấu hình gốc của quy trình BCM.

### NicClusterPolicy

**Chỉ chọn một nhánh.** Nếu đã có Multus/nvIPAM hoạt động đúng, giữ nguyên. Nếu Multus đã do nền tảng khác quản lý, không cài thêm bản thứ hai. Bộ kiểm tra mặc định giả định Multus do NCP quản lý.

```bash
# Nhánh A. Chưa có bất kỳ NicClusterPolicy nào
kubectl create --dry-run=server -f out/11-new-nic-policy.yaml
kubectl create -f out/11-new-nic-policy.yaml
```

```bash
# Nhánh B. Có policy do quản trị viên quản lý, thiếu secondaryNetwork hoặc nvIpam
export NCP=nic-cluster-policy
kubectl get nicclusterpolicy "$NCP" -o json > "$BK/ncp-before.json"
kubectl patch nicclusterpolicy "$NCP" --type=merge --patch-file out/11-merge.json --dry-run=server -o yaml
# Xóa khỏi bản patch phần đã hoạt động, giữ các registry, tag và options riêng của site
kubectl patch nicclusterpolicy "$NCP" --type=merge --patch-file out/11-merge.json
```

Nếu Helm tạo NicClusterPolicy, đưa các trường tương ứng vào values gốc. Không áp patch trực tiếp lên tài nguyên sẽ bị reconcile. Nếu cấu hình mới, policy có phạm vi cluster. Quan sát cả Pod mạng cũ lẫn Pod thử mới. Kiểm tra các CRD nvIPAM sau khi operator reconcile.

```bash
kubectl get nicclusterpolicy -o wide
kubectl get pods -n "$OP" -o wide
kubectl get sriovoperatorconfigs -n "$OP" -o yaml
kubectl get sriovnetworknodestates -n "$OP"
kubectl get ippools.nv-ipam.nvidia.com -A
kubectl get network-attachment-definitions.k8s.cni.cncf.io -A
```

Chờ policy ready, operator và daemon khỏe, Pod Calico mới tạo truy cập được DNS và Service. Hai node phải có SriovNetworkNodeState trước khi kích hoạt policy. Kiểm tra selector config daemon nếu thiếu node, không gán nhãn giả để vượt điều kiện driver.

## 4. Tạo 8 rail và đưa từng node vào thử

Chỉ thực hiện trong thời gian bảo trì. Các lệnh bên dưới dùng create để không ghi đè tài nguyên có sẵn. Nếu tài nguyên đã tồn tại, đối chiếu từng tên với backup, không xóa hoặc đổi sang apply hàng loạt. Nếu lỗi giữa chừng, kiểm tra các đối tượng đã tạo trước khi tiếp tục.

```bash
python3 03-check.py out before "$N1"
python3 03-check.py out before "$N2"
kubectl get nodes -l b300-ib-pilot=enabled
kubectl get sriovnetworkpoolconfigs -A -o yaml
kubectl get sriovnetworknodepolicies -A -o yaml
kubectl get sriovibnetworks -A
kubectl get ippools.nv-ipam.nvidia.com -A
kubectl get network-attachment-definitions.k8s.cni.cncf.io -n "$NS"
```

Phải có hai lần kiểm tra đạt, chưa node nào khớp label, không có policy/pool khác trùng selector hoặc tên. Nếu dùng SriovNetworkPoolConfig đã có, xác minh hiệu lực giới hạn một node, không thêm pool trùng. Mẫu đặt maxUnavailable bằng số nguyên 1. Nếu CRD của site định nghĩa dạng chuỗi, kiểm tra `kubectl explain sriovnetworkpoolconfig.spec.maxUnavailable` và sửa cho đúng trước khi tạo. Không dùng 100%.

```bash
# Phải đạt dry-run trước khi tạo thật
kubectl create --dry-run=server -f out/20-rollout.yaml
kubectl create --dry-run=server -f out/21-pools.yaml
kubectl create --dry-run=server -f out/30-policies.yaml
kubectl create --dry-run=server -f out/31-networks.yaml
```

```bash
# Áp dụng từng file sau khi kiểm tra. Không gắn nhãn node trong bước này
kubectl create -f out/20-rollout.yaml
kubectl create -f out/21-pools.yaml
kubectl get ippools.nv-ipam.nvidia.com -n "$OP"
kubectl create -f out/30-policies.yaml
kubectl create -f out/31-networks.yaml
kubectl get sriovnetworknodepolicies,sriovibnetworks -n "$OP"
kubectl get network-attachment-definitions.k8s.cni.cncf.io -n "$NS"
```

Nếu admission webhook yêu cầu phải có node được chọn hoặc tham chiếu policy đã tồn tại, kiểm tra thông báo trước khi chuyển bước. Cài pool giới hạn trước, chỉ gắn nhãn node thứ nhất đã sẵn sàng bảo trì, rồi kiểm tra dry-run từng loại theo thứ tự phụ thuộc. Một policy thật khớp node có thể kích hoạt drain ngay. Không nới selector sang toàn bộ worker.

### Node thứ nhất

```bash
python3 03-check.py out before "$N1" && kubectl label node "$N1" b300-ib-pilot=enabled
kubectl get sriovnetworknodestates -n "$OP" -w
```

Dùng Ctrl+C để ngừng theo dõi khi hoàn tất. Kiểm tra đúng 8 PF, số VF mỗi PF, node Ready, trạng thái sync, Pod hệ thống, IP Pool, LNet và mount Lustre. Nếu đang Reboot_Required, Failed hay liên tục reboot, dừng mở rộng và xem mục 7.

```bash
kubectl get nodes -l b300-ib-pilot=enabled
kubectl describe sriovnetworknodestate -n "$OP" "$N1"
python3 03-check.py out ready "$N1"
ssh "$N1" 'ibdev2netdev; lnetctl net show; findmnt -t lustre'
```

### Node thứ hai

Chỉ tiếp tục sau khi node thứ nhất đạt và đã đối chiếu lại firmware. Chờ sync thành công rồi chạy kiểm tra ready.

```bash
python3 03-check.py out before "$N2" && kubectl label node "$N2" b300-ib-pilot=enabled
kubectl get sriovnetworknodestates -n "$OP" -w
```

```bash
python3 03-check.py out ready "$N1"
python3 03-check.py out ready "$N2"
kubectl get nodes -l b300-ib-pilot=enabled
ssh "$N2" 'ibdev2netdev; lnetctl net show; findmnt -t lustre'
```

Nếu tên node FQDN khác hostname ngắn, dùng tên Kubernetes nhất quán và thêm alias SSH nếu cần. Kiểm tra node Ready và schedulable. Không tự uncordon khi operator chưa hoàn tất. Kiểm tra nhãn cũng còn sau reboot/provisioning. Tích hợp label với nguồn cấu hình BCM nếu cần giữ lâu dài.

## 5. Thử RDMA và NCCL trong Pod

Dùng project thử cho phép chạy Pod trực tiếp, IPC_LOCK, đủ quota 16 GPU, 2 VF mỗi loại trên hai máy, DNS và TCP nội bộ. Nếu site yêu cầu scheduler/queue Run:ai hoặc imagePullSecrets, thêm thiết lập đã phê duyệt vào Pod template. Nếu bị từ chối bởi policy, dùng đường submit workload đã được phép, không tắt policy. Image có eth0 cho mạng Calico, Python/PyTorch CUDA và torchrun. Kiểm tra môi trường nếu mạng chính tên khác.

```bash
kubectl create --dry-run=server -f out/40-test-0.yaml -f out/40-test-1.yaml
kubectl create -f out/40-test-0.yaml -f out/40-test-1.yaml
kubectl get pod -n "$NS" -o wide
bash 04-nccl.sh out
```

Bài thử mở hai phiên kubectl exec, mỗi máy 8 rank, địa chỉ Pod thứ nhất làm rendezvous qua eth0 cổng TCP 29579. Dùng NCCL_NET=IB để yêu cầu transport IB của NCCL, không chấp nhận socket fallback. Nếu site sử dụng plugin mạng ngoài như NCCL-UCX, cách ép IB có thể không phù hợp. Xem log và chỉnh transport có chủ đích. Script đặt thời gian tối đa 360 giây cho phiên exec và Pod tự hết hạn sau một giờ.

Điều kiện đạt gồm 16 rank trả đúng tổng 136, mỗi Pod thấy đủ 8 NAD và IP, NCCL sử dụng IB. Để xác nhận GPUDirect, đối chiếu log từng channel với GDRDMA hoặc chỉ dấu tương đương của plugin, kiểm tra DMA-BUF hoặc nvidia-peermem phù hợp, PCIe topology và provider mlx5. Xem port counters từng PF trước/sau khi chạy NCCL large message trên máy ít tải. Một bài nhỏ thành công chưa chứng minh sử dụng hết 8 rail hay đạt 800 Gb/s.

```bash
grep -Eh 'NET/IB|GDRDMA|via NET/Socket|ALLREDUCE_OK|WARN' nccl-*/node-*.log | tail -100
kubectl -n "$NS" exec b300-ib-test-0 -- ibv_devinfo
kubectl -n "$NS" exec b300-ib-test-1 -- ibv_devinfo
```

Nếu image có perftest, chọn thiết bị VF thật của cùng rail ở hai Pod, kiểm tra port và P_Key. Ví dụ lệnh cho hai terminal, thay tên thiết bị và địa chỉ IP thực tế. Không dùng tên PF của host. So sánh cùng tham số với baseline trên host, lặp đủ 8 rail. Đây là kiểm tra HCA, chưa phải benchmark bộ nhớ GPU.

```bash
# Terminal 1, điền tên VF của server khi được hỏi
read -rp "Tên HCA VF trên Pod 0: " VF_0
kubectl -n "$NS" exec b300-ib-test-0 -- ib_write_bw -d "${VF_0:?}" -i 1 -q 8 -s 8388608 -D 30 --report_gbits
# Terminal 2, dùng IP eth0 của Pod server làm kênh điều khiển
read -rp "Tên HCA VF trên Pod 1: " VF_1
IP_POD_0=$(kubectl -n "$NS" get pod b300-ib-test-0 -o jsonpath='{.status.podIP}')
kubectl -n "$NS" exec b300-ib-test-1 -- ib_write_bw -d "${VF_1:?}" -i 1 -q 8 -s 8388608 -D 30 --report_gbits "${IP_POD_0:?}"
```

Dọn 2 Pod do bộ này tạo, giải phóng 16 GPU trước khi chạy MPIJob.

```bash
kubectl delete -f out/40-test-0.yaml -f out/40-test-1.yaml --wait=true
```

### Benchmark tùy chọn theo mẫu NVIDIA Run:ai

File 50-mpi-optional.yaml điều chỉnh từ ib-nccl-test.yaml, dùng 2 worker × 8 GPU và SSH 2222. Yêu cầu MPI Operator v2beta1, image nội bộ có Open MPI tương thích với MCA trong file, SSH client/server, ssh-keygen, nccl-tests ở /usr/local/bin/all_reduce_perf_mpi, quyền root cho MPI và SSH key do MPI Operator mount ở /root/.ssh. Xác minh site cho phép SSH giữa Pod trong project thử, hostfile, IPC_LOCK, interface điều khiển eth0, image pull, giới hạn RAM và chính sách root. Không cài apt trong Pod. Chỉ chạy trên project thử cô lập. Không dùng file này nếu thiếu dependency. Lệnh ví dụ dùng tên job riêng.

```bash
kubectl get crd mpijobs.kubeflow.org
kubectl create --dry-run=server -f out/50-mpi-optional.yaml
kubectl create -f out/50-mpi-optional.yaml
kubectl -n "$NS" get pods -o wide
# Nhập tên launcher thực tế
read -rp "Tên Pod launcher: " LAUNCHER_POD
kubectl -n "$NS" logs -f "${LAUNCHER_POD:?}" | tee allreduce-b300.log
# Sau khi đã lưu log
kubectl delete -f out/50-mpi-optional.yaml
```

Đối chiếu #wrong=0, 16 rank, đường truyền IB/GDR, time cho message nhỏ và busbw cho cùng kích thước lớn. Đo ít nhất 3 lần nếu so sánh với Shared hoặc host. Giữ cùng image, topology, mapping rank, tải nền và tham số. Không quy đổi busbw NCCL thành tổng tốc độ 8 cổng. Không đặt ngưỡng phần trăm là chuẩn của NVIDIA.

## 6. Cấp tài nguyên cho Run:ai và mở rộng

```bash
cat out/runai.txt
```

Trong Compute Resources tạo cấu hình 8 GPU, thêm 8 Extended Resources theo file, mỗi loại 1. Đưa key/value annotation trong cùng file vào **metadata.annotations của từng worker Pod** bằng template, policy hoặc cơ chế workload được hỗ trợ. Xác minh YAML Pod đã sinh, network-status, RDMA devices và thử NCCL lại trong workload Run:ai thật. Một Compute Resource đơn lẻ chưa gắn được các interface.

Mẫu cấp NAD trong đúng namespace project thử. Với project khác, tạo các SriovIBNetwork tên CR khác duy nhất trỏ về resource và pool tương ứng, đặt networkNamespace đúng project và cập nhật annotation theo tên NAD thực tế. Có thể dùng NAD chung theo namespace/name nếu chính sách cho phép. Không tạo thêm policy VF trên cùng PF chỉ vì thêm project.

Mở rộng từng node sau khi đã kiểm tra hai máy, test lại sau reboot có kiểm soát và xác nhận storage bình thường. Label b300-ib-pilot=enabled là điều kiện duy trì policy, xóa nhãn sẽ yêu cầu thu hồi cấu hình. Trước khi thêm máy, so lại PCI, rail, firmware, địa chỉ và workload như bước 1. Script 03 chỉ kiểm tra cặp node trong site.json, không tự rollout toàn bộ. Với các đợt sau hãy rà soát nodeSelector/label đã dùng và thiết kế nhóm quản lý lâu dài. Không tạo thêm 8 policy trùng nhau.

## 7. Xử lý lỗi và quay lại cấu hình trước

| Hiện tượng | Việc cần kiểm tra |
|---|---|
| Không có SriovNetworkNodeState | SR-IOV subchart, CRD, nhãn daemon selector, driver wait, image mirror |
| InProgress, Draining, Reboot_Required | PDB, workload, Slurm, trạng thái node, BMC, firmware Current/Next Boot và log daemon |
| FailedCreatePodSandBox | NAD trong project, thiếu CNI binary, đường dẫn containerd, IP Pool hoặc Multus |
| VF không Active | SM virtualization, GUID, P_Key, link type và cáp đúng rail |
| Pending hoặc Insufficient | Prefix tài nguyên, 8 allocatable mỗi loại nếu cấu hình 8 VF, GPU trống, quota, scheduler, taint |
| NCCL treo | NetworkPolicy, TCP 29579, eth0, thiết bị IB, GDR, MPI và đường dẫn image |
| Lỗi tải image | Registry mirror, tên/tag, CA, pull secret tại đúng namespace và các image chạy qua hook |

```bash
kubectl -n "$OP" get pod -o wide
kubectl -n "$OP" describe sriovnetworknodestate "$N1"
kubectl -n "$OP" get events --sort-by=.lastTimestamp | tail -60
kubectl -n "$NS" describe pod b300-ib-test-0
kubectl -n "$NS" get events --sort-by=.lastTimestamp | tail -60
```

Khi lỗi, dừng thêm label mới. Ghi lại current state, log operator, event và hiện trạng storage. Nếu có dấu hiệu reboot lặp, xử lý tại console quản trị theo quy trình NVIDIA, không lặp thao tác firmware. Không tự xóa CRD, namespace, Helm release hay ép drain.

**Thu hồi pilot** chỉ khi đã xác minh các tài nguyên do đợt này tạo, không có workload sử dụng VF và đã có cửa sổ bảo trì. Gỡ workload thử và NAD trước. Gỡ label từng node trong lúc daemon vẫn hoạt động, đợi operator reconcile và so với trạng thái trước khi chuyển máy kế tiếp. Việc thu hồi có thể xóa VF và reboot. Không mặc định firmware tự khôi phục. Nếu trước đó đã có VF trên host, lập kế hoạch khôi phục đúng số lượng và chủ quản.

```bash
kubectl delete -f out/31-networks.yaml
kubectl label node "$N2" b300-ib-pilot-
kubectl get sriovnetworknodestates -n "$OP" -w
# Sau khi node 2 trở lại trạng thái dự kiến
kubectl label node "$N1" b300-ib-pilot-
kubectl get sriovnetworknodestates -n "$OP" -w
# Chỉ sau khi hết phụ thuộc
kubectl delete -f out/30-policies.yaml
kubectl delete -f out/21-pools.yaml
kubectl delete -f out/20-rollout.yaml
```

Đối chiếu IP host, link, LNet, số VF, workload và NCCL cũ sau từng máy. Nếu đã thay đổi NicClusterPolicy, khôi phục đúng các trường đã thay ở nguồn quản lý từ backup. Không apply nguyên file chứa metadata/status cũ. Chỉ rollback Helm về revision đã lưu khi đã đánh giá tác động đến CNI toàn cụm và loại hết phụ thuộc. Helm rollback không khôi phục firmware hoặc CRD. Chỉ bật lại Shared trên các PF sau khi SR-IOV không còn quản lý những PF đó.

## 8. Tài liệu gốc

- [DGX BasePOD B300 Deployment Guide](https://docs.nvidia.com/dgx-basepod/deployment-guides/dgx-basepod-b200/latest/b300/b300-nmc.html) · Add computenet, Deploy Run:ai.
- [B300 Network Deployment](https://docs.nvidia.com/dgx-basepod/deployment-guides/dgx-basepod-b200/latest/b300/b300-network.html) · InfiniBand Compute Fabric.
- [BCM 11.34.1 release notes](https://docs.nvidia.com/base-command-manager/bcm-11-release-notes/bcm11-34-1.html) và [Network Operator 26.1.2 Platform Support](https://docs.nvidia.com/networking/network-operator/v26.1.2/platform-support).
- [Run:ai Air-gapped Deployment](https://run-ai-docs.nvidia.com/self-hosted/2.26/getting-started/installation/bcm-install/airgapped-deployment#configure-the-network-operator) · Configure the Network Operator.
- [Run:ai B300 Configuration](https://run-ai-docs.nvidia.com/self-hosted/getting-started/installation/bcm-install/dgx-b300-configuration) · Mẫu có linkType ETH, MTU 9000 và pool 100% cần điều chỉnh trước khi dùng với InfiniBand.
- [Network Operator 26.1.2 Deployment](https://docs.nvidia.com/networking/network-operator/v26.1.2/deployment-guide-kubernetes#network-operator-deployment-with-an-sr-iov-infiniband-network) và [Helm values](https://docs.nvidia.com/networking/network-operator/v26.1.2/customizations/helm).
- [DGX Explained Installation](https://docs.nvidia.com/dgx-superpod/dgx-explained/network-operator/latest/network-operator-installation.html) · Mẫu 8 rail, 8 VF thử trên H100. [Validation](https://docs.nvidia.com/dgx-superpod/dgx-explained/network-operator/latest/validation.html) · SM virtualization.
- [NIC Firmware Configuration](https://docs.nvidia.com/networking/network-operator/latest/nic-conf-operator/nic-fw-configuration) · External BMC B300. Đây là bản latest, đối chiếu khả năng thực tế của bản cài.
- [Run:ai Compute Resources](https://run-ai-docs.nvidia.com/self-hosted/workloads-in-nvidia-run-ai/assets/compute-resources) và [Run:ai Validation Tests](https://run-ai-docs.nvidia.com/self-hosted/getting-started/installation/bcm-install/validation-tests#infiniband-sr-iov-nccl-tests-ib-nccl-test.yaml).

Các script và manifest trong bộ này được biên soạn cho quy trình thử, chưa chạy trên cụm thật. Các đường dẫn latest có thể thay đổi theo phiên bản.
