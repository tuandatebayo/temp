# DGX B300 • 6 worker • Run:ai

Trạng thái đầu vào là 02g đã có 16 VF trên từng PF, 8 IPPool và 17 CR của giai đoạn trước. Dùng thư mục này độc lập. Chạy tại headnode có Python 3.8+, kubectl, SSH quản trị không tương tác và môi trường Slurm dùng cho các worker. Không cần chạy lại các script cũ. Script pilot cũ chỉ hiểu đúng một node đã gắn nhãn.

## Chạy trong phiên tmux hoặc screen

Giữ các node ngoài lịch cấp job Slurm và ngừng nhận workload mới trong lúc cấu hình. Operator có thể drain, reboot và làm gián đoạn dịch vụ một replica. Các tệp trong emptyDir có thể mất khi Pod bị thay thế. Cần bảo đảm khả năng phục hồi dịch vụ và dữ liệu. Chỉ dùng --maintenance khi đã dành cửa sổ bảo trì. Không bỏ PDB, không ép reboot, không chạy hai bản triển khai đồng thời.

    sha256sum -c SHA256SUMS
    python3 fleet.py fast --maintenance

Lệnh fast kiểm tra lại 02g, chuẩn bị 02h, sau đó chạy NCCL g/h song song với cấu hình lần lượt 02a, 02c, 02d, 02f. Chỉ gắn hai nhãn rdma-fabric=b300 và b300-ib-pilot=enabled cho node cần xử lý, không thay đổi 02g, control plane hoặc H200. Nếu đã gắn nhãn, script chờ trạng thái ổn định. Chờ tối đa 25 phút mỗi máy. Giữ nguyên nhãn sau triển khai. Không gỡ nhãn trong lúc Operator xử lý.

Lệnh fast kiểm tra cấu hình tài nguyên, PF, firmware Current/Next Boot, bộ nhớ đệm image, GPU, PDB và một số điều kiện workload. Chỉ đọc firmware. Thiếu image của SR-IOV thì dùng crictl pull qua registry đã cấu hình. Kết quả kiểm tra không đảm bảo HA, đúng sơ đồ cáp vật lý, không có job Slurm mới hoặc SM virtualization đã bật. Không có thao tác tự động với UFM, driver, MTU, Slurm hay firmware. Nếu 02a/c/d/f có thứ tự PCI, tên PF hoặc firmware khác thì đối chiếu lại, không áp ép.

Lỗi test g/h được lưu riêng và được báo khi kết thúc. Lệnh fast vẫn tiếp tục triển khai từng node nếu các kiểm tra hạ tầng đạt. Lỗi triển khai node sẽ dừng gắn nhãn node kế tiếp. Sau xử lý, dùng rollout để tiếp tục mà không chạy lại test g/h. Nếu cần thử trước khi ghi, dùng plan. Lệnh plan chỉ đọc và server dry-run nhãn.

    python3 fleet.py plan
    python3 fleet.py status
    python3 fleet.py rollout --maintenance

## Test Run:ai

Fast chạy thử cặp g/h. Khi cả 6 node đều sẵn sàng, kiểm tra những node còn lại lần lượt.

    python3 test.py rest

Chạy riêng theo nhu cầu, dùng một lệnh tại một thời điểm.

    python3 test.py gh
    python3 test.py ac
    python3 test.py df
    python3 test.py all

Cần Run:ai project gắn namespace runai-test-project, đủ quota 16 GPU và quyền tạo, exec, đọc log và xóa Pod test. Test dùng trực tiếp Pod Kubernetes có schedulerName=runai-scheduler. Nếu hệ thống yêu cầu nhãn queue, đặt RUNAI_QUEUE bằng tên queue thực đã kiểm tra trước khi chạy. Không có fallback sang default-scheduler. Test dùng hai Pod riêng, không gang scheduling, không đổi quota và không tạo Compute Resource asset. Cần cho phép lưu lượng Pod-to-Pod trên eth0, bao gồm TCP 29579, các cổng bootstrap NCCL và DNS.

Kiểm tra cache trước trên hai máy, sau đó dùng IfNotPresent. Mặc định là nvcr.io/nvidia/pytorch:26.04-py3 theo ví dụ NVIDIA. Thiếu cache thì kubelet sử dụng cấu hình mirror/registry hiện có. Nếu bị chặn hoặc dùng tên image nội bộ, đặt B300_IMAGE thành đầy đủ repository và tag của image PyTorch có torch.distributed, CUDA, NCCL, ibverbs, bash, python3 và hỗ trợ B300. Không tải gói apt trong Pod. Dành đủ dung lượng cho image. Nếu chờ quá 15 phút, xem events trong log. Khi state là ImagePullBackOff, sửa mirror, xác thực hoặc tên image rồi chạy riêng test.py. Không cần cấu hình lại VF.

Mỗi Pod xin 8 GPU và 1 VF từ mỗi rail a–h. Kiểm tra annotation network-status, đúng 8 subnet, 16 địa chỉ IP không trùng, thiết bị verbs, VF Active, DNS. NCCL_NET=IB, NCCL_IB_HCA giới hạn đúng 8 HCA tìm thấy trong Pod. Kiểm tra 8 lần all-reduce 64 MiB, 16 rank, mỗi phần tử phải bằng 136. Thử nghiệm chức năng, không thay thế phép đo busbw, không chứng minh 8 rail đều tải tối đa. Giới hạn 420 giây cho torchrun và 1.800 giây cho Pod. Pod test tạm được dọn khi kết thúc, không xóa Pod trước đó. Nếu phiên headnode bị kill, kiểm tra kubectl -n runai-test-project get pods -l b300-nccl-check trước khi chạy lại. Một số phiên bản image hoặc thiết lập Kubernetes có thể cần quyền memlock thích hợp. Không bật privileged để khắc phục.

    ls -td fleet-* nccl-*
    grep -EH 'PASS|FAILED|DỪNG|BLOCK' fleet-*/fleet.log nccl-*/test.log
    grep -EH 'NET/IB|GDRDMA|COUNTER_DELTA|ALLREDUCE_OK' nccl-*/node-*.log | tail -60

Tìm GDRDMA trên các đường truyền thực trong log NCCL. COUNTER_DELTA là chênh lệch bộ đếm thô cho mỗi HCA. NA nghĩa là counter không đọc được, cần đối chiếu UFM hoặc counter trên host. Counter bằng 0 cần kiểm tra thêm trước khi kết luận chạy đủ 8 rail. Nếu VF chưa ACTIVE, đối chiếu SM virtualization, P_Key, LID, GUID, IB SR-IOV CNI và mạng trên UFM. Không mặc định thay MTU. Nếu thiếu VF xem kubectl -n network-operator get sriovnetworknodestates và log sriov-network-config-daemon trên node đó.

## Dùng với Run:ai Training

Sau khi test trả tài nguyên, dùng Run:ai CLI đã login đúng cluster. Xác nhận tên project trong UI, ví dụ test-project tương ứng runai-test-project. Có thể đặt RUNAI_NODE_POOL trỏ đến node pool B300 của Run:ai nếu đã có. Script kiểm tra CLI và 8 NAD đúng namespace. Chỉ submit một Training Job khi gọi lệnh dưới đây.

    export RUNAI_PROJECT=test-project
    bash runai-submit.sh

Job một node in RUNAI_VF_OK nếu thấy 8 GPU, 8 VF Active và địa chỉ IP. Xem Workloads trong UI và log của job. Gửi workload một node của anh bằng cách đặt B300_IMAGE và truyền lệnh sau tên script. Với workload phân tán, áp cấu hình dưới đây cho mỗi worker dùng GPU. Không cấp tài nguyên này cho launcher CPU. Training Job một node và Pod NCCL hai node là hai bài kiểm tra độc lập.

- Project namespace runai-test-project
- GPU nguyên 8 mỗi worker
- Extended resources nvidia.com/sriovib_resource_a đến nvidia.com/sriovib_resource_h, mỗi loại 1
- Pod annotation k8s.v1.cni.cncf.io/networks
- Giá trị b300-ib-a@raila,b300-ib-b@railb,b300-ib-c@railc,b300-ib-d@raild,b300-ib-e@raile,b300-ib-f@railf,b300-ib-g@railg,b300-ib-h@railh

Nếu dùng UI, cần các trường tương ứng trên Pod template hoặc dùng CLI khi UI không hỗ trợ. Các tên NAD chỉ có trong runai-test-project. Project khác cần NAD hợp lệ trong namespace tương ứng. Không tạo thêm Network Operator. Trước khi ghép H200, duy trì node pool và selector riêng.

## Đối chiếu NVIDIA

- [Ví dụ NVIDIA NCCL cho BCM và Run:ai](https://run-ai-docs.nvidia.com/self-hosted/getting-started/installation/bcm-install/validation-tests)
- [Run:ai Scheduler](https://run-ai-docs.nvidia.com/self-hosted/platform-management/runai-scheduler/scheduling/default-scheduler)
- [Run:ai CLI Training](https://run-ai-docs.nvidia.com/self-hosted/reference/cli/runai/runai_training_submit)
- [BCM và Network Operator](https://docs.nvidia.com/dgx-superpod/dgx-explained/network-operator/latest/network-operator-installation.html)
- [NCCL environment](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html)
