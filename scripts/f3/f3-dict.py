#!/usr/bin/env python3
"""Rebuild the F3/QSR4 dictionary from qdsp6sw.mbn and look for the hash function.

Two jobs:

  extract  scan the ELF's loadable segments for 16-byte F3 table records
           {u32 str_va, u32 file_va, u16 line, u16 tag, u32 argsz} and dump
           (line, tag, argsz, fmt, filename) to a pickle.

  hash     take the observed QSR4 hashes from a capture and score candidate
           hash functions over the format strings.

usage:
  f3-dict.py extract [--out /tmp/f3dict.pkl]
  f3-dict.py hash <capture.f3.raw> [--dict /tmp/f3dict.pkl]
"""
import pickle
import struct
import sys

FW = "/home/jin/lmi/rootfs/armada/system_files/usr/lib/firmware/qcom/sdx55m/qdsp6sw.mbn"


def segments(d):
    """ELF32 program headers -> [(offset, vaddr, filesz)] for PT_LOAD."""
    phoff = struct.unpack_from("<I", d, 0x1C)[0]
    phentsize = struct.unpack_from("<H", d, 0x2A)[0]
    phnum = struct.unpack_from("<H", d, 0x2C)[0]
    out = []
    for i in range(phnum):
        o = phoff + i * phentsize
        p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, _ = \
            struct.unpack_from("<8I", d, o)
        if p_type == 1 and p_filesz:
            out.append((p_offset, p_vaddr, p_filesz))
    return out


def va2off(segs, va):
    for off, vaddr, filesz in segs:
        if vaddr <= va < vaddr + filesz:
            return off + (va - vaddr)
    return None


def extract():
    d = open(FW, "rb").read()
    segs = segments(d)

    def cstr(va, limit=256):
        o = va2off(segs, va)
        if o is None:
            return None
        e = d.find(b"\0", o, o + limit)
        if e < 0:
            return None
        s = d[o:e]
        if not s or any(c < 0x20 or c > 0x7E for c in s):
            return None
        return s.decode("latin-1")

    recs = {}
    for off, vaddr, filesz in segs:
        for i in range(0, filesz - 16, 4):
            a, b = struct.unpack_from("<II", d, off + i)
            line, tag = struct.unpack_from("<HH", d, off + i + 8)
            argsz = struct.unpack_from("<I", d, off + i + 12)[0]
            if not (0xA0000000 <= a < 0xD0000000 and 0xA0000000 <= b < 0xD0000000):
                continue
            if argsz > 0x10000:
                continue
            fmt = cstr(a)
            fn = cstr(b)
            if fmt is None or fn is None:
                continue
            recs[(line, tag, fmt)] = (line, tag, argsz, fmt, fn)
    out = list(recs.values())
    print("%d records, %d distinct (line,tag)" %
          (len(out), len({(r[0], r[1]) for r in out})))
    return out


def observed_hashes(path):
    """Pull hash16|hi<<16 out of every 0x99 frame in a raw HDLC capture."""
    src = open("/home/jin/lmi/scripts/f3-decode.py").read().replace("main()\n", "", 1)
    ns = {}
    exec(compile(src, "f3", "exec"), ns)
    data = open(path, "rb").read()
    seen = set()
    for _, body in ns["frames_from_stream"](data):
        if body and body[0] == 0x99:
            h = ns["qsr4_hash"](body[1:])
            if h >= 0:
                seen.add(h)
    return seen


def cand_strings(rec):
    line, tag, argsz, fmt, fn = rec
    for s in (fmt, fmt + "\0", fn, fn + "\0",
              "%s:%d" % (fn, line), "%s:%d" % (fn, tag),
              "%d:%d:%s" % (line, tag, fmt)):
        yield s.encode("latin-1")


def hash_jobs():
    return [
        ("mult7_seed1", lambda b: _mult(b, 7, 1)),
        ("mult7_seed0", lambda b: _mult(b, 7, 0)),
        ("mult31_seed0", lambda b: _mult(b, 31, 0)),
        ("mult33_seed5381", lambda b: _mult(b, 33, 5381)),
        ("mult131_seed0", lambda b: _mult(b, 131, 0)),
        ("djb2x", _djb2x),
        ("sdbm", _sdbm),
        ("fnv1a", _fnv1a),
        ("oaat", _oaat),
    ]


def _mult(b, m, seed):
    h = seed
    for c in b:
        h = (h * m + c) & 0xFFFFFFFF
    return h


def _djb2x(b):
    h = 5381
    for c in b:
        h = ((h * 33) ^ c) & 0xFFFFFFFF
    return h


def _sdbm(b):
    h = 0
    for c in b:
        h = (c + (h << 6) + (h << 16) - h) & 0xFFFFFFFF
    return h


def _fnv1a(b):
    h = 0x811C9DC5
    for c in b:
        h = ((h ^ c) * 0x01000193) & 0xFFFFFFFF
    return h


def _oaat(b):
    h = 0
    for c in b:
        h = (h + c) & 0xFFFFFFFF
        h = (h + (h << 10)) & 0xFFFFFFFF
        h ^= h >> 6
    h = (h + (h << 3)) & 0xFFFFFFFF
    h ^= h >> 11
    h = (h + (h << 15)) & 0xFFFFFFFF
    return h


def hash_search(capture, dict_path):
    recs = pickle.load(open(dict_path, "rb"))
    want = observed_hashes(capture)
    print("%d dictionary records, %d observed hashes" % (len(recs), len(want)))

    for name, fn in hash_jobs():
        best = (0, None, None)
        for vi in range(7):
            hit = 0
            for r in recs:
                s = list(cand_strings(r))[vi]
                h = fn(s)
                for width, shift in ((16, 0), (24, 8), (32, 0)):
                    pass
                if (h & 0xFFFF) in want or (h & 0xFFFFFF) in want or h in want:
                    hit += 1
            if hit > best[0]:
                best = (hit, vi, name)
        print("  %-16s variant=%d hit=%d" % (name, best[1] or 0, best[0]))


def main():
    if sys.argv[1] == "extract":
        out = "/tmp/f3dict.pkl"
        if "--out" in sys.argv:
            out = sys.argv[sys.argv.index("--out") + 1]
        recs = extract()
        pickle.dump(recs, open(out, "wb"))
        print("-> %s" % out)
    elif sys.argv[1] == "hash":
        hash_search(sys.argv[2], "/tmp/f3dict.pkl")
    else:
        print(__doc__)


main()
