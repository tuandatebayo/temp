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
before=$(efibootmgr)
order=$(awk '/^BootOrder:/ {print $2}' <<< "$before")
[[ $order =~ ^[A-Fa-f0-9]{4}(,[A-Fa-f0-9]{4})*$ ]] || die "Check BootOrder"
if [[ $before == *BootNext:* ]]; then echo "WARNING: BootNext overrides BootOrder for one boot"; fi
k=$(uname -r)
echo "Old BootOrder=$order  ESP=$esp  Kernel=$k"
label=DGX-LOCAL
loader='\EFI\DGX-LOCAL\grubx64.efi'
dir=/boot/efi/EFI/DGX-LOCAL
out=$dir/grubx64.efi
lookup() {
    local listing line number key
    listing=$(efibootmgr -v)
    id=''
    active=''
    named=0
    while IFS= read -r line; do
        [[ $line =~ ^Boot([[:xdigit:]]{4})([*]?)[[:space:]]+ ]] || continue
        number=${BASH_REMATCH[1]}
        key=${BASH_REMATCH[2]}
        [[ $line =~ [[:space:]]DGX-LOCAL([[:space:]]|$) ]] && named=1
        [[ ${line,,} == *"${guid,,}"* && ${line,,} == *"${loader,,}"* ]] || continue
        if [[ -z $id || $number == "${order%%,*}" ]]; then
            id=$number
            active=$key
        fi
    done <<< "$listing"
}
lookup
if [[ -z $id ]]; then
    # A previous installation may have left an opaque firmware entry.
    alt="DGX-LOCAL-${guid:0:8}"
    if [[ $named == 1 || $before == *"$alt"* ]]; then
        label=$alt
        loader="\\EFI\\$label\\grubx64.efi"
        dir=/boot/efi/EFI/$label
        out=$dir/grubx64.efi
        echo "Preserving previous entries. Target $label on $esp ($guid)"
        lookup
        if [[ -z $id && $before == *"$label"* ]]; then
            die "Existing $label cannot be verified. Inspect efibootmgr -v."
        fi
    fi
fi
if [[ -s $out ]]; then
    grub-file --is-x86_64-efi "$out" || die "Invalid existing EFI loader"
    echo "Reusing $out"
else
    [[ ! -e $out ]] || die "Unregistered EFI file exists. Inspect $out first."
r=$(grub-probe --target=fs_uuid /)
b=$(grub-probe --target=fs_uuid /boot)
[[ -n $r && -n $b && $r != "$b" ]] || die "Check UUIDs"
[[ -s /boot/vmlinuz-$k && -s /boot/initrd.img-$k ]] || die "Missing local kernel/initrd $k"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
lsinitramfs "/boot/initrd.img-$k" > "$tmp/list"
for item in '/mdadm$' '/raid1\.ko' '/nvme\.ko'; do
    grep -Eq "$item" "$tmp/list" || die "Check initramfs for $item"
done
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
mkdir -p "$dir"
cp "$tmp/local.efi" "$out.new"
cmp "$tmp/local.efi" "$out.new"
mv -f "$out.new" "$out"
sync
fi
if [[ -z $id ]]; then
    efibootmgr -C -d "$disk" -p "$part" -L "$label" -l "$loader"
    lookup
fi
[[ -n $id ]] || die "Cannot verify EFI entry"
if [[ -z $active ]]; then efibootmgr -b "$id" -a; fi
new=$id
IFS=, read -ra ids <<< "$order"
for old in "${ids[@]}"; do
    if [[ ${old^^} != "${id^^}" ]]; then new+=",$old"; fi
done
if [[ $new != "$order" ]]; then efibootmgr -o "$new"; fi
actual=$(efibootmgr | awk '/^BootOrder:/ {print $2}')
[[ ${actual^^} == "${new^^}" ]] || die "Firmware returned BootOrder=$actual"
echo "SUCCESS: $label Boot$id first. BootOrder=$actual"
