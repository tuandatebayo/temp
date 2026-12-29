#!/usr/bin/env bash
# DGX B300 Ubuntu, separate RAID1 /boot and /, Secure Boot disabled.
set -Eeuo pipefail
export LC_ALL=C
die() { echo "ERROR: $*" >&2; exit 1; }
trap 'echo "Failed at line $LINENO. Check efibootmgr -v before reboot." >&2' ERR
[[ $EUID == 0 && -d /sys/firmware/efi/efivars ]] || die "Run as root under UEFI"
mokutil --sb-state | grep -F 'SecureBoot disabled' || die "Check Secure Boot"
mountpoint -q /boot && mountpoint -q /boot/efi || die "Missing /boot or ESP"
[[ $(findmnt -no FSTYPE /boot/efi) == vfat ]] || die "Expected FAT ESP"
esp=$(readlink -f "$(findmnt -no SOURCE /boot/efi)")
[[ $esp =~ ^/dev/(nvme[0-9]+n[0-9]+)p([0-9]+)$ ]] || die "Expected NVMe ESP"
disk=/dev/${BASH_REMATCH[1]}
part=${BASH_REMATCH[2]}
guid=$(lsblk -ndo PARTUUID "$esp")
[[ $guid =~ ^[0-9a-fA-F-]{36}$ ]] || die "Missing GPT PARTUUID"
for mp in / /boot; do
    dev=$(readlink -f "$(findmnt -no SOURCE "$mp")")
    [[ $(lsblk -ndo TYPE "$dev") == raid1 ]] || die "$mp is not RAID1"
    lsblk -snro PATH "$dev" | grep -Fx "$disk" >/dev/null || die "ESP disk outside OS RAID"
done
r=$(grub-probe --target=fs_uuid /)
b=$(grub-probe --target=fs_uuid /boot)
k=$(uname -r)
[[ -n $r && -n $b && $r != "$b" ]] || die "Check UUIDs"
[[ -s /boot/vmlinuz-$k && -s /boot/initrd.img-$k ]] || die "Missing local kernel/initrd $k"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
lsinitramfs "/boot/initrd.img-$k" > "$tmp/list"
for item in '/mdadm$' '/raid1\.ko' '/nvme\.ko'; do
    grep -Eq "$item" "$tmp/list" || die "Check initramfs for $item"
done
before=$(efibootmgr)
order=$(awk '/^BootOrder:/ {print $2}' <<< "$before")
[[ $order =~ ^[A-Fa-f0-9]{4}(,[A-Fa-f0-9]{4})*$ ]] || die "Check BootOrder"
[[ $before != *BootNext:* ]] || die "BootNext already set. Check efibootmgr first"
echo "Old BootOrder=$order  ESP=$esp  Kernel=$k"
loader='\EFI\DGX-LOCAL\grubx64.efi'
entry_id() {
    efibootmgr -v | awk '$1 ~ /^Boot[[:xdigit:]][[:xdigit:]][[:xdigit:]][[:xdigit:]][*]?$/ && $2=="DGX-LOCAL" {print substr($1,5,4)}'
}
id=$(entry_id)
verify_entry() {
    [[ $id =~ ^[0-9A-Fa-f]{4}$ ]] || die "Missing or duplicate DGX-LOCAL"
    line=$(efibootmgr -v | grep -F "Boot$id*")
    [[ ${line,,} == *"${guid,,}"* && ${line,,} == *"${loader,,}"* ]] || die "Check entry $id against ESP"
}
if [[ -n $id ]]; then verify_entry; fi
cat > "$tmp/grub.cfg" <<EOF
set default=0
set timeout=5
menuentry "DGX B300 Local Ubuntu $k" {
    search --no-floppy --fs-uuid --set=root $b
    linux /vmlinuz-$k root=UUID=$r ro iommu=pt biosdevname=0 rd.driver.blacklist=nouveau modprobe.blacklist=nouveau console=tty0
    initrd /initrd.img-$k
}
EOF
grub-script-check "$tmp/grub.cfg"
grub-mkstandalone -O x86_64-efi \
    --modules="part_gpt diskfilter mdraid09 mdraid1x ext2 search search_fs_uuid linux normal" \
    -o "$tmp/local.efi" "boot/grub/grub.cfg=$tmp/grub.cfg"
dir=/boot/efi/EFI/DGX-LOCAL
mkdir -p "$dir"
out=$dir/grubx64.efi
if [[ -f $out ]]; then cp "$out" "$tmp/old.efi"; cp "$tmp/old.efi" "$dir/previous.efi"; fi
cp "$tmp/local.efi" "$out.new"
cmp "$tmp/local.efi" "$out.new"
mv -f "$out.new" "$out"
sync
if [[ -z $id ]]; then
    efibootmgr -C -d "$disk" -p "$part" -L DGX-LOCAL -l "$loader"
    id=$(entry_id)
fi
verify_entry
new=$id
IFS=, read -ra ids <<< "$order"
for old in "${ids[@]}"; do
    if [[ ${old^^} != "${id^^}" ]]; then new+=",$old"; fi
done
efibootmgr -o "$new"
actual=$(efibootmgr | awk '/^BootOrder:/ {print $2}')
[[ ${actual^^} == "${new^^}" ]] || die "Firmware returned BootOrder=$actual"
echo "SUCCESS: DGX-LOCAL Boot$id first. BootOrder=$actual"
