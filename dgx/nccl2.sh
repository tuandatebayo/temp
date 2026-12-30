#!/bin/bash
# NCCL 2 may DGX (16 GPU) qua Slurm. Chay tren BCM headnode: bash nccl2.sh
# Doi may: bash nccl2.sh <may1>,<may2>
NODES=${1:-hl3-dgx-b300-02c,hl3-dgx-b300-02d}
LOG=nccl2-$(date +%m%d-%H%M).log
unset NCCL_IB_HCA
srun -N2 -w "$NODES" \
  --ntasks-per-node=1 --cpus-per-task=64 --cpu-bind=none \
  --export="ALL,UCX_NET_DEVICES=bond0,OMPI_MCA_pml=ucx,HCOLL_ENABLE_MCAST_ALL=0,OMPI_MCA_coll=^hcoll,NCCL_SOCKET_IFNAME=bond0,UCX_TLS=tcp,MELLANOX_VISIBLE_DEVICES=all,OMPI_MCA_coll_hcoll_enable=0,OMPI_MCA_coll_ucc_enable=0,PMIX_MCA_gds=hash,NCCL_DEBUG=INFO,NCCL_IB_DISABLE=0" \
  --exclusive --gpus-per-node=8 --mpi=pmix \
  --container-name=nccl-test \
  --container-image="docker://brightcomputing/nccl-test:25.02-py3-x86" \
  all_reduce_perf_mpi -b 1G -e 16G -f 2 -g 8 > "$LOG" 2>&1
echo "Ma ket thuc: $?   Log: $LOG"
echo "--- May: $NODES"
grep -m2 "NET/IB" "$LOG" || echo "KHONG thay NET/IB"
grep -E "^ *[0-9]+ +[0-9]+ +float|Avg bus|Out of bounds" "$LOG" || tail -15 "$LOG"
