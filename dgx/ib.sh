#!/bin/bash
# Tat/bat cong InfiniBand cua CHINH may dang chay lenh, dung cho ATP muc 2.1
#   bash ib.sh status        xem 8 cong
#   bash ib.sh down 1        tat 4 cong noi switch 01   (OSFP 1,3,5,7)
#   bash ib.sh down 2        tat 4 cong noi switch 02   (OSFP 2,4,6,8)
#   bash ib.sh up 1 | up 2   bat lai
# Nhan cong theo dia chi PCI (bus trong ten ibp237s0... cua sheet QH-IP), khong theo ten card.
SYS=${SYS:-/sys/bus/pci/devices}; MLX=${MLX:-mlxlink}; WAIT=${WAIT:-15}
S1="ed:1 dc:3 17:5 39:7"
S2="97:2 b9:4 70:6 5f:8"
dir() { echo "$SYS/0000:${1%:*}:00.0"; }
st() { cat "$(dir $1)"/infiniband/*/ports/1/$2 2>/dev/null; }
status() {
  echo "May: $(hostname)"
  for s in 1 2; do v=S$s; for e in ${!v}; do
    d=$(basename "$(ls -d "$(dir $e)"/infiniband/* 2>/dev/null)" 2>/dev/null)
    a=$(st $e state); b=$(st $e phys_state)
    printf "switch 0%s  OSFP%s  %s:00.0  %-8s %s / %s\n" $s ${e#*:} ${e%:*} "${d:-?}" "${a:-KHONG THAY}" "${b:-?}"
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
for e in $L $O; do [ -n "$(st $e state)" ] || { echo "Khong thay cong OSFP${e#*:}, dung lai."; exit 1; }; done
if [ $A = DN ]; then for e in $O; do
  st $e state | grep -q ACTIVE || { echo "Cong OSFP${e#*:} cua switch con lai khong Active, dung lai."; exit 1; }
done; fi
for e in $L; do
  p=0000:${e%:*}:00.0; echo "$1 OSFP${e#*:} ($p)"
  $MLX -d $p --port_state $A >/tmp/ib_${e%:*}.log 2>&1 || { echo "  LOI:"; tail -3 /tmp/ib_${e%:*}.log; }
done
sleep $WAIT; status
