#!/bin/bash
# Repack boot_b with the current kernel and the freshly built initramfs.
# Verifies the kernel is byte-identical before writing, and keeps a copy of
# the image it replaced.
set -e
RD=/boot/initrd.img-$(uname -r)
W=/tmp/repack
rm -rf $W && mkdir -p $W

dd if=/dev/disk/by-partlabel/boot_b of=$W/old.img bs=1M status=none
unpack_bootimg --boot_img $W/old.img --out $W/old >/dev/null
cp $W/old/kernel $W/kernel

mkbootimg --kernel $W/kernel --ramdisk $RD \
    --base 0x0 --kernel_offset 0x8000 --ramdisk_offset 0x1000000 \
    --tags_offset 0x100 --pagesize 4096 --header_version 0 \
    --cmdline 'root=UUID=ce6d37fd-7eb7-4380-a1db-2e4b83fee0fa slot_suffix=_b ' \
    -o $W/new.img

unpack_bootimg --boot_img $W/new.img --out $W/new >/dev/null
a=$(md5sum $W/old/kernel | cut -d' ' -f1)
b=$(md5sum $W/new/kernel | cut -d' ' -f1)
[ "$a" = "$b" ] || { echo "kernel changed, aborting"; exit 1; }

# the ramdisk really carries the new driver
mkdir -p $W/rd && (cd $W/rd && zcat $W/new/ramdisk | cpio -idm --quiet 2>/dev/null)
ko=$W/rd/usr/lib/modules/$(uname -r)/kernel/drivers/bus/mhi/host/mhi_pci_generic.ko
[ -f "$ko" ] || { echo "module missing from ramdisk"; exit 1; }
strings "$ko" | grep -q IP_HW0_RSC || { echo "ramdisk has old driver"; exit 1; }
strings -n 3 "$ko" | grep -qw EFS || { echo "ramdisk driver lacks EFS"; exit 1; }

sz=$(stat -c%s $W/new.img)
part=$(blockdev --getsize64 /dev/disk/by-partlabel/boot_b)
[ "$sz" -le "$part" ] || { echo "image larger than partition"; exit 1; }

cp $W/old.img /root/boot_b.prev.img
dd if=$W/new.img of=/dev/disk/by-partlabel/boot_b bs=1M conv=fsync status=none
sync
echo "written: kernel md5 $a, image $sz bytes, partition $part"
head -c "$sz" /dev/disk/by-partlabel/boot_b | md5sum
md5sum $W/new.img
