// SPDX-License-Identifier: GPL-2.0
/*
 * mhi_raw_probe - tiny MHI client that just claims channels and dumps whatever
 * the modem sends on them.  Written to answer one question: does the SDX55M
 * AMSS talk on the EFS/DIAG channels, or is it silently stuck?
 *
 * Built out of tree against out/m1 so it can be insmod'ed into the running
 * kernel without reflashing boot.
 */

#include <linux/debugfs.h>
#include <linux/dma-direction.h>
#include <linux/err.h>
#include <linux/kernel.h>
#include <linux/mhi.h>
#include <linux/mod_devicetable.h>
#include <linux/module.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/vmalloc.h>

#define MHI_RAW_MAX_CHANS	8
#define MHI_RAW_RX_DEPTH	16
#define MHI_RAW_DUMP_LEN	1024
#define MHI_RAW_RING_SIZE	(4 * 1024 * 1024)

struct mhi_raw_dev {
	struct mhi_device *mhi_dev;
	struct dentry *dbg;
	struct dentry *dbg_stream;
	void *ul_buf;
	size_t ul_len;
	size_t buf_len;
	unsigned int rx_count;
	/* RX ring: the DIAG stream does not fit in a printk line, so hand it to
	 * userspace verbatim instead of formatting it into dmesg. */
	u8 *ring;
	size_t ring_size;
	size_t head;
	size_t tail;
	spinlock_t lock;
};

static char mhi_raw_chans[128] = "EFS,DIAG";
module_param_string(chans, mhi_raw_chans, sizeof(mhi_raw_chans), 0444);
MODULE_PARM_DESC(chans, "Comma separated MHI channel names to claim");

/*
 * M363: Android's mhi_uci caps its buffers at the per-channel MTU (0x1000 for
 * QMI0/QMI1) while the controller MRU here is 32768.  A TRE larger than the
 * channel's own MTU is silently dropped by the modem, which looks exactly like
 * "the channel starts but never receives anything".  Allow an override.
 */
static unsigned int bufsize;
module_param(bufsize, uint, 0644);
MODULE_PARM_DESC(bufsize, "RX buffer size override (0 = controller MRU)");

static struct dentry *mhi_raw_root;

static bool mhi_raw_wanted(const char *name)
{
	char list[sizeof(mhi_raw_chans)];
	char *p, *tok;

	strscpy(list, mhi_raw_chans, sizeof(list));

	for (tok = list; tok && *tok; tok = p) {
		p = strchr(tok, ',');
		if (p)
			*p++ = '\0';
		if (!strcmp(tok, name))
			return true;
	}

	return false;
}

static void mhi_raw_ring_push(struct mhi_raw_dev *rd, const void *data, size_t len)
{
	unsigned long flags;
	size_t space, first;

	if (!rd->ring)
		return;

	spin_lock_irqsave(&rd->lock, flags);
	space = rd->ring_size - (rd->head - rd->tail);
	if (len > space)
		len = space;		/* drop the overflow, never wrap the reader */
	first = min(len, rd->ring_size - (rd->head % rd->ring_size));
	memcpy(rd->ring + (rd->head % rd->ring_size), data, first);
	if (len > first)
		memcpy(rd->ring, (const u8 *)data + first, len - first);
	rd->head += len;
	spin_unlock_irqrestore(&rd->lock, flags);
}

static ssize_t mhi_raw_read_stream(struct file *f, char __user *ubuf,
				   size_t len, loff_t *ppos)
{
	struct mhi_raw_dev *rd = f->private_data;
	unsigned long flags;
	size_t n, first;
	u8 *tmp;
	int ret = 0;

	if (!len)
		return 0;

	/*
	 * copy_to_user() may fault, and the ring is protected by a spinlock, so
	 * the copy has to go through a bounce buffer: doing it under the lock
	 * fails with -EFAULT whenever the userspace page is not resident yet.
	 */
	tmp = kmalloc(len, GFP_KERNEL);
	if (!tmp)
		return -ENOMEM;

	spin_lock_irqsave(&rd->lock, flags);
	n = min(rd->head - rd->tail, len);
	if (n) {
		first = min(n, rd->ring_size - (rd->tail % rd->ring_size));
		memcpy(tmp, rd->ring + (rd->tail % rd->ring_size), first);
		if (n > first)
			memcpy(tmp + first, rd->ring, n - first);
		rd->tail += n;
	}
	spin_unlock_irqrestore(&rd->lock, flags);

	if (n && copy_to_user(ubuf, tmp, n))
		ret = -EFAULT;

	kfree(tmp);

	return ret ? ret : (ssize_t)n;
}

static void mhi_raw_dl_cb(struct mhi_device *mhi_dev, struct mhi_result *res)
{
	struct mhi_raw_dev *rd = dev_get_drvdata(&mhi_dev->dev);
	int ret;

	if (!rd)
		return;

	if (res->transaction_status == -ENOTCONN) {
		devm_kfree(&mhi_dev->dev, res->buf_addr);
		return;
	}

	if (res->transaction_status) {
		dev_warn(&mhi_dev->dev, "RX error %d\n", res->transaction_status);
		goto recycle;
	}

	rd->rx_count++;

	mhi_raw_ring_push(rd, res->buf_addr, res->bytes_xferd);

	/*
	 * Small packets are the control replies (VERNO, MSG_CFG, LOG_CONFIG) and
	 * are worth seeing inline. Anything bigger is the log stream, which is
	 * read through <chan>_stream instead: a printk line cannot hold it.
	 */
	if (res->bytes_xferd <= 64)
		dev_info(&mhi_dev->dev,
			 "RX #%u %zu bytes: %*ph\n", rd->rx_count,
			 res->bytes_xferd, (int)res->bytes_xferd, res->buf_addr);

recycle:
	ret = mhi_queue_buf(mhi_dev, DMA_FROM_DEVICE, res->buf_addr,
			    rd->buf_len, MHI_EOT);
	if (ret)
		dev_err(&mhi_dev->dev, "failed to recycle RX buffer: %d\n", ret);
}

static void mhi_raw_ul_cb(struct mhi_device *mhi_dev, struct mhi_result *res)
{
	if (res->transaction_status)
		dev_warn(&mhi_dev->dev, "TX error %d\n", res->transaction_status);
}

static ssize_t mhi_raw_send_write(struct file *f, const char __user *ubuf,
				  size_t len, loff_t *ppos)
{
	struct mhi_raw_dev *rd = f->private_data;
	struct mhi_device *mhi_dev = rd->mhi_dev;
	int ret;

	if (!len || len > mhi_dev->mhi_cntrl->buffer_len)
		return -EINVAL;

	if (!rd->ul_buf) {
		rd->ul_buf = kmalloc(mhi_dev->mhi_cntrl->buffer_len, GFP_KERNEL);
		if (!rd->ul_buf)
			return -ENOMEM;
	}

	if (copy_from_user(rd->ul_buf, ubuf, len))
		return -EFAULT;

	ret = mhi_queue_buf(mhi_dev, DMA_TO_DEVICE, rd->ul_buf, len, MHI_EOT);
	if (ret)
		return ret;

	dev_info(&mhi_dev->dev, "TX %zu bytes: %*ph\n", len,
		 (int)min_t(size_t, len, MHI_RAW_DUMP_LEN), rd->ul_buf);

	return len;
}

static const struct file_operations mhi_raw_send_fops = {
	.owner = THIS_MODULE,
	.open = simple_open,
	.write = mhi_raw_send_write,
};

static const struct file_operations mhi_raw_stream_fops = {
	.owner = THIS_MODULE,
	.open = simple_open,
	.read = mhi_raw_read_stream,
};

static int mhi_raw_probe(struct mhi_device *mhi_dev, const struct mhi_device_id *id)
{
	struct mhi_raw_dev *rd;
	int ret, i;

	if (!mhi_raw_wanted(id->chan))
		return -ENODEV;

	rd = devm_kzalloc(&mhi_dev->dev, sizeof(*rd), GFP_KERNEL);
	if (!rd)
		return -ENOMEM;

	rd->mhi_dev = mhi_dev;
	dev_set_drvdata(&mhi_dev->dev, rd);
	spin_lock_init(&rd->lock);

	rd->ring_size = MHI_RAW_RING_SIZE;
	if (bufsize)
		rd->buf_len = bufsize;
	else if (!strncmp(id->chan, "QMI", 3))
		rd->buf_len = 0x1000;	/* what mhi_uci uses for QMI0/QMI1 */
	else
		rd->buf_len = mhi_dev->mhi_cntrl->buffer_len;
	rd->ring = vmalloc(rd->ring_size);
	if (!rd->ring) {
		rd->ring_size = 0;
		dev_warn(&mhi_dev->dev, "no RX ring, falling back to dmesg only\n");
	}

	ret = mhi_prepare_for_transfer(mhi_dev);
	if (ret) {
		dev_err(&mhi_dev->dev, "prepare_for_transfer failed: %d\n", ret);
		return ret;
	}

	dev_info(&mhi_dev->dev, "claimed chan %s (ul %s dl %s, buffer_len %zu)\n",
		 id->chan,
		 mhi_dev->ul_chan ? "yes" : "no",
		 mhi_dev->dl_chan ? "yes" : "no",
		 rd->buf_len);

	if (mhi_dev->dl_chan) {
		i = mhi_get_free_desc_count(mhi_dev, DMA_FROM_DEVICE);
		dev_info(&mhi_dev->dev, "queueing %d RX buffers\n", i);
		for (; i > 0; i--) {
			void *buf = devm_kmalloc(&mhi_dev->dev,
						 rd->buf_len, GFP_KERNEL);

			if (!buf)
				break;

			ret = mhi_queue_buf(mhi_dev, DMA_FROM_DEVICE, buf,
					    rd->buf_len, MHI_EOT);
			if (ret) {
				dev_err(&mhi_dev->dev, "queue RX failed: %d\n", ret);
				break;
			}
		}
	}

	rd->dbg = debugfs_create_file(id->chan, 0200, mhi_raw_root, rd,
				      &mhi_raw_send_fops);
	if (rd->ring) {
		char name[32];

		snprintf(name, sizeof(name), "%s_stream", id->chan);
		rd->dbg_stream = debugfs_create_file(name, 0400, mhi_raw_root, rd,
						     &mhi_raw_stream_fops);
	}

	return 0;
}

static void mhi_raw_remove(struct mhi_device *mhi_dev)
{
	struct mhi_raw_dev *rd = dev_get_drvdata(&mhi_dev->dev);

	/*
	 * Both nodes have to go: the ring and rd itself are freed below, so an
	 * <chan>_stream left behind would keep handing userspace freed pages.
	 * q10 saw exactly that -- after the modem died, a reader on the stale
	 * node got 1.9 GB of kernel text and pipe buffers out of the leaked
	 * dentry (M237 hit the same thing as an oops).
	 */
	debugfs_remove(rd->dbg_stream);
	debugfs_remove(rd->dbg);
	kfree(rd->ul_buf);
	vfree(rd->ring);
	mhi_unprepare_from_transfer(mhi_dev);
	dev_info(&mhi_dev->dev, "released chan %s after %u RX packets\n",
		 mhi_dev->name, rd->rx_count);
}

static const struct mhi_device_id mhi_raw_id_table[] = {
	{ .chan = "EFS" },
	{ .chan = "DIAG" },
	{ .chan = "QDSS" },
	{ .chan = "QMI0" },
	{ .chan = "QMI1" },
	{ .chan = "IP_CTRL" },
	{ .chan = "TF" },
	{ .chan = "DCI" },
	{ .chan = "DUN" },
	{ .chan = "LOOPBACK" },
	{ .chan = "RMNET_CTL" },
	{ .chan = "IP_HW_QDSS" },
	{ .chan = "IP_HW0_RSC" },
	{ }
};
MODULE_DEVICE_TABLE(mhi, mhi_raw_id_table);

static struct mhi_driver mhi_raw_driver = {
	.id_table = mhi_raw_id_table,
	.probe = mhi_raw_probe,
	.remove = mhi_raw_remove,
	.dl_xfer_cb = mhi_raw_dl_cb,
	.ul_xfer_cb = mhi_raw_ul_cb,
	.driver = {
		.name = "mhi_raw_probe",
		.owner = THIS_MODULE,
	},
};

static int __init mhi_raw_init(void)
{
	mhi_raw_root = debugfs_create_dir("mhi_raw", NULL);
	return mhi_driver_register(&mhi_raw_driver);
}

static void __exit mhi_raw_exit(void)
{
	mhi_driver_unregister(&mhi_raw_driver);
	debugfs_remove_recursive(mhi_raw_root);
}

module_init(mhi_raw_init);
module_exit(mhi_raw_exit);

MODULE_LICENSE("GPL v2");
MODULE_DESCRIPTION("Dump MHI channel traffic for modem bring-up");
