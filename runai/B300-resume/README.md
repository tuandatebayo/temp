# B300 • Resume

Đặt gói trong /root/temp/runai, giải nén rồi vào B300-resume. Không chạy đồng thời với phiên bản cũ. Dành 6 node B300 cho bảo trì, giữ Slurm ngoài lịch cấp job. Operator có thể drain và reboot từng node, làm gián đoạn dịch vụ một replica hoặc mất dữ liệu emptyDir.

    sha256sum -c SHA256SUMS && python3 fleet.py fast --maintenance

Kiểm tra lại 02g, cấu hình tuần tự 02h, 02a, 02c, 02d, 02f. Chờ đủ 6 node rồi test NCCL qua runai-scheduler, namespace runai-test-project, lần lượt gh, ac, df. Chỉ gắn nhãn node chưa kích hoạt. Không sửa firmware, dừng Slurm, gỡ nhãn hoặc ép drain. Bỏ qua đúng slurmstepd infinity, kiểm tra squeue và PID của các step khác. Không có squeue thì nạp module Slurm trên headnode. Script kiểm tra allocation nhưng không khóa lịch cấp job. Nếu phát hiện job hoặc PDB đang chặn, xử lý rồi chạy lại cùng lệnh.

    python3 fleet.py status
    python3 fleet.py rollout --maintenance
    python3 test.py all

Hai lệnh cuối là lựa chọn tách riêng rollout và test. Chạy test theo cặp bằng gh, ac hoặc df thay cho all. Dùng 16 GPU mỗi lượt. Kiểm tra image cache trước rồi dùng IfNotPresent với nvcr.io/nvidia/pytorch:26.04-py3. Có thể export B300_IMAGE thành tên image trong mirror. Cần quyền tạo, exec và xóa Pod, quota project đủ 16 GPU và kết nối eth0 cho rendezvous. Nếu site yêu cầu queue cụ thể, đặt RUNAI_QUEUE theo tên queue thực tế. Pod tạm được dọn sau test. Xem fleet-*/fleet.log và nccl-*/test.log, node-0.log, node-1.log. PASS cho biết 16 rank trả đúng qua NCCL NET=IB. Cần đọc thêm GDRDMA và counter từng rail. Lỗi test không thay đổi cấu hình VF.

Bài test dùng Kubernetes Pod với Run:ai Scheduler. Để tạo thêm Training Job 1 node từ CLI, dùng tài khoản đã login, đặt RUNAI_PROJECT thành tên project thật của namespace runai-test-project, chạy bash runai-submit.sh. Lệnh này kiểm tra 8 GPU, 8 VF rồi in RUNAI_VF_OK. Không tự gửi Training Job thứ hai trong fast.
