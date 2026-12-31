#!/usr/bin/env bash
# v5.1 | Node 06 only. Accept idle/resync for both non-degraded OS RAID1 arrays. Run with bash as root. No automatic reboot, no NVSM suppression.
# check -> stage -> test -> manual reboot via OS -> verify -> primary -> verify
# Keep 0006 first. Use BMC to choose 0006 if the one-shot test stalls.
# The extra GRUB menu pins the known-good kernel. Retain that kernel/initrd.
set -Eeuo pipefail
export LC_ALL=C PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
fail(){ echo "STOP: $*" >&2; exit 1; }
mode=${1:-check}
case "$mode" in check|stage|test|verify|primary) ;; *) fail "check | stage | test | verify | primary";; esac
[[ $EUID == 0 && -d /sys/firmware/efi/efivars ]] || fail "Need UEFI and root"
exec 9>/run/dgx06-efi.lock
flock -n 9 || fail "Another run is active"
A=c77d588c-7cc5-4bac-881b-9fdf4dca7e3d
B=b1e58b85-575c-41d9-983f-2ad949db389c
esp=c12a7328-f81f-11d2-ba4b-00a0c93ec93b
basic=ebd0a0a2-b9e5-4433-87c0-68b6b72699c7
label=DGX06-ESP2
efi=/boot/efi
old=$efi/EFI/DGX-LOCAL-c77d588c/grubx64.efi
k=6.8.0-149-generic
a=$(readlink -e /dev/disk/by-partuuid/"$A") || fail "Primary PARTUUID mismatch"
b=$(readlink -e /dev/disk/by-partuuid/"$B") || fail "Secondary PARTUUID mismatch"
[[ $a =~ ^/dev/nvme[0-9]+n[0-9]+p1$ && $b =~ ^/dev/nvme[0-9]+n[0-9]+p1$ && $a != "$b" ]] || fail "Unexpected disks"
da=${a%p1}; db=${b%p1}
for p in "$a" "$b"; do
  [[ $(blkid -p -s TYPE -o value "$p") == vfat && $(blockdev --getsize64 "$p") == 104857600 ]] || fail "Unexpected FAT or size $p"
done
[[ $(readlink -e "$(findmnt -nro SOURCE -M "$efi")") == "$a" && -s $old ]] || fail "Check mounted primary and DGX-LOCAL"
[[ $(lsblk -ndo PARTTYPE "$a") == "$esp" ]] || fail "Primary GPT type"
type=$(lsblk -ndo PARTTYPE "$b")
[[ $type == "$basic" || $type == "$esp" ]] || fail "Secondary GPT type"
fw=$(efibootmgr -v)
cur=$(awk '/^BootCurrent:/{print $2}' <<< "$fw")
order=$(awk '/^BootOrder:/{print $2}' <<< "$fw")
grep -iF "Boot0006* DGX-LOCAL-c77d588c" <<< "$fw" | grep -iF "$A" >/dev/null || fail "Verify original Boot0006"
[[ ${order%%,*} == 0006 ]] || fail "Expected 0006 first"
echo "Primary $a | secondary $b ($type) | BootCurrent $cur | order $order"
echo "Only the two OS RAID1 arrays gate operations."
if [[ $mode == verify ]]; then
  efibootmgr; cat /proc/cmdline
  echo "Active ESP1 $a, candidate ESP2 $b"
  nvsm show "/systems/localhost/storage/volumes/${a##*/}" || true
  nvsm show "/systems/localhost/storage/volumes/${b##*/}" || true
  nvsm show alerts
  nvsm show /systems/localhost/storage/policy
  exit 0
fi
raid_guard(){
local mp md sys n degraded action
for mp in / /boot; do
  md=$(basename "$(readlink -e "$(findmnt -nro SOURCE -M "$mp")")")
  sys=/sys/block/$md
  n=3; if [[ $mp == /boot ]]; then n=2; fi
  [[ $(cat "$sys/md/level") == raid1 && $(cat "$sys/md/raid_disks") == 2 &&
    -e $sys/slaves/${da##*/}p$n && -e $sys/slaves/${db##*/}p$n ]] || fail "RAID membership $mp"
  degraded=$(cat "$sys/md/degraded")
  action=$(cat "$sys/md/sync_action")
  echo "$mp ($md) degraded=$degraded sync_action=$action"
  [[ $degraded == 0 ]] || fail "Degraded OS RAID on $mp"
  case "$action" in
    idle) ;;
    resync) echo "Resync allowed. Reboot may interrupt synchronization." ;;
    *) fail "Unexpected OS RAID action $action on $mp" ;;
  esac
done
}
raid_guard
[[ $(uname -r) == "$k" && -s /boot/vmlinuz-$k && -s /boot/initrd.img-$k ]] || fail "Kernel/initrd changed"
mokutil --sb-state | grep -F 'SecureBoot disabled' || fail "Secure Boot changed"
r=$(grub-probe --target=fs_uuid /)
u=$(grub-probe --target=fs_uuid /boot)
[[ $r =~ ^[[:xdigit:]-]{36}$ && $u =~ ^[[:xdigit:]-]{36}$ && $u != "$r" ]] || fail "UUIDs"
args="root=UUID=$r ro iommu=pt biosdevname=0 rd.driver.blacklist=nouveau modprobe.blacklist=nouveau console=tty0"
[[ $(cat /proc/cmdline) == "BOOT_IMAGE=/vmlinuz-$k $args" || $(cat /proc/cmdline) == "$args" ]] || fail "Review /proc/cmdline before continuing"
[[ $fw != *BootNext:* ]] || fail "Existing BootNext; don't override"
[[ -z $(lsblk -ndo MOUNTPOINTS "$b" | tr -d '[:space:]') ]] || fail "Secondary already mounted"
tmp=$(mktemp -d)
mnt=$tmp/mnt; mkdir "$mnt"
cleanup(){
  if mountpoint -q "$mnt"; then umount "$mnt" || { echo "Check $mnt"; return; }; fi
  rm -rf -- "$tmp"
}
trap cleanup EXIT
trap 'echo "Error line $LINENO. Keep Boot0006. Inspect logs before retry." >&2' ERR
src=$tmp/files
mkdir -p "$src"
cp -L /usr/lib/shim/shimx64.efi.signed "$src/shimx64.efi"
cp -L /usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed "$src/grubx64.efi"
cp -L /usr/lib/shim/mmx64.efi "$src/mmx64.efi"
for f in "$src"/*.efi; do grub-file --is-x86_64-efi "$f"; done
cat > "$src/grub.cfg" <<EOF
set timeout=5
set default=0
menuentry 'DGX06 Ubuntu local $k' {
    insmod part_gpt
    insmod diskfilter
    insmod mdraid1x
    insmod ext2
    search --no-floppy --fs-uuid --set=root $u
    linux /vmlinuz-$k $args
    initrd /initrd.img-$k
}
EOF
grub-script-check "$src/grub.cfg"
fsck.fat -n "$b" || fail "Secondary FAT check"
mount -t vfat -o ro,nosuid,nodev,noexec "$b" "$mnt"
entry=$(awk -v id="$B" -v name="$label" 'index($0,name)&&index(tolower($0),id)&&index(tolower($0),"shimx64.efi")&&/^Boot....[*]/{print substr($1,5,4)}' <<< "$fw")
checkfiles(){
  local f
  for f in "$src"/*; do cmp "$f" "$1/EFI/ubuntu/${f##*/}"; done
}
space(){ [[ $(df -B1 --output=avail "$1" | tail -1) -gt 16777216 ]] || fail "Free space"; }
addfiles(){
  local target=$1
  space "$target"
  [[ ! -e $target/EFI/ubuntu && ! -e $target/EFI/DGX06.NEW ]] || fail "Existing ubuntu or partial files; inspect first"
  mkdir -p "$target/EFI/DGX06.NEW"
  cp "$src"/* "$target/EFI/DGX06.NEW/"
  sync -f "$target"
  mv -T "$target/EFI/DGX06.NEW" "$target/EFI/ubuntu"
  sync -f "$target"
  checkfiles "$target"
}
backup(){
  dest=$(mktemp -d /root/dgx06-efi.XXXXXXXX)
  echo "Backup $dest"
  printf '%s\n' "$fw" > "$dest/efibootmgr.txt"
  sgdisk --backup="$dest/secondary.gpt" "$db"
  [[ -s $dest/secondary.gpt ]] || fail "Missing GPT backup"
  tar -C "$efi" -cf "$dest/primary.tar" .
  tar -C "$mnt" -cf "$dest/secondary.tar" .
  sha256sum "$old" > "$dest/original.sha256"
  sync -f "$dest"
}
case "$mode" in
check|stage)
  [[ $cur == 0006 && $type == "$basic" && $fw != *"$label"* ]] || fail "Stage already attempted or different boot"
  contents=$(ls -A "$mnt")
  [[ -z $contents ]] || fail "Secondary not empty"
  space "$mnt"
  report=$(sgdisk -v "$db" 2>&1)
  echo "$report"
  [[ $report == *"No problems found"* && $report != *"Warning!"* ]] || fail "Check GPT"
  if [[ $mode == check ]]; then echo "Preflight OK. No disk changes."; exit 0; fi
  backup
  umount "$mnt"
  raid_guard
  mount -t vfat -o rw,nosuid,nodev,noexec "$b" "$mnt"
  addfiles "$mnt"
  umount "$mnt"
  fsck.fat -n "$b"
  raid_guard
  sgdisk --typecode=1:EF00 "$db"
  info=$(sgdisk -i 1 "$db")
  echo "$info"
  [[ ${info,,} == *"$esp"* && ${info,,} == *"$B"* ]] || fail "GPT verification failed"
  efibootmgr -C -d "$db" -p 1 -L "$label" -l '\EFI\ubuntu\shimx64.efi'
  efibootmgr -v
  efibootmgr -v | grep -iF "$B" | grep -iF "$label" | grep -iF 'EFI\ubuntu\shimx64.efi' >/dev/null || fail "Inspect newly created entry"
  [[ $(efibootmgr | awk '/^BootOrder:/{print $2}') == "$order" ]] || fail "Order changed"
  echo "Staged only. Run test separately with BMC console ready."
  ;;
test|primary)
  [[ $entry =~ ^[[:xdigit:]]{4}$ ]] || fail "Cannot identify unique active ESP2 entry"
  checkfiles "$mnt"
  info=$(sgdisk -i 1 "$db")
  [[ ${info,,} == *"$esp"* && ${info,,} == *"$B"* ]] || fail "Verify second ESP"
  if [[ $mode == test ]]; then
    [[ $cur == 0006 ]] || fail "Expected original boot"
    efibootmgr -n "$entry"
    next=$(efibootmgr | awk '/^BootNext:/{print $2}')
    [[ $next == "$entry" ]] || fail "Inspect BootNext before reboot"
    echo "One-shot BootNext=$entry. Reboot manually. Cancel before reboot with efibootmgr -N."
  else
    [[ $cur == "$entry" && $type == "$esp" ]] || fail "Must boot successfully from ESP2 first"
    nvsm show "/systems/localhost/storage/volumes/${b##*/}" > "$tmp/state"
    cat "$tmp/state"
    grep -Ei 'VolumeType *= *EFI system partition' "$tmp/state" >/dev/null && grep -E 'Status_Health *= *OK' "$tmp/state" >/dev/null || fail "No healthy EFI reported for secondary"
    [[ ! -e $efi/EFI/ubuntu ]] || fail "Primary ubuntu directory exists"
    backup
    raid_guard
    addfiles "$efi"
    sha256sum -c "$dest/original.sha256"
    echo "Added EFI/ubuntu to primary. Boot0006 retained. Run verify after two polling cycles."
  fi
  ;;
esac
