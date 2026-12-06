/*
 * LD_PRELOAD shim for Android: dump every QMI frame the GNSS HAL sends to the
 * modem.
 *
 * Why this exists: the HAL's own logs are compiled out in user builds
 * (`DEBUG_LEVEL` in gps.conf is honoured by the source, but the LOGD calls are
 * stripped), so the only way to see what the working stack does is to intercept
 * the syscalls.  `strace -f -e trace=sendto,sendmsg -x -s 8192` on
 * /vendor/bin/hw/android.hardware.gnss@2.1-service-qti does the job on builds
 * that ship strace; this shim is the fallback for builds that do not.
 *
 * Built with -nostdlib so it has no libc dependency and loads under bionic;
 * every syscall goes through svc #0 directly.
 *
 *   aarch64-linux-gnu-gcc -shared -fPIC -nostdlib -nostartfiles -O2 \
 *       -o libqmidump.so qmi-dump.c
 *   # verify: readelf -d libqmidump.so | grep NEEDED   -> must print nothing
 *
 * On the device:
 *
 *   adb push libqmidump.so /data/local/tmp/
 *   adb shell su -c 'setenforce 0;
 *       stop gnss_service;
 *       LD_PRELOAD=/data/local/tmp/libqmidump.so \
 *           /vendor/bin/hw/android.hardware.gnss@2.1-service-qti &'
 *   adb shell su -c 'am start -n com.android.gpstest/.ui.MainActivity'
 *   # ... let it run ...
 *   adb pull /data/local/tmp/qmi.log
 *
 * The frames are QMI over QRTR on Android, i.e. {u8 type; u16 txn; u16 msg;
 * u16 len} followed by TLVs — NOT the QMUX framing used on QMI1.  Decode with
 * scripts/gnss/decode-dump.py, or read the ids straight out of it.
 *
 * Output format, one line per buffer:
 *     S <fd> <len> <hex bytes>
 *     M <fd> <len> <hex bytes>     (one line per iovec of a sendmsg)
 */
typedef unsigned long u64;
typedef long i64;

#define SYS_write   64
#define SYS_openat  56
#define SYS_close   57
#define SYS_sendto  206
#define SYS_sendmsg 211

static inline i64 sc(i64 n, i64 a, i64 b, i64 c, i64 d, i64 e, i64 f)
{
    register i64 x8 __asm__("x8") = n;
    register i64 x0 __asm__("x0") = a;
    register i64 x1 __asm__("x1") = b;
    register i64 x2 __asm__("x2") = c;
    register i64 x3 __asm__("x3") = d;
    register i64 x4 __asm__("x4") = e;
    register i64 x5 __asm__("x5") = f;
    __asm__ volatile("svc #0"
                     : "+r"(x0)
                     : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5)
                     : "memory");
    return x0;
}

#define LOG_PATH "/data/local/tmp/qmi.log"
#define O_WRONLY 1
#define O_CREAT  0100
#define O_APPEND 02000

static char obuf[2048];

static int u2s(char *p, u64 v)
{
    char t[24];
    int n = 0;
    if (!v) { p[0] = '0'; return 1; }
    while (v) { t[n++] = '0' + (v % 10); v /= 10; }
    for (int i = 0; i < n; i++) p[i] = t[n - 1 - i];
    return n;
}

static void emit(const char *tag, int fd, const void *buf, u64 len)
{
    i64 f = sc(SYS_openat, -100, (i64)LOG_PATH, O_WRONLY | O_CREAT | O_APPEND, 0644, 0, 0);
    if (f < 0)
        return;

    int n = 0;
    obuf[n++] = tag[0];
    obuf[n++] = ' ';
    n += u2s(obuf + n, (u64)fd);
    obuf[n++] = ' ';
    n += u2s(obuf + n, len);
    obuf[n++] = ' ';
    sc(SYS_write, f, (i64)obuf, n, 0, 0, 0);

    static const char hex[] = "0123456789abcdef";
    const unsigned char *p = buf;
    u64 done = 0;
    while (done < len) {
        u64 chunk = len - done;
        if (chunk > 1000) chunk = 1000;
        int m = 0;
        for (u64 i = 0; i < chunk; i++) {
            unsigned char c = p[done + i];
            obuf[m++] = hex[c >> 4];
            obuf[m++] = hex[c & 15];
        }
        sc(SYS_write, f, (i64)obuf, m, 0, 0, 0);
        done += chunk;
    }
    obuf[0] = '\n';
    sc(SYS_write, f, (i64)obuf, 1, 0, 0, 0);
    sc(SYS_close, f, 0, 0, 0, 0, 0);
}

i64 sendto(int fd, const void *buf, u64 len, int flags, const void *addr, int alen)
{
    emit("S", fd, buf, len);
    return sc(SYS_sendto, fd, (i64)buf, len, flags, (i64)addr, alen);
}

i64 sendmsg(int fd, const void *msg, int flags)
{
    /* aarch64 msghdr: name(0) namelen(8) iov(16) iovlen(24) ... */
    const char *m = msg;
    const char *iov = *(const char *const *)(m + 16);
    u64 cnt = *(const u64 *)(m + 24);
    if (cnt > 8)
        cnt = 8;
    for (u64 i = 0; i < cnt; i++) {
        const void *b = *(const void *const *)(iov + i * 16);
        u64 l = *(const u64 *)(iov + i * 16 + 8);
        if (l)
            emit("M", fd, b, l);
    }
    return sc(SYS_sendmsg, fd, (i64)msg, flags, 0, 0, 0);
}

i64 sendmmsg(int fd, void *vec, unsigned int vlen, int flags)
{
    return sc(269, fd, (i64)vec, vlen, flags, 0, 0);
}
