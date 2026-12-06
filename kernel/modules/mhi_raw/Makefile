# mhi_raw: claim MHI channels that have no upstream client (EFS, DIAG) and
# expose their traffic through debugfs, so a userspace daemon can answer the
# modem's remotefs_sahara HELLO.
#
# Build against the running kernel's headers:
#   make -C /lib/modules/$(uname -r)/build M=$PWD modules
obj-m := mhi_raw.o
KDIR ?= /lib/modules/$(shell uname -r)/build
all:
	$(MAKE) -C $(KDIR) M=$(PWD) modules
clean:
	$(MAKE) -C $(KDIR) M=$(PWD) clean
