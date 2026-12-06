/*
 * qmiq - tiny QMI-over-QRTR client, static, no shared libraries.
 *
 * Why this exists: qmi-probe.py needs python3, which the Linux image has and
 * Android does not. To compare the modem's answers between the two systems we
 * need one binary that runs on both. Everything below is AF_QIPCRTR raw
 * sockets, so a static aarch64 build works unchanged under Android.
 *
 *   qmiq <service> <msgid> [tlvhex] [wait_s]
 *
 *   qmiq 0x02 0x002d              DMS Get Operating Mode
 *   qmiq 0x02 0x0020              DMS Get Capabilities
 *   qmiq 0x02 0x002e 01010000     DMS Set Operating Mode = online
 *
 * Prints every endpoint that announces the service, then every packet the
 * modem sends back within wait_s (default 3), with the TLV list decoded.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <linux/qrtr.h>

#ifndef AF_QIPCRTR
#define AF_QIPCRTR 42
#endif

#define QMI_TYPE_REQUEST 0x00
#define QMI_TYPE_RESPONSE 0x02
#define QMI_TYPE_INDICATION 0x04

static const char *svc_name(unsigned s)
{
	switch (s) {
	case 0x00: return "CTL";
	case 0x01: return "WDS";
	case 0x02: return "DMS";
	case 0x03: return "NAS";
	case 0x05: return "WMS";
	case 0x0a: return "PDC";
	case 0x0b: return "UIM";
	case 0x0e: return "RMTFS";
	case 0x12: return "IMS";       /* IMS settings service */
	case 0x21: return "IMSA";      /* IMS application service */
	case 0x11: return "PDR";
	case 0x15: return "REMOTE_EFS";
	case 0x16: return "RFS";
	default:   return "?";
	}
}

static int send_qrtr(int fd, const void *buf, size_t len, unsigned node,
		     unsigned port)
{
	struct sockaddr_qrtr addr = {
		.sq_family = AF_QIPCRTR,
		.sq_node = node,
		.sq_port = port,
	};
	return (int)sendto(fd, buf, len, 0, (struct sockaddr *)&addr,
			   sizeof(addr));
}

static int lookup(int fd, unsigned service, unsigned *node, unsigned *port)
{
	struct {
		unsigned cmd, service, instance, node, port;
	} pkt = { QRTR_TYPE_NEW_LOOKUP, service, 0, 0, 0 };
	struct timeval tv = { 2, 0 };
	int found = 0;

	if (send_qrtr(fd, &pkt, sizeof(pkt), 1, QRTR_PORT_CTRL) < 0) {
		perror("sendto(lookup)");
		return 0;
	}

	setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

	for (;;) {
		unsigned char buf[4096];
		ssize_t n = recv(fd, buf, sizeof(buf), 0);

		if (n < 0) {
			if (errno == EAGAIN || errno == EWOULDBLOCK)
				break;
			if (errno == EINTR)
				continue;
			perror("recv(lookup)");
			break;
		}
		if (n < 20)
			continue;
		unsigned typ = *(unsigned *)buf;
		if (typ != QRTR_TYPE_NEW_SERVER)
			continue;
		unsigned svc = *(unsigned *)(buf + 4);
		unsigned nd = *(unsigned *)(buf + 12);
		unsigned pt = *(unsigned *)(buf + 16);

		printf("  NEW_SERVER svc=0x%04x (%s) node=%u port=0x%x\n",
		       svc, svc_name(svc), nd, pt);
		if (svc == service && nd != 1) {
			*node = nd;
			*port = pt;
			found = 1;
		}
	}
	return found;
}

static int hexval(int c)
{
	if (c >= '0' && c <= '9') return c - '0';
	if (c >= 'a' && c <= 'f') return c - 'a' + 10;
	if (c >= 'A' && c <= 'F') return c - 'A' + 10;
	return -1;
}

static int parse_hex(const char *s, unsigned char *out, int max)
{
	int n = 0;

	while (s[0] && s[1]) {
		int hi = hexval(s[0]), lo = hexval(s[1]);

		if (hi < 0 || lo < 0 || n >= max)
			return -1;
		out[n++] = (unsigned char)((hi << 4) | lo);
		s += 2;
	}
	return s[0] ? -1 : n;
}

static const char *err_name(unsigned e)
{
	switch (e) {
	case 0:  return "NONE";
	case 1:  return "FAILURE";
	case 3:  return "INTERNAL";
	case 4:  return "ABORTED";
	case 13: return "NO_NETWORK_FOUND";
	case 14: return "CALL_FAILED";
	case 17: return "MISSING_ARGUMENT";
	case 24: return "NETWORK_UNSUPPORTED";
	case 25: return "DEVICE_UNSUPPORTED";
	case 26: return "NO_EFFECT";
	case 46: return "GENERAL_ERROR";
	case 47: return "UNKNOWN_ERROR";
	case 48: return "INVALID_ARGUMENT";
	case 49: return "INVALID_INDEX";
	case 50: return "NO_ENTRY";
	case 51: return "DEVICE_STORAGE_FULL";
	case 52: return "DEVICE_NOT_READY";
	case 53: return "NETWORK_NOT_READY";
	case 69: return "DISABLED";
	case 70: return "INVALID_OPERATION";
	case 71: return "INVALID_QMI_COMMAND";
	case 74: return "INFORMATION_UNAVAILABLE";
	case 82: return "ACCESS_DENIED";
	default: return "?";
	}
}

static void decode(const unsigned char *d, int len)
{
	if (len < 7)
		return;

	unsigned type = d[0];
	unsigned txn = d[1] | (d[2] << 8);
	unsigned msg = d[3] | (d[4] << 8);
	unsigned mlen = d[5] | (d[6] << 8);
	const char *tn = type == QMI_TYPE_REQUEST ? "request" :
			 type == QMI_TYPE_RESPONSE ? "response" :
			 type == QMI_TYPE_INDICATION ? "indication" : "other";

	printf("  QMI %s txn=%u msg_id=0x%04x msg_len=%u (have %d)\n",
	       tn, txn, msg, mlen, len - 7);

	int off = 7;

	while (off + 3 <= len) {
		unsigned t = d[off];
		unsigned l = d[off + 1] | (d[off + 2] << 8);
		unsigned i;

		if (off + 3 + (int)l > len) {
			printf("    TLV 0x%02x truncated (len=%u)\n", t, l);
			break;
		}
		printf("    TLV 0x%02x len=%u ", t, l);
		for (i = 0; i < l; i++)
			printf("%02x", d[off + 3 + i]);
		if (t == 0x02 && l >= 4) {
			unsigned res = d[off + 3] | (d[off + 4] << 8);
			unsigned err = d[off + 5] | (d[off + 6] << 8);

			printf("   -> result=%u error=%u (%s)", res, err,
			       err_name(err));
		}
		printf("\n");
		off += 3 + l;
	}
}

int main(int argc, char **argv)
{
	unsigned char tlvs[512];
	unsigned char req[7 + sizeof(tlvs)];
	unsigned service, msg_id, node = 0, port = 0;
	double wait;
	int tlvlen = 0, fd, got = 0;
	struct timeval tv;

	if (argc < 3) {
		fprintf(stderr, "usage: %s <service> <msgid> [tlvhex] [wait_s]\n",
			argv[0]);
		return 2;
	}

	service = (unsigned)strtoul(argv[1], NULL, 0);
	msg_id = (unsigned)strtoul(argv[2], NULL, 0);
	if (argc > 3 && argv[3][0]) {
		tlvlen = parse_hex(argv[3], tlvs, sizeof(tlvs));
		if (tlvlen < 0) {
			fprintf(stderr, "bad hex: %s\n", argv[3]);
			return 2;
		}
	}
	wait = argc > 4 ? atof(argv[4]) : 3.0;

	fd = socket(AF_QIPCRTR, SOCK_DGRAM, 0);
	if (fd < 0) {
		perror("socket(AF_QIPCRTR)");
		return 1;
	}

	printf("looking up service 0x%04x (%s)\n", service, svc_name(service));
	if (!lookup(fd, service, &node, &port)) {
		fprintf(stderr, "no remote server for service 0x%04x\n", service);
		return 1;
	}
	printf("target node=%u port=0x%x\n", node, port);

	req[0] = QMI_TYPE_REQUEST;
	req[1] = 1;
	req[2] = 0;
	req[3] = msg_id & 0xff;
	req[4] = (msg_id >> 8) & 0xff;
	req[5] = tlvlen & 0xff;
	req[6] = (tlvlen >> 8) & 0xff;
	memcpy(req + 7, tlvs, (size_t)tlvlen);

	if (send_qrtr(fd, req, 7 + (size_t)tlvlen, node, port) < 0) {
		perror("sendto");
		return 1;
	}
	printf("sent %d bytes\n", 7 + tlvlen);

	tv.tv_sec = (long)wait;
	tv.tv_usec = (long)((wait - (long)wait) * 1e6);
	setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

	for (;;) {
		unsigned char buf[8192];
		ssize_t n = recv(fd, buf, sizeof(buf), 0);

		if (n < 0) {
			if (errno == EAGAIN || errno == EWOULDBLOCK)
				break;
			if (errno == EINTR)
				continue;
			perror("recv");
			break;
		}
		if (n >= 4) {
			unsigned t = *(unsigned *)buf;

			if (t == QRTR_TYPE_NEW_SERVER || t == 5 || t == 6)
				continue;
		}
		printf("\nreply #%d len=%zd\n", ++got, n);
		decode(buf, (int)n);
	}

	if (!got)
		printf("\nno reply within %.1fs\n", wait);
	return got ? 0 : 1;
}
