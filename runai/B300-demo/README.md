# DGX B300 | Run:ai demo | 2 node, 16 GPU, 8 rail mỗi Pod

## 1. Admin trên headnode

Kiểm tra **Organization → Projects → demo** đúng cluster và namespace `runai-demo`. Project cần được phép sử dụng đồng thời 16 GPU qua quota hoặc over-quota trên pool chứa 02g và 02h. Hai node cần rảnh cả Kubernetes và Slurm. Script kiểm tra Pod GPU và PID GPU, không giữ chỗ với Slurm. Không đổi quota, quyền hay chính sách bảo mật. Chạy một phiên duy nhất. Yêu cầu Python 3.9+, kubectl với context `kubernetes-admin@default`, SSH batch từ headnode tới hai node và quyền tạo, exec, xóa Pod test.

```bash
cd ~/temp/runai
unzip B300-demo.zip
cd B300-demo
sha256sum -c SHA256SUMS
python3 test.py go
```

- `plan` kiểm tra admission với Pod GPU bằng server dry-run, 8 IPPool và cấu hình mạng dự kiến. Không tạo tài nguyên. Dry-run không đảm bảo scheduler sẽ cấp GPU.
- `setup` chạy các kiểm tra trên và tạo các SriovIBNetwork còn thiếu trong network-operator. Đợi operator tạo đủ 8 NAD trong runai-demo. Không chạy workload.
- `go` bao gồm setup và chạy đúng 2 Pod tạm qua runai-scheduler trên hl3-dgx-b300-02g và hl3-dgx-b300-02h. Đây là kiểm tra hạ tầng qua Kubernetes. Để chạy một Training gốc của Run:ai xem mục 3. Không chạy hai bài đồng thời.
- Chỉ thêm demo-ib-a đến demo-ib-h vào project demo, dùng lại b300-ib-pool-a đến b300-ib-pool-h. Không sửa VF, PF, IPPool, policy, network cũ hoặc nhãn node. Dùng chung IPPool và fabric không tạo phân vùng IB riêng. Nếu bị gián đoạn, kiểm tra lỗi rồi chạy lại go. Tài nguyên mạng đã tạo được giữ nguyên. Tránh chạy lại rollout hay test.py all của gói cũ vì chúng kiểm kê cấu hình cũ và nhắm vào runai-test-project.

Image mặc định là `nvcr.io/nvidia/pytorch:26.04-py3`. Script kiểm tra cache qua SSH. Khi thiếu, kubelet thử pull với IfNotPresent. Nếu cụm kín, chỉ định image PyTorch tương thích B300 của mirror đã có quyền pull bằng cách đặt biến B300_IMAGE bằng tên đầy đủ gồm registry, repository và tag trước khi chạy. Đồng bộ tên này cho Environment. Credential của Run:ai UI có thể không áp dụng cho Pod tạo trực tiếp. Kiểm tra quyền pull của service account trong runai-demo nếu gặp lỗi xác thực. Không đưa token vào log.

## 2. Tạo tài nguyên dùng lại trong giao diện

Chọn đúng cluster và scope **demo**. Gán quyền sử dụng project, assets và submit Training cho nhóm dev đã được phê duyệt. Không cần cấp kubeconfig admin. Tên mục có thể khác theo phiên bản và policy.

1. **Workload manager → Compute resources → +NEW COMPUTE RESOURCE**. Đặt tên `b300-8g-8ib`. Chọn 8 GPU nguyên cho mỗi Pod, bật **Increase shared memory size**. Dùng **+EXTENDED RESOURCES** thêm 8 dòng sau.

| Resource | Quantity | Network | Interface |
|---|---:|---|---|
| nvidia.com/sriovib_resource_a | 1 | demo-ib-a | raila |
| nvidia.com/sriovib_resource_b | 1 | demo-ib-b | railb |
| nvidia.com/sriovib_resource_c | 1 | demo-ib-c | railc |
| nvidia.com/sriovib_resource_d | 1 | demo-ib-d | raild |
| nvidia.com/sriovib_resource_e | 1 | demo-ib-e | raile |
| nvidia.com/sriovib_resource_f | 1 | demo-ib-f | railf |
| nvidia.com/sriovib_resource_g | 1 | demo-ib-g | railg |
| nvidia.com/sriovib_resource_h | 1 | demo-ib-h | railh |

2. **Workload manager → Environments → +NEW ENVIRONMENT**. Đặt tên `pytorch-b300-ib`, chọn image đã kiểm tra ở mục 1, IfNotPresent và credential phù hợp nếu cần. Thêm Linux capability `IPC_LOCK` nếu policy cho phép. Có thể đặt `NCCL_DEBUG=INFO` trong lúc kiểm tra. Để dev tùy chỉnh lệnh chạy. Không hardcode tên mlx5 của host cho VF trong Pod.
3. **Workload manager → Templates → +NEW TEMPLATE → Training**. Tạo `b300-2n-16g-ib`, chọn Distributed, PyTorch, **Workers only**, 2 workers, mỗi worker dùng Compute và Environment trên. Chọn pool chứa B300 nếu có nhiều pool. Chọn Restart policy Never cho test. Thêm annotation sau vào cấu hình workload áp dụng cho cả hai Pod. Dòng đầu là key, dòng thứ hai là value, không thêm dấu ngoặc kép.

```text
k8s.v1.cni.cncf.io/networks
demo-ib-a@raila,demo-ib-b@railb,demo-ib-c@railc,demo-ib-d@raild,demo-ib-e@raile,demo-ib-f@railf,demo-ib-g@railg,demo-ib-h@railh
```

4. Để kiểm tra ngay từ UI, chọn command `bash` và hai arguments tách riêng. Argument thứ nhất là `-lc`. Dán toàn bộ đoạn dưới làm **một** argument thứ hai. Nếu UI không hỗ trợ nhiều dòng, dùng CLI ở mục 3. Sau khi kiểm tra, thay lệnh bằng lệnh train và mount dữ liệu của dev. Chỉ gắn PVC đã được cấp cho demo.

```bash
set -eu
test "$WORLD_SIZE" = 2
for r in a b c d e f g h; do test -d "/sys/class/net/rail$r"; done
export NCCL_NET=IB NCCL_IB_DISABLE=0 NCCL_DEBUG=INFO NCCL_SOCKET_IFNAME='=eth0'
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
cat > "$d/check.py" <<'PY'
import torch, torch.distributed as dist, os, datetime
torch.cuda.set_device(int(os.environ['LOCAL_RANK']))
dist.init_process_group('nccl',timeout=datetime.timedelta(seconds=150))
if dist.get_world_size()!=16: raise RuntimeError('Expected 16 ranks')
r=dist.get_rank()
x=torch.full((1048576,),r+1.,device='cuda')
dist.all_reduce(x)
if not torch.all(x==136).item(): raise RuntimeError('Bad sum')
print('ALLREDUCE_OK rank=%d sum=136'%r,flush=True)
dist.destroy_process_group()
PY
timeout 420s torchrun --nnodes=2 --nproc-per-node=8 --node-rank="$RANK" --master-addr="$MASTER_ADDR" --master-port="$MASTER_PORT" "$d/check.py"
```

Cấu hình PyTorch cần tự cấp RANK, WORLD_SIZE, MASTER_ADDR và MASTER_PORT cho từng worker.
Kiểm tra trên cả hai Pod các extended resources, annotation Multus và network-status. Nếu policy ẩn trường annotation, liên hệ admin cấu hình mẫu hoặc dùng CLI có quyền tương ứng. Chỉ chọn Compute resource chưa đủ để Multus gắn đủ 8 interface. Template và CLI để scheduler chọn hai node phù hợp. Để kiểm tra riêng 02g và 02h dùng mục 1.

## 3. Dev dùng Run:ai CLI

Đăng nhập Run:ai CLI, chọn đúng cluster và dùng tài khoản được quyền trong demo. Sau khi admin hoàn tất mục 1, chạy trong thư mục B300-demo. Có thể đặt RUNAI_NODE_POOL bằng tên pool chứa B300 trước khi chạy. Script kiểm tra cờ CLI rồi submit một Training PyTorch có 2 worker, không thêm Pod master riêng. Không cần kubectl. Việc gửi lệnh thành công chưa xác nhận workload thành công.

```bash
bash runai-dev.sh
```

Theo dõi **Workload manager → Workloads → demo → workload vừa tạo → Logs** của cả hai worker. Mặc định dùng worker.py kiểm tra VF và AllReduce. Lệnh tùy chọn sau đây dành cho image có sẵn /workspace/train.py hỗ trợ torchrun. Sửa đường dẫn cho đúng ứng dụng. Khi truyền lệnh tùy chọn, dev tự cấu hình NCCL cho ứng dụng.

```bash
bash runai-dev.sh bash -lc 'exec torchrun --nnodes=2 --nproc-per-node=8 --node-rank="$RANK" --master-addr="$MASTER_ADDR" --master-port="$MASTER_PORT" /workspace/train.py'
```

## 4. Đọc kết quả

- Admin cần thấy `DEMO_NETWORKS_OK 8/8`, hai dòng NETWORK_OK với 16 IP khác nhau, hai WORKER_OK và `PASS NCCL/IB gh 16/16 ranks sum=136`. Log trong nccl-demo-go-*/test.log và node-0.log, node-1.log. Pod tạm được yêu cầu xóa cuối bài. Nếu mất kết nối, kiểm tra UID và tên trong log trước khi dọn riêng Pod còn sót.
- Mẫu CLI cần hai worker thành công, tổng cộng 16 rank từ 0 đến 15 và tổng 136, WORKER_OK 0 và 1. Mẫu ngắn UI chỉ in ALLREDUCE_OK cho từng rank.
- Phép thử ép NCCL dùng IB. Kết quả đúng không đo băng thông hoặc chứng minh mọi rail đều có tải, cân bằng tải hay GPUDirect RDMA. Đối chiếu NET/IB, GDRDMA và COUNTER_DELTA. NA là thiếu bộ đếm. Nếu VF không ACTIVE, kiểm tra UFM/SM virtualization, GUID và partition cho VF.
- Nếu Pending, xem events, quota, node pool và tài nguyên trống. Nếu FailedCreatePodSandBox, kiểm tra Multus, NAD, NV-IPAM, SR-IOV CNI và VF. Nếu webhook báo sai project, kiểm tra namespace thực tế của demo trong UI và đồng bộ project. Không tắt webhook.

```bash
kubectl -n runai-demo get network-attachment-definitions.k8s.cni.cncf.io
kubectl -n runai-demo get pods -o wide
kubectl -n runai-demo get events --sort-by=.metadata.creationTimestamp | tail -40
```

## Tài liệu hãng

- [Network Operator 26.1.2](https://docs.nvidia.com/networking/network-operator/v26.1.2/deployment-guide-kubernetes)
- [Run:ai Compute resources](https://run-ai-docs.nvidia.com/self-hosted/workloads-in-nvidia-run-ai/assets/compute-resources)
- [Distributed Training templates](https://run-ai-docs.nvidia.com/self-hosted/workloads-in-nvidia-run-ai/workload-templates/training-templates/distributed-training-templates)
- [Run:ai PyTorch CLI](https://run-ai-docs.nvidia.com/self-hosted/reference/cli/runai/runai_training_pytorch_submit)
