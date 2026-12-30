#!/bin/bash
# Tat/bat cong InfiniBand cua CHINH may dang chay lenh, dung cho ATP muc 2.1
#   bash ib.sh status        xem 8 cong
#   bash ib.sh down 1        tat 4 cong noi switch 01   (OSFP 1,3,5,7)
#   bash ib.sh down 2        tat 4 cong noi switch 02   (OSFP 2,4,6,8)
#   bash ib.sh up 1 | up 2   bat lai
# Ten cong lay theo sheet QH-IP va Port mapping.
SYS=${SYS:-/sys/class/net}; MLX=${MLX:-mlxlink}
S1="ibp237s0 ibp220s0 ibp23s0 ibp57s0"
S2="ibp151s0 ibp185s0 ibp112s0 ibp95s0"
status() {
  echo "May: $(hostname)"
  for s in 1 2; do v=S$s; for n in ${!v}; do
    st=$(cat $SYS/$n/device/infiniband/*/ports/1/state 2>/dev/null)
    ph=$(cat $SYS/$n/device/infiniband/*/ports/1/phys_state 2>/dev/null)
    echo "switch 0$s  $n  ${st:-KHONG THAY}  /  ${ph:-?}"
  done; done
}
case "$1" in
  status) status; exit;;
  up) A=UP;; down) A=DN;;
  *) sed -n 2,6p "$0"; exit 1;;
esac
case "$2" in 1) L=$S1; O=$S2;; 2) L=$S2; O=$S1;; *) echo "Thieu so switch: 1 hoac 2"; exit 1;; esac
case "$(hostname -s)" in *02b|*02e) echo "DGX 02/05 dang co tai that, dung lai."; exit 1;; esac
command -v $MLX >/dev/null || { echo "Khong co lenh mlxlink"; exit 1; }
for n in $L $O; do [ -e $SYS/$n/device ] || { echo "Khong thay cong $n, dung lai."; exit 1; }; done
if [ $A = DN ]; then for n in $O; do
  grep -q ACTIVE $SYS/$n/device/infiniband/*/ports/1/state || { echo "Cong $n cua switch con lai khong Active, dung lai."; exit 1; }
done; fi
for n in $L; do
  p=$(basename "$(readlink -f $SYS/$n/device)")
  echo "$1 $n ($p)"; $MLX -d "$p" --port_state $A >/tmp/ib_$n.log 2>&1 || { echo "  LOI:"; tail -3 /tmp/ib_$n.log; }
done
sleep 10; status
