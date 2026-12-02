#!/usr/bin/env python3
"""session-index-backend: the full-text engine under session-search.py. Standard library only.

    build  <docs.jsonl> <dir>      index a batch into an empty folder
    update <docs.jsonl> <dir>      add a batch (same code path as build)
    remove <dir> <files.txt>       drop every doc of the named files (one `file` value per line)
    query  <dir> <limit> <query>   the best doc of each of the `limit` best sessions, one JSON line
                                   each: {"session", "id", "preview"}; append --group-by file
                                   for one hit per archived file version instead
    check  <dir>                   exit 0 when the folder is empty or holds an index this file
                                   reads, 4 when it holds an index in another format

A doc is one JSON line: {"id": "<prefix>:<line>:<block>", "session", "file", "text", ...}. A doc
matches when it holds every word of the query; words are runs of letters and digits, lower-cased.
There are no prefixes or positions in the postings.

r4-ranking (format 3). Besides the postings every segment keeps a FORWARD store: for each doc the first
MAXTOK tokens as one 16-bit fingerprint per token (low 2 bytes of the token's hash; SESSION_FWD_BYTES=1 at the first build keeps 1 byte), 32 docs to a zlib block, so a
query can see the order of words in any candidate doc. Postings, doc lengths, idf and impacts are untouched, so
SESSION_RANK=bm25 ranks exactly as format 2 does. SESSION_RANK=prox (default) re-ranks the best
SESSION_PROX_TOPN AND candidates by in-order proximity of the query words read from the forward store (knobs in
query()). A double-quoted run of two or more words in a query keeps only docs holding those tokens adjacent and in
order (checked on the fingerprints, so a 1 in 65,536 chance per token that a wrong token passes; 1 in 256 at 1 byte).

Layout (format 2). A segment is one file written once (tmp + rename) and listed in manifest.json,
which is the commit point and names the format. Postings are positionless and sorted by a 48-bit
hash of the word. A list is cut into blocks of 128 docs: the gaps between doc ids are Rice-coded
with the parameter chosen per block, and each doc carries a 4-bit quantised BM25 impact (tf and
doc length folded in with a fixed average length), so a query reads no doc lengths. The word
dictionary is a table of 4 KiB pages addressed by hash range (one page per probe); an entry is the
low 5 bytes of the hash (all 6 in a table of under 512 pages), then either the doc and impact of a
word found in one doc, or the length and offset of its list. A doc record is 12 bytes: session,
file, line, block. Previews are the first 200 characters, 32 docs to a zlib block, compressed
against a preset dictionary sampled from the index's first batch (prev.dict, written once). `file`
and the id prefix are kept verbatim per file; `remove` marks that file's docs dead in each segment,
and a merge drops dead docs.

update = write one new segment, commit, then merge size tiers (FANOUT segments of one tier become
one, of at most CAP_DOCS docs), streaming by hash slice so memory stays bounded. Files are opened
with FADV_RANDOM: with the default readahead a cold query read megabytes it never used.

Another format. Every command stops with exit 4, before it reads or writes a segment, when the
manifest names a format other than this file's. Nothing is converted: session-search.py empties
the folder and indexes the archive again.

Limits. Two words can share a 48-bit hash; they then share one postings list, so a query for
either may also return a doc holding only the other. A doc that holds the word is never missed.
A query reads the whole postings list of its rarest word in every segment. An impact has 15
levels, so docs that exact BM25 would order can tie.

This is the docseg-bm25 line of the session-search index campaign (hov-stack issue 885).

best4 (r4-query-ops + r4-ranking best3): plain queries use best3's array candidates and streamed, early-stopping rerank;
operator queries keep the r4-query-ops Gen path. Output bytes are the r4-query-ops backend's (9049ef36).
"""
import argparse
import array
import bisect
import collections
import concurrent.futures
import hashlib
import heapq
import itertools
import json
import math
import os
import re
import struct
import sys
import zlib

TOKEN = re.compile(r"[^\W_]+")
PAGE = 4096
ENT = 15                      # in-memory entry: hash48 | u32 w | u40 offset (w = df, or docid | impact<<24 when df == 1)
QMAX = 15                     # impact levels (4 bits)
K1, B = 1.2, 0.75


class _Doc:
    """Doc record, 12 bytes: session idx and file idx as 24 bits each, line u32, block u16."""
    _s = struct.Struct("<HBHBIH")
    size = 12

    @classmethod
    def pack(cls, sid, fid, ln, bi, _pad=0):
        return cls._s.pack(sid & 0xFFFF, sid >> 16, fid & 0xFFFF, fid >> 16, ln, bi)

    @classmethod
    def unpack_from(cls, buf, off):
        a, b, c, d, ln, bi = cls._s.unpack_from(buf, off)
        return (a | b << 16, c | d << 16, ln, bi, 0)


DOC = _Doc
ZD = b""                    # zlib preset dictionary for previews, kept in the index folder (prev.dict)
ZD_BYTES = 16384
FMT = 3                       # on-disk format: 3 = format 2 + forward store; 2 = Rice gaps, 4-bit impacts, packed dictionary, preview dictionary
STALE = 4                     # exit status when the folder holds an index in another format
PREV_N = 32                   # docs per preview block
PREV_CHARS = 200
FCACHE_MAX = 20000
PREFETCH_THREADS = int(os.environ.get("SESSION_PROX_THREADS", "16"))
BATCH0 = int(os.environ.get("SESSION_PROX_BATCH0", "64"))      # first rerank batch (candidates); doubles each batch
BATCH_MAX = int(os.environ.get("SESSION_PROX_BATCH_MAX", "512"))  # cap, which bounds the forward blocks held at once
MAXTOK = int(os.environ.get("SESSION_FWD_MAXTOK", "4096"))   # tokens kept per doc in the forward store
FANOUT = 24
CAP_DOCS = 12_000_000         # merged segment never exceeds this (doc ids stay below 1 << 24)
MAXDOCS = 1 << 24
SPILL = 48 << 20


def pz(raw):
    c = zlib.compressobj(9, zlib.DEFLATED, 15, 9, zlib.Z_DEFAULT_STRATEGY, ZD) if ZD else zlib.compressobj(9)
    return c.compress(raw) + c.flush()


def pu(blob):
    return (zlib.decompressobj(zdict=ZD) if ZD else zlib.decompressobj()).decompress(blob)


def load_dict(index_dir):
    global ZD
    try:
        with open(os.path.join(index_dir, "prev.dict"), "rb") as fh:
            ZD = fh.read()
    except FileNotFoundError:
        ZD = b""


def train_dict(docs, index_dir):
    """First batch of an index: a preset dictionary from every 25th preview of its first 40000 docs."""
    global ZD
    if os.path.exists(os.path.join(index_dir, "prev.dict")):
        load_dict(index_dir)
        return
    sample = []
    with open(docs, "rb") as fh:
        for i, line in enumerate(fh):
            if i >= 40000:
                break
            if i % 25 == 0:
                sample.append(json.loads(line)["text"][:PREV_CHARS])
    ZD = json.dumps(sample).encode("ascii")[-ZD_BYTES:]
    tmp = os.path.join(index_dir, "prev.dict.tmp")
    with open(tmp, "wb") as fh:
        fh.write(ZD)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, os.path.join(index_dir, "prev.dict"))


def h48(term):
    return int.from_bytes(hashlib.blake2b(term.encode("utf-8", "surrogatepass"), digest_size=6).digest(), "big")


def rice_pack(gaps):
    """-> (k, bytes): Rice code of non-negative gaps, k chosen per block."""
    n = len(gaps)
    tot = sum(gaps)
    k0 = max(0, (tot // n).bit_length() - 1)
    kmax = max(0, max(gaps).bit_length() - 4)
    best = None
    for k in {max(0, k0 - 1), k0, k0 + 1, kmax}:
        bits = sum(g >> k for g in gaps) + n * (k + 1)
        if best is None or bits < best[0]:
            best = (bits, k)
    k = best[1]
    mask = (1 << k) - 1
    acc = 0
    nbits = 0
    for g in gaps:
        w = (g >> k) + 1 + k
        acc = (acc << w) | (1 << k) | (g & mask)
        nbits += w
    pad = -nbits % 8
    return k, (acc << pad).to_bytes((nbits + pad) // 8, "big")


def rice_unpack(buf, n, k):
    nbits = len(buf) * 8
    s = bin(int.from_bytes(buf, "big"))[2:].rjust(nbits, "0")
    pos = 0
    out = []
    find = s.index
    for _ in range(n):
        j = find("1", pos)
        q = j - pos
        pos = j + 1
        if k:
            out.append((q << k) | int(s[pos:pos + k], 2))
            pos += k
        else:
            out.append(q)
    return out


def nib_pack(imps):
    v = list(imps)
    if len(v) & 1:
        v.append(0)
    return bytes((a << 4) | b for a, b in zip(v[0::2], v[1::2]))


def nib_unpack(data, n):
    out = bytearray(2 * len(data))
    out[0::2] = bytes(b >> 4 for b in data)
    out[1::2] = bytes(b & 15 for b in data)
    return out[:n]


def encode_block(ids, imps, prev):
    gaps = [ids[0] - prev] + [b - a for a, b in zip(ids, ids[1:])]
    k, rb = rice_pack(gaps)
    return bytes((k,)) + rb + nib_pack(imps)


def decode_block(buf, n, prev):
    """buf is one whole block -> (ids, imps)."""
    k = buf[0]
    nn = (n + 1) // 2
    gaps = rice_unpack(buf[1:len(buf) - nn], n, k)
    ids = []
    for g in gaps:
        prev += g
        ids.append(prev)
    return ids, nib_unpack(buf[len(buf) - nn:], n)


def encode_list(ids, imps):
    """-> bytes: one block as [len u16][block]; several as [(last u32, len u16) per block] + blocks."""
    df = len(ids)
    nblk = (df + 127) // 128
    blocks, dirs = [], []
    prev = 0
    for i in range(nblk):
        lo = i * 128
        sl = ids[lo:lo + 128]
        blk = encode_block(sl, imps[lo:lo + 128], prev)
        prev = sl[-1]
        blocks.append(blk)
        dirs.append((sl[-1], len(blk)))
    if nblk > 1:
        return b"".join(struct.pack("<IH", a, n) for a, n in dirs) + b"".join(blocks)
    return struct.pack("<H", len(blocks[0])) + blocks[0]


def decode_list(buf, pos, df):
    if df <= 128:
        ln = struct.unpack_from("<H", buf, pos)[0]
        return decode_block(buf[pos + 2:pos + 2 + ln], df, 0)
    nblk = (df + 127) // 128
    lasts, lens = [], []
    for i in range(nblk):
        a, ln = struct.unpack_from("<IH", buf, pos + i * 6)
        lasts.append(a)
        lens.append(ln)
    p = pos + nblk * 6
    ids, imps = [], bytearray()
    prev = 0
    for i in range(nblk):
        n = min(128, df - i * 128)
        a, b = decode_block(buf[p:p + lens[i]], n, prev)
        ids.extend(a)
        imps += b
        prev = lasts[i]
        p += lens[i]
    return ids, imps


# ------------------------------------------------------------------ vocabulary (r4-query-ops)
# A section appended to the end of each segment file (meta "o_vocab", "vocab_len"; the files table before it is read
# by offsets, so trailing bytes are harmless): the sorted distinct terms of the segment (every term up to VMAXB bytes;
# S4's longest is 22151, so none is dropped), newline-joined, VGROUP terms to a zlib block. Layout: u32 ngroups, u32 nterms, (ngroups+1) u64 block
# offsets, then per block a u16 length and the block's first term, then the blocks. A prefix wildcard bisects the
# first-term table and reads the few blocks it names; any other wildcard scans the blocks with one regex per block.
# A term whose docs are all dead stays listed: it widens an expansion and never loses a doc.
VGROUP = 512
VMAXB = 65535


def vocab_bytes(terms):
    """terms: sorted iterable of distinct str. -> (section bytes, number of terms)."""
    blocks, firsts, cur, n = [], [], [], 0
    for t in terms:
        b = t.encode("utf-8", "surrogatepass")
        if len(b) > VMAXB or b"\n" in b:
            continue
        if not cur:
            firsts.append(b)
        cur.append(b)
        n += 1
        if len(cur) == VGROUP:
            blocks.append(zlib.compress(b"\n".join(cur), 6))
            cur = []
    if cur:
        blocks.append(zlib.compress(b"\n".join(cur), 6))
    offs = [0]
    for b in blocks:
        offs.append(offs[-1] + len(b))
    head = struct.pack("<II", len(blocks), n) + struct.pack("<%dQ" % (len(blocks) + 1), *offs)
    head += b"".join(struct.pack("<H", len(f)) + f for f in firsts)
    return head + b"".join(blocks), n


def vocab_append(path, terms, meta):
    """Append the vocabulary section to the finished segment file at `path` and note it in `meta`."""
    blob, n = vocab_bytes(terms)
    with open(path, "ab") as fh:
        meta["o_vocab"] = fh.tell()
        fh.write(blob)
        fh.flush()
        os.fsync(fh.fileno())
    meta["vocab_len"], meta["nvocab"] = len(blob), n


class Vocab:
    def __init__(self, fd, off, length):
        self.fd, self.off = fd, off
        ng, self.n = struct.unpack("<II", os.pread(fd, 8, off))
        self.ng = ng
        self.offs = struct.unpack("<%dQ" % (ng + 1), os.pread(fd, 8 * (ng + 1), off + 8))
        pos = 8 + 8 * (ng + 1)
        rest = os.pread(fd, length - pos - self.offs[-1], off + pos)
        self.firsts = []
        i = 0
        for _ in range(ng):
            ln = struct.unpack_from("<H", rest, i)[0]
            self.firsts.append(rest[i + 2:i + 2 + ln])
            i += 2 + ln
        self.base = off + pos + i

    def block(self, g):
        return zlib.decompress(os.pread(self.fd, self.offs[g + 1] - self.offs[g], self.base + self.offs[g]))

    def iter_terms(self):
        for g in range(self.ng):
            for b in self.block(g).split(b"\n"):
                yield b.decode("utf-8", "surrogatepass")

    def expand(self, parts, limit):
        """parts: the pattern split on '*' (len >= 2). -> (matching terms in order, at most limit; truncated)."""
        enc = [x.encode("utf-8", "surrogatepass") for x in parts]
        pre = enc[0]
        rx = re.compile(b"^" + b"[^\\n]*".join(re.escape(x) for x in enc) + b"$", re.M)
        out = []
        lo = 0
        if pre:
            lo = max(0, bisect.bisect_right(self.firsts, pre) - 1)
        for g in range(lo, self.ng):
            if pre and self.firsts[g] > pre and not self.firsts[g].startswith(pre):
                break
            for m in rx.finditer(self.block(g)):
                out.append(m.group(0).decode("utf-8", "surrogatepass"))
                if len(out) > limit:
                    return out[:limit], True
        return out, False


def read_manifest(index_dir):
    """The manifest, its segment list under "segs". On disk the list is named "segments": the
    format 1 engine reads "segs" and checks no format, so on a format 2 folder it stops with a
    KeyError before it writes, where it would otherwise add a format 1 segment to this index."""
    p = os.path.join(index_dir, "manifest.json")
    if not os.path.exists(p):
        return {"fmt": FMT, "avgdl": None, "segs": [], "next": 0}
    with open(p) as fh:
        man = json.load(fh)
    if man.get("fmt") != FMT:
        sys.stderr.write(f"index format {man.get('fmt')!r} is not {FMT}: the index has to be built again\n")
        sys.exit(STALE)
    man["segs"] = man.pop("segments")
    return man


def write_manifest(index_dir, man):
    p = os.path.join(index_dir, "manifest.json")
    on_disk = dict(man)
    on_disk["segments"] = on_disk.pop("segs")
    with open(p + ".tmp", "w") as fh:
        json.dump(on_disk, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(p + ".tmp", p)
    fd = os.open(index_dir, os.O_RDONLY)     # the renames of this commit, segment files included
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sample_avgdl(docs):
    n = tot = 0
    with open(docs, "rb") as fh:
        for line in fh:
            tot += len(TOKEN.findall(json.loads(line)["text"].lower()))
            n += 1
            if n >= 20000:
                break
    return max(1.0, tot / max(1, n))


# ------------------------------------------------------------------ writing a segment

class DocSide:
    """Doc records, previews, session and file tables of one segment under construction."""

    def __init__(self, spill_dir=None):
        self.recs = bytearray()
        self.pdata = bytearray()
        self.poffs = array.array("I", [0])
        self.pbuf = []
        self.tbuf = []
        self.tdata = bytearray()
        self.toffs = array.array("I", [0])
        self.tlen = 0
        self.ft = None
        self.sessions, self.files = {}, {}
        self.sess_names, self.file_names = [], []
        self.n = 0
        self.plen = 0
        self.spill = spill_dir
        self.fr = self.fp = None
        if spill_dir:
            self.fr = open(os.path.join(spill_dir, "recs.tmp"), "wb")
            self.fp = open(os.path.join(spill_dir, "pdata.tmp"), "wb")
            self.ft = open(os.path.join(spill_dir, "tdata.tmp"), "wb")

    def sess(self, name):
        i = self.sessions.get(name)
        if i is None:
            i = self.sessions[name] = len(self.sess_names)
            self.sess_names.append(name)
        return i

    def file(self, entry):
        i = self.files.get(entry)
        if i is None:
            i = self.files[entry] = len(self.file_names)
            self.file_names.append(entry)
        return i

    def add(self, sid, fid, ln, bi, preview, fwd=b""):
        self.recs += DOC.pack(sid, fid, ln, bi, 0)
        self.pbuf.append(preview)
        self.tbuf.append(fwd)
        self.n += 1
        if len(self.pbuf) == PREV_N:
            self.flush_block()
        if self.spill and len(self.recs) > SPILL:
            self.fr.write(self.recs)
            self.recs = bytearray()

    def flush_block(self):
        if not self.pbuf:
            return
        z = pz(json.dumps(self.pbuf).encode("ascii"))
        self.pbuf = []
        tz = zlib.compress(struct.pack("<B%dI" % len(self.tbuf), len(self.tbuf), *map(len, self.tbuf))
                           + b"".join(self.tbuf), 6)
        self.tbuf = []
        self.tdata += tz
        self.tlen += len(tz)
        self.toffs.append(self.tlen)
        if self.spill and len(self.tdata) > SPILL:
            self.ft.write(self.tdata)
            self.tdata = bytearray()
        self.pdata += z
        self.plen += len(z)
        self.poffs.append(self.plen)
        if self.spill and len(self.pdata) > SPILL:
            self.fp.write(self.pdata)
            self.pdata = bytearray()

    def finish(self):
        self.flush_block()
        if self.spill:
            self.fr.write(self.recs)
            self.fp.write(self.pdata)
            self.ft.write(self.tdata)
            self.fr.close()
            self.fp.close()
            self.ft.close()
            self.recs = self.pdata = self.tdata = None

    def table(self, strs):
        offs = array.array("I")
        blob = bytearray()
        for s in strs:
            offs.append(len(blob))
            blob += s.encode("utf-8", "surrogatepass")
        offs.append(len(blob))
        return offs.tobytes() + bytes(blob)

    def write_to(self, fo, pos):
        """Append recs, previews, preview offsets, tables. Returns (offsets dict, new pos)."""
        o = {}
        o["o_docs"] = pos
        if self.spill:
            with open(os.path.join(self.spill, "recs.tmp"), "rb") as fh:
                while True:
                    c = fh.read(1 << 24)
                    if not c:
                        break
                    fo.write(c)
                    pos += len(c)
            o["o_pdata"] = pos
            with open(os.path.join(self.spill, "pdata.tmp"), "rb") as fh:
                while True:
                    c = fh.read(1 << 24)
                    if not c:
                        break
                    fo.write(c)
                    pos += len(c)
        else:
            fo.write(self.recs)
            pos += len(self.recs)
            o["o_pdata"] = pos
            fo.write(self.pdata)
            pos += len(self.pdata)
        o["o_poffs"] = pos
        b = self.poffs.tobytes()
        fo.write(b)
        pos += len(b)
        o["o_tdata"] = pos
        if self.spill:
            with open(os.path.join(self.spill, "tdata.tmp"), "rb") as fh:
                while True:
                    c = fh.read(1 << 24)
                    if not c:
                        break
                    fo.write(c)
                    pos += len(c)
        else:
            fo.write(self.tdata)
            pos += len(self.tdata)
        o["o_toffs"] = pos
        b = self.toffs.tobytes()
        fo.write(b)
        pos += len(b)
        o["o_sess"] = pos
        b = self.table(self.sess_names)
        fo.write(b)
        pos += len(b)
        o["o_files"] = pos
        b = self.table(self.file_names)
        fo.write(b)
        pos += len(b)
        o["nsess"], o["nfiles"] = len(self.sess_names), len(self.file_names)
        return o, pos


class SegWriter:
    """Terms must arrive in ascending hash order."""

    def __init__(self, path, spill_dir):
        self.path = path
        self.fo = open(path, "wb")
        self.spill_dir = spill_dir
        self.pos = 0
        self.ents = bytearray()
        self.efile = None
        self.nterms = 0
        self.slices = [0] * 257
        self.cs = 0

    def add_term(self, h, ids, imps):
        df = len(ids)
        s = h >> 40
        while self.cs <= s:
            self.slices[self.cs] = self.pos
            self.cs += 1
        if df == 1:
            f, off = ids[0] | (imps[0] << 24), 0
        else:
            data = encode_list(ids, imps)
            f, off = df, self.pos
            self.fo.write(data)
            self.pos += len(data)
        self.ents += h.to_bytes(6, "big") + struct.pack("<I", f) + off.to_bytes(5, "little")
        self.nterms += 1
        if len(self.ents) > SPILL:
            if self.efile is None:
                self.efile = open(os.path.join(self.spill_dir, "ents.tmp"), "wb")
            self.efile.write(self.ents)
            self.ents = bytearray()

    def entries(self):
        if self.efile is not None:
            self.efile.write(self.ents)
            self.efile.close()
            self.ents = bytearray()
            with open(os.path.join(self.spill_dir, "ents.tmp"), "rb") as fh:
                while True:
                    c = fh.read(ENT * 1000000)
                    if not c:
                        break
                    yield c
        else:
            yield bytes(self.ents)

    def finish(self, docside):
        while self.cs <= 256:
            self.slices[self.cs] = self.pos
            self.cs += 1
        post_len = self.pos
        o_dict = post_len + (-post_len) % PAGE
        self.fo.write(b"\0" * (o_dict - post_len))
        tot = 0
        for chunk in self.entries_again():
            for i in range(0, len(chunk), ENT):
                tot += 10 if chunk[i + 9] else 15
        nb = max(1, int(tot / 3800) + 1)
        while True:
            kb = 5 if nb >= 512 else 6
            sums = array.array("I", [0]) * nb
            ok = True
            for chunk in self.entries_again():
                for i in range(0, len(chunk), ENT):
                    b = (int.from_bytes(chunk[i:i + 6], "big") * nb) >> 48
                    sums[b] += kb + 4 + (0 if chunk[i + 9] else 5)
                    if sums[b] > PAGE - 2:
                        ok = False
            if ok:
                break
            nb = int(nb * 1.03) + 1
        cur = 0
        page = bytearray()
        n_in = 0

        def flush():
            self.fo.write(struct.pack("<H", n_in) + bytes(page) + b"\0" * (PAGE - 2 - len(page)))

        for chunk in self.entries_again():
            for i in range(0, len(chunk), ENT):
                b = (int.from_bytes(chunk[i:i + 6], "big") * nb) >> 48
                while cur < b:
                    flush()
                    page = bytearray()
                    n_in = 0
                    cur += 1
                page += chunk[i + 6 - kb:i + 10]
                if not chunk[i + 9]:
                    page += chunk[i + 10:i + 15]
                n_in += 1
        while cur < nb:
            flush()
            page = bytearray()
            n_in = 0
            cur += 1
        pos = o_dict + nb * PAGE
        o, pos = docside.write_to(self.fo, pos)
        self.fo.flush()
        os.fsync(self.fo.fileno())
        self.fo.close()
        for t in ("ents.tmp", "recs.tmp", "pdata.tmp", "tdata.tmp"):
            try:
                os.unlink(os.path.join(self.spill_dir, t))
            except OSError:
                pass
        meta = {"tlen": docside.tlen, "ndocs": docside.n, "nb": nb, "o_post": 0, "o_dict": o_dict, "nterms": self.nterms,
                "post_len": post_len, "slices": self.slices, "dead": [], "size": pos}
        meta.update(o)
        return meta

    def entries_again(self):
        if self.efile is None:
            yield bytes(self.ents)
            return
        if not self.efile.closed:
            self.efile.write(self.ents)
            self.efile.close()
            self.ents = bytearray()
        with open(os.path.join(self.spill_dir, "ents.tmp"), "rb") as fh:
            while True:
                c = fh.read(ENT * 1000000)
                if not c:
                    break
                yield c


def file_entry(rec):
    prefix = rec["id"].rsplit(":", 2)[0]
    return rec["file"] if prefix == rec["file"] else rec["file"] + "\0" + prefix


class FP(dict):
    """token -> its fingerprint (low 8 or 16 bits of its 48-bit hash, as 1 or 2 bytes); once per distinct token."""

    def __init__(self, width):
        super().__init__()
        self.width = width

    def __missing__(self, t):
        h = h48(t) & (255 if self.width == 1 else 65535)
        v = self[t] = h if self.width == 1 else h.to_bytes(2, "little")
        return v


def build_segment(docs, index_dir, man):
    avgdl = man["avgdl"]
    seqno = man["next"]
    ds = DocSide()
    P = {}
    ndocs = 0
    tokfind = TOKEN.findall
    counter = collections.Counter
    fpw = man.get("fpw", 1)
    fpm = FP(fpw)
    with open(docs, "rb") as fh:
        for line in fh:
            r = json.loads(line)
            text = r["text"]
            toks = tokfind(text.lower())
            _, ln, bi = r["id"].rsplit(":", 2)
            ds.add(ds.sess(r["session"]), ds.file(file_entry(r)), int(ln), int(bi), text[:PREV_CHARS],
                   bytes([fpm[t] for t in toks[:MAXTOK]]) if fpw == 1 else b"".join([fpm[t] for t in toks[:MAXTOK]]))
            if toks:
                dl = len(toks)
                norm = K1 * (1 - B + B * dl / avgdl)
                for t, c in counter(toks).items():
                    q = 1 + int(QMAX * c / (c + norm))
                    e = P.get(t)
                    if e is None:
                        P[t] = e = (array.array("I"), bytearray())
                    e[0].append(ndocs)
                    e[1].append(q)
            ndocs += 1
    if ndocs >= MAXDOCS:
        sys.exit("batch too large for one segment")
    ds.finish()
    name = "seg-%05d.bin" % seqno
    tmp = os.path.join(index_dir, name + ".tmp")
    w = SegWriter(tmp, index_dir)
    terms = sorted(P)
    order = sorted((h48(t), t) for t in P)
    i = 0
    while i < len(order):
        h = order[i][0]
        j = i
        while j < len(order) and order[j][0] == h:
            j += 1
        if j - i == 1:
            ids, imps = P[order[i][1]]
        else:                                  # terms sharing a hash share one list (best impact wins)
            best = {}
            for _, t in order[i:j]:
                for d, q in zip(*P[t]):
                    if q > best.get(d, 0):
                        best[d] = q
            ids = array.array("I", sorted(best))
            imps = bytearray(best[d] for d in ids)
        w.add_term(h, ids, imps)
        i = j
    meta = w.finish(ds)
    vocab_append(tmp, terms, meta)
    os.replace(tmp, os.path.join(index_dir, name))
    meta["name"] = name
    return meta


# ------------------------------------------------------------------ segment reading helpers

def fwd_split(raw):
    """One decompressed forward block -> the per-doc fingerprint strings."""
    n = raw[0]
    lens = struct.unpack_from("<%dI" % n, raw, 1)
    o = 1 + 4 * n
    out = []
    for ln in lens:
        out.append(raw[o:o + ln])
        o += ln
    return out


def read_table(fd, base, n, end):
    raw = os.pread(fd, end - base, base)
    offs = struct.unpack("<%dI" % (n + 1), raw[:4 * (n + 1)])
    blob = raw[4 * (n + 1):]
    return [blob[offs[i]:offs[i + 1]].decode("utf-8", "surrogatepass") for i in range(n)]


def seg_tables(index_dir, seg):
    fd = os.open(os.path.join(index_dir, seg["name"]), os.O_RDONLY)
    try:
        size = seg.get("o_vocab") or os.fstat(fd).st_size
        sess = read_table(fd, seg["o_sess"], seg["nsess"], seg["o_files"])
        files = read_table(fd, seg["o_files"], seg["nfiles"], size)
    finally:
        os.close(fd)
    return sess, files


def remove(index_dir, files_path):
    man = read_manifest(index_dir)
    with open(files_path, encoding="utf-8") as fh:
        names = set(line.rstrip("\n") for line in fh if line.strip())
    if not names:
        return
    for seg in man["segs"]:
        dead = set(seg["dead"])
        _, files = seg_tables(index_dir, seg)
        for i, e in enumerate(files):
            if e.split("\0", 1)[0] in names:
                dead.add(i)
        seg["dead"] = sorted(dead)
    write_manifest(index_dir, man)


# ------------------------------------------------------------------ merging

def iter_chunks(fd, start, end, size=1 << 22):
    pos = start
    while pos < end:
        c = os.pread(fd, min(size, end - pos), pos)
        if not c:
            break
        yield c
        pos += len(c)


def key_bytes(nb):
    return 5 if nb >= 512 else 6


def parse_dict_range(page_bytes, lo_h, hi_h, nb, b_lo):
    """Entries (hash, df, off, impact) of consecutive pages starting at page b_lo."""
    kb = key_bytes(nb)
    out = []
    for pi in range(len(page_bytes) // PAGE):
        p = pi * PAGE
        cnt = struct.unpack_from("<H", page_bytes, p)[0]
        plo = (((b_lo + pi) << 48) + nb - 1) // nb
        base = (plo >> 40) << 40
        o = p + 2
        for _ in range(cnt):
            key = int.from_bytes(page_bytes[o:o + kb], "big")
            if kb == 5:
                h = base | key
                if h < plo:
                    h += 1 << 40
            else:
                h = key
            w = struct.unpack_from("<I", page_bytes, o + kb)[0]
            o += kb + 4
            if w >> 24:
                e = (h, 1, w & 0xFFFFFF, w >> 24)
            else:
                e = (h, w, int.from_bytes(page_bytes[o:o + 5], "little"), 0)
                o += 5
            if lo_h <= h < hi_h:
                out.append(e)
    return out


def merge_segments(index_dir, srcs, seqno):
    name = "seg-%05d.bin" % seqno
    tmp = os.path.join(index_dir, name + ".tmp")
    ds = DocSide(spill_dir=index_dir)
    fds = [os.open(os.path.join(index_dir, s["name"]), os.O_RDONLY) for s in srcs]
    try:
        remaps, newbase = [], []
        # docs pass: records and previews, dead docs dropped
        for s, fd in zip(srcs, fds):
            sess, files = seg_tables(index_dir, s)
            dead = set(s["dead"])
            nd = s["ndocs"]
            remap = array.array("i", [-1]) * nd if dead else None
            newbase.append(ds.n)
            sid_map = [ds.sess(x) for x in sess]
            fid_map = [ds.file(x) for x in files]
            nblk = (nd + PREV_N - 1) // PREV_N
            poffs = struct.unpack("<%dI" % (nblk + 1), os.pread(fd, 4 * (nblk + 1), s["o_poffs"]))
            toffs = struct.unpack("<%dI" % (nblk + 1), os.pread(fd, 4 * (nblk + 1), s["o_toffs"]))
            d = 0
            blk = 0
            recs_it = iter_chunks(fd, s["o_docs"], s["o_docs"] + nd * DOC.size, DOC.size * 65536)
            recs_buf = b""
            rpos = 0
            while d < nd:
                # decode previews of the next group of blocks in one read
                b1 = min(nblk, blk + 256)
                data = os.pread(fd, poffs[b1] - poffs[blk], s["o_pdata"] + poffs[blk])
                prevs = []
                for k in range(blk, b1):
                    prevs.extend(json.loads(pu(data[poffs[k] - poffs[blk]:poffs[k + 1] - poffs[blk]])))
                tdat = os.pread(fd, toffs[b1] - toffs[blk], s["o_tdata"] + toffs[blk])
                fws = []
                for k in range(blk, b1):
                    fws.extend(fwd_split(zlib.decompress(tdat[toffs[k] - toffs[blk]:toffs[k + 1] - toffs[blk]])))
                blk = b1
                for p, fw in zip(prevs, fws):
                    if rpos + DOC.size > len(recs_buf):
                        recs_buf = recs_buf[rpos:] + next(recs_it)
                        rpos = 0
                    sid, fid, ln, bi, _ = DOC.unpack_from(recs_buf, rpos)
                    rpos += DOC.size
                    if fid not in dead:
                        if remap is not None:
                            remap[d] = ds.n
                        ds.add(sid_map[sid], fid_map[fid], ln, bi, p, fw)
                    d += 1
            remaps.append(remap)
        ds.finish()
        # postings passes by hash slice
        total_terms = sum(s["nterms"] for s in srcs)
        total_post = sum(s["post_len"] for s in srcs)
        ngroups = min(256, max(1, int(total_terms / 1_500_000) + 1, int(total_post / (128 << 20)) + 1))
        step = 256 // ngroups + (1 if 256 % ngroups else 0)
        w = SegWriter(tmp, index_dir)
        for s0 in range(0, 256, step):
            s1 = min(256, s0 + step)
            lo_h, hi_h = s0 << 40, s1 << 40
            tab = {}
            bufs = []
            for si, (s, fd) in enumerate(zip(srcs, fds)):
                nb = s["nb"]
                b_lo = (lo_h * nb) >> 48
                b_hi = ((hi_h - 1) * nb) >> 48
                pages = os.pread(fd, (b_hi - b_lo + 1) * PAGE, s["o_dict"] + b_lo * PAGE)
                for h, df, off, imp in parse_dict_range(pages, lo_h, hi_h, nb, b_lo):
                    tab.setdefault(h, []).append((si, df, off, imp))
                a, b = s["slices"][s0], s["slices"][s1]
                bufs.append((a, os.pread(fd, b - a, s["o_post"] + a) if b > a else b""))
            for h in sorted(tab):
                ids = array.array("I")
                imps = bytearray()
                for si, df, off, imp in tab[h]:
                    if df == 1:
                        l_ids, l_imps = [off], [imp]
                    else:
                        a, buf = bufs[si]
                        l_ids, l_imps = decode_list(buf, off - a, df)
                    remap = remaps[si]
                    if remap is None:
                        base = newbase[si]
                        ids.extend([d + base for d in l_ids])
                        imps += bytes(l_imps)
                    else:
                        for d, q in zip(l_ids, l_imps):
                            nd_ = remap[d]
                            if nd_ >= 0:
                                ids.append(nd_)
                                imps.append(q)
                if ids:
                    w.add_term(h, ids, imps)
            del tab, bufs
        meta = w.finish(ds)
        if all(x.get("o_vocab") for x in srcs):
            vs = [Vocab(fd, x["o_vocab"], x["vocab_len"]) for x, fd in zip(srcs, fds)]
            vocab_append(tmp, _uniq(heapq.merge(*[v.iter_terms() for v in vs])), meta)
    finally:
        for fd in fds:
            os.close(fd)
    os.replace(tmp, os.path.join(index_dir, name))
    meta["name"] = name
    return meta


def _uniq(it):
    last = None
    for t in it:
        if t != last:
            yield t
            last = t


def tier(ndocs):
    return int(math.log(max(ndocs, 1), FANOUT) + 1e-9)


TLEN_CAP = 3 << 30            # forward-store offsets are u32: a merged segment keeps its forward store under this


def pick_merge(segs):
    by = collections.defaultdict(list)
    for s in segs:
        if s["ndocs"] < CAP_DOCS // 2 and s.get("tlen", 0) < TLEN_CAP // 2:
            by[tier(s["ndocs"])].append(s)
    for t in sorted(by):
        group = sorted(by[t], key=lambda s: s["ndocs"])
        if len(group) >= FANOUT:
            pick, tot, tt = [], 0, 0
            for s in group[:FANOUT]:
                if tot + s["ndocs"] > CAP_DOCS or tt + s.get("tlen", 0) > TLEN_CAP:
                    break
                pick.append(s)
                tot += s["ndocs"]
                tt += s.get("tlen", 0)
            if len(pick) >= 2:
                return pick
    return None


def clean(index_dir, man):
    keep = set(s["name"] for s in man["segs"]) | {"manifest.json"}
    for fn in os.listdir(index_dir):
        if fn not in keep and (fn.startswith("seg-") or fn.endswith(".tmp")):
            try:
                os.unlink(os.path.join(index_dir, fn))
            except OSError:
                pass


def ingest(docs, index_dir):
    os.makedirs(index_dir, exist_ok=True)
    man = read_manifest(index_dir)
    clean(index_dir, man)
    if man["avgdl"] is None:
        train_dict(docs, index_dir)
    else:
        load_dict(index_dir)
    if man["avgdl"] is None:
        man["avgdl"] = sample_avgdl(docs)
        man["fpw"] = int(os.environ.get("SESSION_FWD_BYTES", "2"))
        assert man["fpw"] in (1, 2)
    meta = build_segment(docs, index_dir, man)
    man["segs"].append(meta)
    man["next"] += 1
    write_manifest(index_dir, man)
    while True:
        pick = pick_merge(man["segs"])
        if not pick:
            break
        meta = merge_segments(index_dir, pick, man["next"])
        man["next"] += 1
        names = set(s["name"] for s in pick)
        man["segs"] = [s for s in man["segs"] if s["name"] not in names] + [meta]
        write_manifest(index_dir, man)
        for n in names:
            try:
                os.unlink(os.path.join(index_dir, n))
            except OSError:
                pass


# ------------------------------------------------------------------ query

class Seg:
    def __init__(self, index_dir, meta):
        self.m = meta
        self.fd = os.open(os.path.join(index_dir, meta["name"]), os.O_RDONLY)
        try:
            os.posix_fadvise(self.fd, 0, 0, os.POSIX_FADV_RANDOM)
        except (AttributeError, OSError):
            pass
        self.dead = set(meta["dead"])
        self.pages = {}
        self.fcache = {}
        self.toffs = None
        self.index_dir = index_dir
        self._vocab = None

    def vocab(self):
        if self._vocab is None:
            self._vocab = Vocab(self.fd, self.m["o_vocab"], self.m["vocab_len"])
        return self._vocab

    def rd(self, off, n):
        return os.pread(self.fd, n, off)

    def lookup(self, term):
        """-> (df, off, impact) or None."""
        h = h48(term)
        m = self.m
        nb = m["nb"]
        kb = key_bytes(nb)
        b = (h * nb) >> 48
        page = self.rd(m["o_dict"] + b * PAGE, PAGE)
        cnt = struct.unpack_from("<H", page, 0)[0]
        key = h.to_bytes(6, "big")[6 - kb:]
        o = 2
        for _ in range(cnt):
            w = struct.unpack_from("<I", page, o + kb)[0]
            hit = page[o:o + kb] == key
            o += kb + 4
            if w >> 24:
                if hit:
                    return (1, w & 0xFFFFFF, w >> 24)
            else:
                if hit:
                    return (w, int.from_bytes(page[o:o + 5], "little"), 0)
                o += 5
        return None

    def directory(self, df, off):
        nblk = (df + 127) // 128
        raw = self.rd(self.m["o_post"] + off, nblk * 6)
        lasts, lens = [], []
        for i in range(nblk):
            a, ln = struct.unpack_from("<IH", raw, i * 6)
            lasts.append(a)
            lens.append(ln)
        starts = [0]
        for ln in lens:
            starts.append(starts[-1] + ln)
        return lasts, lens, starts

    def single(self, df, off):
        base = self.m["o_post"] + off
        ln = struct.unpack("<H", self.rd(base, 2))[0]
        return decode_block(self.rd(base + 2, ln), df, 0)

    def full_list(self, ent):
        df, off, imp = ent
        if df == 1:
            return {off: imp}
        if df <= 128:
            return dict(zip(*self.single(df, off)))
        base = self.m["o_post"] + off
        lasts, lens, starts = self.directory(df, off)
        nblk = len(lasts)
        data = self.rd(base + nblk * 6, starts[-1])
        out = {}
        prev = 0
        for i in range(nblk):
            n = min(128, df - i * 128)
            ids, im = decode_block(data[starts[i]:starts[i + 1]], n, prev)
            prev = lasts[i]
            out.update(zip(ids, im))
        return out

    def probe(self, ent, cands):
        df, off, imp = ent
        if df == 1:
            return {off: imp} if off in cands else {}
        if df <= 128:
            full = self.full_list(ent)
            return {d: full[d] for d in cands if d in full}
        lasts, lens, starts = self.directory(df, off)
        nblk = len(lasts)
        base = self.m["o_post"] + off + nblk * 6
        need = collections.OrderedDict()
        for d in cands:
            i = bisect.bisect_left(lasts, d)
            if i < nblk:
                need[i] = 1
        out = {}
        for i in need:
            n = min(128, df - i * 128)
            ids, im = decode_block(self.rd(base + starts[i], lens[i]), n, lasts[i - 1] if i else 0)
            for d, q in zip(ids, im):
                if d in cands:
                    out[d] = q
        return out

    def doc(self, d):
        o = self.m["o_docs"] + d * DOC.size
        pg = o // PAGE
        buf = self.pages.get(pg)
        if buf is None:
            buf = self.pages[pg] = (pg * PAGE, self.rd(pg * PAGE, PAGE + DOC.size))
        return DOC.unpack_from(buf[1], o - buf[0])

    def string(self, base, n, i):
        a, b = struct.unpack("<II", self.rd(base + 4 * i, 8))
        return self.rd(base + 4 * (n + 1) + a, b - a).decode("utf-8", "surrogatepass")

    def fblock(self, blk):
        c = self.fcache.get(blk)
        if c is None:
            if self.toffs is None:
                nblk = (self.m["ndocs"] + PREV_N - 1) // PREV_N
                self.toffs = struct.unpack("<%dI" % (nblk + 1), self.rd(self.m["o_toffs"], 4 * (nblk + 1)))
            a, b = self.toffs[blk], self.toffs[blk + 1]
            c = fwd_split(zlib.decompress(self.rd(self.m["o_tdata"] + a, b - a)))
            if len(self.fcache) > FCACHE_MAX:
                self.fcache.clear()
            self.fcache[blk] = c
        return c

    def full_arrays(self, ent):
        """The whole list as (doc ids u32, impacts u8), ids ascending."""
        df, off, imp = ent
        if df == 1:
            return array.array("I", (off,)), bytearray((imp,))
        if df <= 128:
            ids, im = self.single(df, off)
            return array.array("I", ids), bytearray(im)
        base = self.m["o_post"] + off
        lasts, lens, starts = self.directory(df, off)
        nblk = len(lasts)
        data = self.rd(base + nblk * 6, starts[-1])
        oi, om = array.array("I"), bytearray()
        prev = 0
        for i in range(nblk):
            n = min(128, df - i * 128)
            ids, im = decode_block(data[starts[i]:starts[i + 1]], n, prev)
            prev = lasts[i]
            oi.extend(ids)
            om.extend(im)
        return oi, om

    def probe_arrays(self, ent, ids, imps, sc, wd, w):
        """The candidates (ids ascending) holding this word, with score + w * impact; a candidate's score is
        wd * imps[j] while sc is None. Same values, same order as best.py's dict probe."""
        df, off, imp = ent
        oi, osc = array.array("I"), array.array("d")

        def take(j, q):
            s = wd * imps[j] if sc is None else sc[j]
            oi.append(ids[j])
            osc.append(s + w * q)

        if df == 1:
            j = bisect.bisect_left(ids, off)
            if j < len(ids) and ids[j] == off:
                take(j, imp)
            return oi, osc
        if df <= 128:
            bd = dict(zip(*self.single(df, off), strict=True))
            for j in range(len(ids)):
                q = bd.get(ids[j])
                if q is not None:
                    take(j, q)
            return oi, osc
        lasts, lens, starts = self.directory(df, off)
        nblk = len(lasts)
        base = self.m["o_post"] + off + nblk * 6
        j, n = 0, len(ids)
        while j < n:
            i = bisect.bisect_left(lasts, ids[j])
            if i >= nblk:
                break
            k = bisect.bisect_right(ids, lasts[i], j)
            bids, bim = decode_block(self.rd(base + starts[i], lens[i]), min(128, df - i * 128),
                                     lasts[i - 1] if i else 0)
            bd = dict(zip(bids, bim, strict=True))
            for jj in range(j, k):
                q = bd.get(ids[jj])
                if q is not None:
                    take(jj, q)
            j = k
        return oi, osc

    def load_toffs(self):
        if self.toffs is None:
            nblk = (self.m["ndocs"] + PREV_N - 1) // PREV_N
            self.toffs = struct.unpack("<%dI" % (nblk + 1), self.rd(self.m["o_toffs"], 4 * (nblk + 1)))

    def fblock_once(self, blk):
        """One forward block, read and split, not kept: the rerank streams blocks so memory stays bounded."""
        a, b = self.toffs[blk], self.toffs[blk + 1]
        return fwd_split(zlib.decompress(self.rd(self.m["o_tdata"] + a, b - a)))

    def fwd(self, d):
        """The doc's fingerprint string (its first MAXTOK tokens, fpw bytes each)."""
        return self.fblock(d // PREV_N)[d % PREV_N]

    def preview(self, d):
        blk = d // PREV_N
        a, b = struct.unpack("<II", self.rd(self.m["o_poffs"] + 4 * blk, 8))
        return json.loads(pu(self.rd(self.m["o_pdata"] + a, b - a)))[d % PREV_N]


def envf(name, default):
    v = os.environ.get(name)
    return float(v) if v not in (None, "") else default


def occs(b, f):
    """Token indices where fingerprint f (1 or 2 bytes) occurs in the forward string b, aligned to its width."""
    u = len(f)
    out = []
    i = b.find(f)
    while i >= 0:
        if u == 1 or not i & 1:
            out.append(i // u)
        i = b.find(f, i + 1)
    return out


def has_run(b, pat, u):
    i = b.find(pat)
    while i >= 0:
        if u == 1 or not i & 1:
            return True
        i = b.find(pat, i + 1)
    return False


def evidence(fw, fps, win, decay, wp, wc):
    """Word-order evidence in [0, 1] of one doc: pairs of consecutive query words (in query order, at most `win`
    tokens apart) and the full chain, each worth 1 / (1 + decay * extra distance)."""
    n = len(fps)
    oc = [occs(fw, f) for f in fps]
    pe = 0.0
    for k in range(n - 1):
        a, nx = oc[k], oc[k + 1]
        best = None
        for p in a:
            i = bisect.bisect_right(nx, p)
            if i < len(nx):
                g = nx[i] - p
                if g <= win and (best is None or g < best):
                    best = g
                    if g == 1:
                        break
        if best is not None:
            pe += 1.0 / (1.0 + decay * (best - 1))
    ce = 0.0
    if n > 2:
        best = None
        for p0 in oc[0]:
            cur = p0
            for k in range(1, n):
                i = bisect.bisect_right(oc[k], cur)
                if i == len(oc[k]) or oc[k][i] - cur > win:
                    break
                cur = oc[k][i]
            else:
                if best is None or cur - p0 < best:
                    best = cur - p0
        if best is not None:
            ce = 1.0 / (1.0 + decay * (best - (n - 1)))
    den = wp * (n - 1) + (wc if n > 2 else 0.0)
    return (wp * pe + wc * ce) / den if den else 0.0


# ------------------------------------------------------------------ query syntax (r4-query-ops)
# Matches `cass search --mode lexical` as its --dry-run --explain reports it: terms and "phrases" joined by
# implicit AND; AND, OR, NOT in any case; a leading - on a term, phrase or group means NOT; ( ) group; precedence
# NOT > AND > OR ("a b OR c d" is "(a b) OR (c d)"); a * inside a term is a wildcard (prefix foo*, suffix *foo,
# substring *foo*, complex f*o). A hyphen inside a word is not an operator (zorbax-quuxel stays one run, which
# splits into the words zorbax and quuxel exactly as before). A query with none of OR/AND/NOT/-x/* takes the
# unchanged r4-ranking path, so its output is byte-identical to best.py.

WORDRX = re.compile(r"(?:[^\W_]|\*)+")
UPPER_OPS = os.environ.get("SESSION_OPS_UPPERCASE_ONLY", "1") != "0"   # lowercase and/or/not stay words (as in format 2); 0 reads them in any case, as cass does
WILD_MAX = int(os.environ.get("SESSION_WILD_MAX", "20000"))     # expansions kept per wildcard term


def lex_query(q):
    """-> (tokens, syntax). Token: "(" ")" ("op", "and"|"or"|"not") ("phrase", [words]) ("run", text)."""
    toks = []
    syntax = False
    i, n = 0, len(q)
    while i < n:
        c = q[i]
        if c.isspace():
            i += 1
        elif c == "(" or c == ")":
            toks.append(c)
            i += 1
        elif c == '"':
            j = q.find('"', i + 1)
            j = n if j < 0 else j
            toks.append(("phrase", TOKEN.findall(q[i + 1:j].lower())))
            i = j + 1
        elif c == "-" and (i == 0 or q[i - 1].isspace() or q[i - 1] in "(") and i + 1 < n and (q[i + 1] in '"(*' or TOKEN.match(q, i + 1)):
            toks.append(("op", "not"))
            syntax = True
            i += 1
        else:
            j = i
            while j < n and not q[j].isspace() and q[j] not in '"()':
                j += 1
            run = q[i:j]
            i = j
            if run in ("AND", "OR", "NOT") or (run.lower() in ("and", "or", "not") and not UPPER_OPS):
                toks.append(("op", run.lower()))
                syntax = True
            else:
                toks.append(("run", run.lower()))
                if "*" in run:
                    syntax = True
    return toks, syntax


def parse_query(toks, info=None):
    """Token list -> tree: ("t", w) ("p", [w]) ("w", pattern) ("and", [..]) ("or", [..]) ("not", x), or None."""
    pos = [0]
    info = {} if info is None else info
    info.setdefault("ops", [])
    info.setdefault("implicit", False)

    def note(op):
        if op not in info["ops"]:
            info["ops"].append(op)

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def is_op(t, name):
        return isinstance(t, tuple) and t[0] == "op" and t[1] == name

    def mk(kind, items):
        items = [x for x in items if x is not None]
        flat = []
        for x in items:
            flat.extend(x[1] if x[0] == kind else [x])
        if not flat:
            return None
        return flat[0] if len(flat) == 1 else (kind, flat)

    def p_or():
        parts = [p_and()]
        while is_op(peek(), "or"):
            pos[0] += 1
            note("OR")
            parts.append(p_and())
        return mk("or", parts)

    def p_and():
        items = []
        explicit = False
        while True:
            t = peek()
            if t is None or t == ")" or is_op(t, "or"):
                break
            if is_op(t, "and"):
                pos[0] += 1
                note("AND")
                explicit = True
                continue
            if items and not explicit:
                info["implicit"] = True
            explicit = False
            items.append(p_unary())
        return mk("and", items)

    def p_unary():
        t = peek()
        if is_op(t, "not"):
            pos[0] += 1
            note("NOT")
            x = p_unary()
            return None if x is None else ("not", x)
        return p_atom()

    def p_atom():
        t = peek()
        if t is None or t == ")" or (isinstance(t, tuple) and t[0] == "op"):
            return None                      # a dangling operator: leave the token for the level that owns it
        pos[0] += 1
        if t == "(":
            x = p_or()
            if peek() == ")":
                pos[0] += 1
            return x
        if t[0] == "phrase":
            w = t[1]
            return None if not w else (("t", w[0]) if len(w) == 1 else ("p", w))
        if t[0] == "run":
            parts = []
            for piece in WORDRX.findall(t[1]):
                if "*" in piece:
                    if piece.strip("*"):
                        parts.append(("w", piece))
                else:
                    parts.append(("t", piece))
            return mk("and", parts)
        return None

    out = []
    while pos[0] < len(toks):
        out.append(p_or())
        if pos[0] < len(toks) and toks[pos[0]] == ")":
            pos[0] += 1
    return mk("and", out)



def render_tree(x):
    k = x[0]
    if k == "t" or k == "w":
        return x[1]
    if k == "p":
        return '"%s"' % " ".join(x[1])
    if k == "not":
        r = render_tree(x[1])
        return "NOT " + (r if x[1][0] not in ("and", "or") else "(" + r + ")")
    sep = " AND " if k == "and" else " OR "
    return sep.join("(" + render_tree(c) + ")" if c[0] in ("and", "or") and c[0] != k else render_tree(c) for c in x[1])


def wild_kind(pat):
    lead, trail = pat.startswith("*"), pat.endswith("*")
    mid = "*" in pat.strip("*")
    if mid:
        return "complex (*)"
    if lead and trail:
        return "substring (*)"
    return "suffix (*)" if lead else "prefix (*)"


def explain(q):
    """What `cass search --dry-run --explain` reports for q (fields seen on cass 0.11.0), from this file's parser."""
    toks, _ = lex_query(q)
    info = {}
    tree = parse_query(toks, info)
    terms, phrases = [], []

    def walk(x, neg):
        k = x[0]
        if k == "t":
            terms.append({"text": x[1], "negated": neg, "subterms": [{"text": x[1], "pattern": "exact"}]})
        elif k == "w":
            terms.append({"text": x[1], "negated": neg, "subterms": [{"text": x[1], "pattern": wild_kind(x[1])}]})
        elif k == "p":
            phrases.append(" ".join(x[1]))
        elif k == "not":
            walk(x[1], not neg)
        else:
            for c in x[1]:
                walk(c, neg)

    if tree is not None:
        walk(tree, False)
    kinds = [t["subterms"][0]["pattern"] for t in terms]
    wilds = [k for k in kinds if k != "exact"]
    ops = info["ops"]
    n_items = len(terms) + len(phrases)
    qtype = "wildcard" if wilds else "boolean" if ops else "simple"
    leading = any(k.startswith(("suffix", "substring")) for k in wilds)
    if n_items > 1 or ops:
        strategy = "boolean_combination"
    else:
        strategy = "regex_scan" if leading else "edge_ngram"
    warnings = []
    if leading:
        warnings.append("Leading wildcards (*foo) require regex scan and may be slow on large indexes")
    cost = "high" if leading else "medium" if ("OR" in ops or n_items > 2 or wilds) else "low"
    return {"original_query": q, "parsed": {"terms": terms, "phrases": phrases, "operators": [o for o in ops],
            "implicit_and": info["implicit"], "structure": "" if tree is None else render_tree(tree)},
            "query_type": qtype, "index_strategy": strategy, "wildcard_applied": False, "estimated_cost": cost,
            "warnings": warnings}


def plain_shape(tree):
    """Tree of terms, phrases and negated terms/phrases under one AND -> (words, phrases, negs), else None."""
    items = tree[1] if tree[0] == "and" else [tree]
    words, phrases, negs = [], [], []
    for x in items:
        if x[0] == "t":
            if x[1] not in words:
                words.append(x[1])
        elif x[0] == "p":
            phrases.append(x[1])
            for w in x[1]:
                if w not in words:
                    words.append(w)
        elif x[0] == "not" and x[1][0] in ("t", "p"):
            negs.append(x[1])
        else:
            return None
    return words, phrases, negs


class Gen:
    """Evaluates a query tree segment by segment: {doc: score} with BM25 impacts summed over the matched terms."""

    def __init__(self, segs, fpw, mask):
        self.segs, self.fpw, self.mask = segs, fpw, mask
        self.total = sum(s.m["ndocs"] for s in segs)
        self.ents, self.idfs, self.exps, self.truncated = {}, {}, {}, False

    def ent(self, si, w):
        k = (si, w)
        if k not in self.ents:
            self.ents[k] = self.segs[si].lookup(w)
        return self.ents[k]

    def df(self, w):
        return sum(e[0] for e in (self.ent(si, w) for si in range(len(self.segs))) if e)

    def idf(self, w):
        v = self.idfs.get(w)
        if v is None:
            d = self.df(w)
            v = self.idfs[w] = math.log(1 + (self.total - d + 0.5) / (d + 0.5))
        return v

    def expand(self, pat):
        if pat not in self.exps:
            parts = pat.split("*")
            terms = set()
            for s in self.segs:
                if not s.m.get("o_vocab"):
                    sys.stderr.write("wildcard queries need the term vocabulary this index was built without: the index has to be built again\n")
                    sys.exit(5)
                got, trunc = s.vocab().expand(parts, WILD_MAX)
                terms.update(got)
                self.truncated |= trunc
            ts = sorted(terms)
            if len(ts) > WILD_MAX:
                ts, self.truncated = ts[:WILD_MAX], True
            self.exps[pat] = ts
        return self.exps[pat]

    def term(self, si, w, cands):
        e = self.ent(si, w)
        if e is None:
            return {}
        seg = self.segs[si]
        got = seg.full_list(e) if cands is None else seg.probe(e, cands)
        i = self.idf(w)
        return {d: i * q for d, q in got.items()}

    def phrase_bytes(self, words):
        return b"".join((h48(t) & self.mask).to_bytes(self.fpw, "little") for t in words)

    def ev(self, node, si, cands):
        k = node[0]
        if k == "t":
            return self.term(si, node[1], cands)
        if k == "p":
            words = sorted(set(node[1]), key=self.df)
            cur = None
            for w in words:
                r = self.term(si, w, cands if cur is None else cur)
                cur = r if cur is None else {d: s + r[d] for d, s in cur.items() if d in r}
                if not cur:
                    return {}
            pb, seg = self.phrase_bytes(node[1]), self.segs[si]
            return {d: s for d, s in cur.items() if has_run(seg.fwd(d), pb, self.fpw)}
        if k == "w":
            out = {}
            for t in self.expand(node[1]):
                for d, s in self.term(si, t, cands).items():
                    if s > out.get(d, 0.0):
                        out[d] = s
            return out
        if k == "or":
            out = {}
            for c in node[1]:
                for d, s in self.ev(c, si, cands).items():
                    out[d] = out.get(d, 0.0) + s
            return out
        if k == "and":
            pos = [c for c in node[1] if c[0] != "not"]
            neg = [c[1] for c in node[1] if c[0] == "not"]
            if not pos:
                return {}
            pos.sort(key=lambda c: self.df(c[1]) if c[0] == "t" else 1 << 60)
            cur = None
            for c in pos:
                r = self.ev(c, si, cands if cur is None else cur)
                cur = r if cur is None else {d: s + r[d] for d, s in cur.items() if d in r}
                if not cur:
                    return {}
            for c in neg:
                r = self.ev(c, si, cur)
                cur = {d: s for d, s in cur.items() if d not in r}
            return cur
        if k == "not":
            r = self.ev(node[1], si, cands)
            universe = cands if cands is not None else range(self.segs[si].m["ndocs"])
            return {d: 0.0 for d in universe if d not in r}
        raise ValueError(k)


def drop_negated(cand, segs, negs, words_unused, gen):
    """Remove from cand [(score, si, d)] every doc matching a negated term or phrase."""
    by = collections.defaultdict(dict)
    for _, si, d in cand:
        by[si][d] = 1
    gone = set()
    for si, docs in by.items():
        for n in negs:
            for d in gen.ev(n, si, docs):
                gone.add((si, d))
    return [c for c in cand if (c[1], c[2]) not in gone]


def or_children(tree):
    """Top-level OR of terms, phrases and ANDs of those -> the child nodes, else None (the generic Gen path)."""
    if tree[0] != "or":
        return None
    for c in tree[1]:
        if c[0] in ("t", "p"):
            continue
        if c[0] == "and" and all(x[0] in ("t", "p") for x in c[1]):
            continue
        return None
    return tree[1]


def _merge_add(ia, sa, ib, sb):
    """ib is a subset of ia (both ascending): the ids of ib with sa + sb, in ib order."""
    oi, os_ = array.array("I"), array.array("d")
    j = 0
    for d, s in zip(ib, sb):
        j = bisect.bisect_left(ia, d, j)
        oi.append(d)
        os_.append(sa[j] + s)
        j += 1
    return oi, os_


def _upper_bound_suffixes(bounds, order):
    """Conservative suffix sums of nonnegative child score bounds in enumeration order."""
    suffix = [0.0] * (len(order) + 1)
    for pos in range(len(order) - 1, -1, -1):
        bound, tail = bounds[order[pos]], suffix[pos + 1]
        total = bound + tail
        # A rounded-down upper bound could discard a winner. Adding zero is already exact.
        suffix[pos] = math.nextafter(total, math.inf) if bound and tail else total
    return suffix


class FastOr:
    """Gen's answer for a top-level OR, in Gen's exact order, without holding whole posting lists as dicts.

    The order Gen sorts to is (-score, segment, position in the OR's insertion dict); the position is (first child that
    holds the doc, doc id). Scores are summed in the order Gen sums them. Compact arrays replace the dicts; a top-K
    MaxScore pass (per-term upper bound idf * QMAX; docs first seen at a child need score + the later children's bounds
    to reach the K-th best partial score) decides which docs can matter; the survivors are scored exactly and
    streamed in order, phrase checks done lazily in that order, a batch at a time. While the Emitter is not done
    and a round cut candidates, K at least doubles for the next round."""

    EPS = 1e-9

    def __init__(self, gen, segs, kids, fpw, mask):
        self.g, self.segs, self.kids, self.fpw, self.mask = gen, segs, kids, fpw, mask
        self.m = len(kids)
        self.pbs = []
        for c in kids:
            if c[0] == "p":
                self.pbs.append([gen.phrase_bytes(c[1])])
            elif c[0] == "and":
                self.pbs.append([gen.phrase_bytes(x[1]) for x in c[1] if x[0] == "p"])
            else:
                self.pbs.append([])
        self.unc = [bool(p) for p in self.pbs]
        self.ubs = [self.ub(c) for c in kids]
        self.vres = {}
        self.stats = {"rounds": 0, "survivors": 0, "verified": 0, "blocks": 0, "enumerated": 0}

    def ub(self, c):
        g = self.g
        if c[0] == "t":
            return g.idf(c[1]) * QMAX
        if c[0] == "p":
            return sum(g.idf(w) for w in set(c[1])) * QMAX
        return sum(self.ub(x) for x in c[1])

    def t_full(self, si, w):
        e = self.g.ent(si, w)
        if e is None:
            return array.array("I"), array.array("d")
        ids, imps = self.segs[si].full_arrays(e)
        i = self.g.idf(w)
        return ids, array.array("d", [i * q for q in imps])

    def t_probe(self, si, w, ids):
        e = self.g.ent(si, w)
        if e is None or not len(ids):
            return array.array("I"), array.array("d")
        return self.segs[si].probe_arrays(e, ids, bytearray(len(ids)), None, 0.0, self.g.idf(w))

    def p_struct(self, si, words, cands):
        cur = None
        for w in sorted(set(words), key=self.g.df):
            if cur is None:
                cur = self.t_full(si, w) if cands is None else self.t_probe(si, w, cands)
            else:
                r = self.t_probe(si, w, cur[0])
                cur = _merge_add(cur[0], cur[1], r[0], r[1])
            if not len(cur[0]):
                return cur
        return cur

    def child_struct(self, si, c, cands):
        """(ids ascending, scores) of the docs holding every word of the child (phrases not checked)."""
        if c[0] == "t":
            return self.t_full(si, c[1]) if cands is None else self.t_probe(si, c[1], cands)
        if c[0] == "p":
            return self.p_struct(si, c[1], cands)
        cur = None
        for x in sorted(c[1], key=lambda x: self.g.df(x[1]) if x[0] == "t" else 1 << 60):
            if cur is None:
                cur = self.child_struct(si, x, cands)
            else:
                r = self.child_struct(si, x, cur[0])
                cur = _merge_add(cur[0], cur[1], r[0], r[1])
            if not len(cur[0]):
                return cur
        return cur

    def survivors(self, K):
        eps, g = self.EPS, self.g
        order = sorted(range(self.m), key=lambda i: -self.ubs[i])
        suffix = _upper_bound_suffixes(self.ubs, order)
        acc, unc = {}, {}
        theta = -math.inf
        excl = False
        pos = 0
        any_unc = False
        while pos < len(order):
            ci = order[pos]
            rem = suffix[pos + 1]
            thr = theta - eps * max(1.0, abs(theta))
            if suffix[pos] < thr:
                excl = True
                break
            u = self.unc[ci]
            any_unc |= u
            for si in range(len(self.segs)):
                ids, sc = self.child_struct(si, self.kids[ci], None)
                self.stats["enumerated"] += len(ids)
                if not len(ids):
                    continue
                if not u and len(sc) >= K:
                    ts = heapq.nlargest(K, sc)[-1]
                    thr = max(thr, ts - eps * max(1.0, abs(ts)))
                adm = thr - rem
                base = si << 32
                for d, s in zip(ids, sc):
                    k = base | d
                    v = acc.get(k)
                    if v is not None:
                        acc[k] = v + s
                        if u:
                            unc[k] = unc.get(k, 0.0) + s
                    elif s >= adm:
                        acc[k] = s
                        if u:
                            unc[k] = s
                    else:
                        excl = True
            theta = max(theta, self.kth(acc, unc, K))
            if theta != -math.inf and len(acc) > 2 * K:       # docs that cannot reach theta even with every later child
                t2 = theta - eps * max(1.0, abs(theta))
                n0 = len(acc)
                acc = {k: v for k, v in acc.items() if v + rem >= t2}
                if len(acc) < n0:
                    excl = True
                    unc = {k: v for k, v in unc.items() if k in acc}
            pos += 1
        rest = order[pos:]
        if rest and acc:
            thr = theta - eps * max(1.0, abs(theta))
            rub = suffix[pos]
            n0 = len(acc)
            acc = {k: v for k, v in acc.items() if v + rub >= thr}
            unc = {k: v for k, v in unc.items() if k in acc}
            excl |= len(acc) < n0
            by = collections.defaultdict(list)
            for k in acc:
                by[k >> 32].append(k & 0xFFFFFFFF)
            for ci in rest:
                u = self.unc[ci]
                any_unc |= u
                for si, ids in by.items():
                    ids.sort()
                    rid, rsc = self.child_struct(si, self.kids[ci], array.array("I", ids))
                    base = si << 32
                    for d, s in zip(rid, rsc):
                        k = base | d
                        acc[k] += s
                        if u:
                            unc[k] = unc.get(k, 0.0) + s
            theta = max(theta, self.kth(acc, unc, K))
        thr = theta - eps * max(1.0, abs(theta))
        keep = [k for k, v in acc.items() if v >= thr]
        excl |= len(keep) < len(acc)
        return keep, thr, theta, excl

    @staticmethod
    def kth(acc, unc, K):
        if len(acc) < K:
            return -math.inf
        vals = acc.values() if not unc else [v - unc.get(k, 0.0) for k, v in acc.items()]
        return heapq.nlargest(K, vals)[-1]

    def stream(self, K):
        """-> (generator of (si, d) in Gen's order, state); state['exhausted'] is True when nothing was cut."""
        keep, thr, theta, excl = self.survivors(K)
        self.stats["rounds"] += 1
        self.stats["survivors"] = len(keep)
        state = {"exhausted": not excl}
        by = collections.defaultdict(list)
        for k in keep:
            by[k >> 32].append(k & 0xFFFFFFFF)
        del keep
        res = [dict() for _ in range(self.m)]
        exact, firstc, pend = {}, {}, set()
        for si, ids in by.items():
            ids.sort()
            S = array.array("I", ids)
            for ci in range(self.m):
                rid, rsc = self.child_struct(si, self.kids[ci], S)
                res[ci][si] = (rid, rsc)
                base = si << 32
                u = self.unc[ci]
                for d, s in zip(rid, rsc):
                    k = base | d
                    v = exact.get(k)
                    if v is None:
                        exact[k] = 0.0 + s
                        firstc[k] = ci
                    else:
                        exact[k] = v + s
                    if u:
                        pend.add(k)
        heap = []
        for k, v in exact.items():
            if k in pend:
                r = self.vres.get(k, False)
                if r is None:
                    continue
                if r:
                    heap.append((-r[0], k >> 32, r[1], k & 0xFFFFFFFF, False))
                    continue
            heap.append((-v, k >> 32, firstc[k], k & 0xFFFFFFFF, k in pend))
        del exact, firstc
        heapq.heapify(heap)
        return self.run(heap, res, pend, thr, theta), state

    def run(self, heap, res, pend, thr, theta):
        segs, fpw = self.segs, self.fpw
        for seg in segs:
            seg.load_toffs()
        pool = concurrent.futures.ThreadPoolExecutor(PREFETCH_THREADS) if PREFETCH_THREADS > 1 else None
        step = BATCH0
        try:
            while heap:
                top = heap[0]
                if theta != -math.inf and -top[0] < thr:
                    return
                if not top[4]:
                    heapq.heappop(heap)
                    yield top[1], top[3]
                    continue
                batch = [heapq.heappop(heap)]
                while heap and len(batch) < step and heap[0][4] and not (theta != -math.inf and -heap[0][0] < thr):
                    batch.append(heapq.heappop(heap))
                step = min(2 * step, BATCH_MAX)
                need = sorted({(it[1], it[3] // PREV_N) for it in batch})
                self.stats["blocks"] += len(need)
                got = pool.map(lambda sb: segs[sb[0]].fblock_once(sb[1]), need) if pool and len(need) > 1 else \
                    (segs[sb[0]].fblock_once(sb[1]) for sb in need)
                blocks = dict(zip(need, got, strict=True))
                for _, si, _fc, d, _p in batch:
                    fw = blocks[(si, d // PREV_N)][d % PREV_N]
                    score, first = 0.0, None
                    for ci in range(self.m):
                        rid, rsc = res[ci].get(si, (None, None))
                        if rid is None:
                            continue
                        j = bisect.bisect_left(rid, d)
                        if j >= len(rid) or rid[j] != d:
                            continue
                        if self.unc[ci] and not all(has_run(fw, pb, fpw) for pb in self.pbs[ci]):
                            continue
                        score += rsc[j]
                        if first is None:
                            first = ci
                    self.stats["verified"] += 1
                    self.vres[(si << 32) | d] = None if first is None else (score, first)
                    if first is not None:
                        heapq.heappush(heap, (-score, si, first, d, False))
        finally:
            if pool:
                pool.shutdown()


def fast_generic(gen, segs, kids, limit, out, fpw, mask):
    fo = FastOr(gen, segs, kids, fpw, mask)
    K = int(os.environ.get("SESSION_GEN_K") or 0) or 8 * limit + 1024      # SESSION_GEN_K: test knob (first round's K)
    n_fed = 0
    while True:
        it, state = fo.stream(K)
        i = 0
        for si, d in it:
            i += 1
            if i <= n_fed:
                continue
            n_fed += 1
            out.feed(si, d)
            if out.done:
                break
        it.close()
        if out.done or state["exhausted"]:
            break
        K = max(2 * K, int(1.3 * n_fed * limit / max(1, len(out.rows))))
    if os.environ.get("SESSION_PROX_STATS") == "1":
        print(json.dumps(dict(fo.stats, K=K, fed=n_fed)), file=sys.stderr)
    out.flush()


def query(index_dir, limit, q, group_by="session"):
    """SESSION_RANK=bm25 ranks as format 2 does. SESSION_RANK=prox (default) re-ranks the best
    SESSION_PROX_TOPN (default 20000) AND candidates by word order, read from the forward store. Knobs, all read
    here (no rebuild): SESSION_PROX_W max tokens between consecutive query words (32); SESSION_PROX_DECAY loss per
    extra token of distance (0.15); SESSION_PROX_PAIR and SESSION_PROX_CHAIN weights of the pair and full-chain
    parts (1, 1); SESSION_PROX_MODE add (score + BONUS * unit * E) or first (default: sort by E rounded to 3 places, then score);
    SESSION_PROX_BONUS (1.0); unit = sum of idf * (QMAX + 1) / 2. A quoted run of two or more words keeps only
    docs holding it adjacent and in order, in both modes. Query syntax with OR, AND, NOT, -x or * (see lex_query)
    is evaluated by Gen and ranked by summed BM25 impacts. A query that is a top-level OR of words, quoted phrases
    and ANDs of those takes FastOr instead: the same output in the same order, from compact arrays and a top-K
    MaxScore pass rather than whole posting lists, with phrases checked lazily. SESSION_GEN_SHIPPED=1 sends it
    through Gen as before; SESSION_GEN_K sets FastOr's first-round K (default 8 * limit + 1024), a test knob;
    SESSION_PROX_STATS=1 prints FastOr's counters to stderr. Plus -x terms the AND path is kept, with the negated
    docs dropped before the re-rank. group_by "doc" prints every matching doc; "count" prints one line,
    {"counts": {file: matching docs}}, for the front end's --aggregate."""
    load_dict(index_dir)
    toks, syntax = lex_query(q)
    tree = parse_query(toks) if syntax else None
    shape = plain_shape(tree) if tree is not None else None
    negs = []
    generic = syntax and shape is None
    if syntax and shape is not None:
        words, phrw, negs = shape
        phrw = [p for p in phrw if len(p) > 1]
        if not words:
            return
    elif generic:
        words, phrw = [], []
    else:
        words = []
        for w in TOKEN.findall(q.lower()):
            if w not in words:
                words.append(w)
        if not words:
            return
        phrw = []
        for m_ in re.finditer(r'"([^"]*)"', q):
            pt = TOKEN.findall(m_.group(1).lower())
            if len(pt) > 1:
                phrw.append(pt)
    if generic and tree is None:
        return
    for attempt in range(6):
        try:
            man = read_manifest(index_dir)
            segs = [Seg(index_dir, m) for m in man["segs"]]
            break
        except FileNotFoundError:            # a merge committed and removed a segment under us
            if attempt == 5:
                raise
    fpw = man.get("fpw", 1)
    mask = 255 if fpw == 1 else 65535
    phr = [b"".join((h48(t) & mask).to_bytes(fpw, "little") for t in pt) for pt in phrw]
    gen = Gen(segs, fpw, mask)
    ok = {}                                  # (si, d) -> phrase test, for top docs whose forward string was read
    out = Emitter(segs, limit, group_by, phr, fpw, ok)
    if generic:
        kids = or_children(tree) if group_by != "count" and os.environ.get("SESSION_GEN_SHIPPED") != "1" else None
        if kids is not None:
            fast_generic(gen, segs, kids, limit, out, fpw, mask)
            return
        cand = []
        for si in range(len(segs)):
            cand.extend((s, si, d) for d, s in gen.ev(tree, si, None).items())
        cand.sort(key=lambda x: -x[0])
        if gen.truncated:
            sys.stderr.write("wildcard_truncated: a wildcard matched more than %d terms; the first %d in sorted order were used\n" % (WILD_MAX, WILD_MAX))
        for _, si, d in cand:
            out.feed(si, d)
            if out.done:
                break
        out.flush()
        return
    total = sum(s.m["ndocs"] for s in segs)
    ents = [[s.lookup(w) for w in words] for s in segs]
    dfs = [sum(e[i][0] for e in ents if e[i]) for i in range(len(words))]
    if not dfs or min(dfs) == 0:
        return
    idf = [math.log(1 + (total - d + 0.5) / (d + 0.5)) for d in dfs]
    ranked = Ranked()
    for si, seg in enumerate(segs):
        es = ents[si]
        if any(e is None for e in es):
            continue
        order = sorted(range(len(words)), key=lambda i: es[i][0])
        drv = order[0]
        ids, imps = seg.full_arrays(es[drv])
        sc = None                            # None: score = idf[drv] * imps[j], as best.py computes it
        for i in order[1:]:
            if not ids:
                break
            ids, sc = seg.probe_arrays(es[i], ids, imps, sc, idf[drv], idf[i])
            imps = None
        if ids:
            ranked.add(si, ids, imps, idf[drv], sc)
    if negs:
        ranked.drop(negs, gen)
    start = 0
    if os.environ.get("SESSION_RANK", "prox") == "prox" and len(words) > 1:
        topn = int(envf("SESSION_PROX_TOPN", 20000))
        win, decay = int(envf("SESSION_PROX_W", 32)), envf("SESSION_PROX_DECAY", 0.15)
        wp, wc = envf("SESSION_PROX_PAIR", 1.0), envf("SESSION_PROX_CHAIN", 1.0)
        bonus, first = envf("SESSION_PROX_BONUS", 1.0), os.environ.get("SESSION_PROX_MODE", "first") == "first"
        fps = [(h48(w) & mask).to_bytes(fpw, "little") for w in words]
        unit = sum(idf) * (QMAX + 1) / 2
        top = ranked.prefix(topn)
        keys = [None] * len(top)
        by_blk = collections.defaultdict(list)
        for k, (_, si, d) in enumerate(top):
            by_blk[(si, d // PREV_N)].append(k)
        for seg in segs:
            seg.load_toffs()
        pool = concurrent.futures.ThreadPoolExecutor(PREFETCH_THREADS) if PREFETCH_THREADS > 1 else None
        early = Emitter(segs, limit, group_by, phr, fpw, ok)
        stoppable = first and group_by != "count"
        pos, step, nread, stopped = 0, BATCH0, 0, False
        try:
            while pos < len(top):
                stop = min(len(top), pos + step)
                need = sorted({(top[k][1], top[k][2] // PREV_N) for k in range(pos, stop) if keys[k] is None})
                got = pool.map(lambda sb: segs[sb[0]].fblock_once(sb[1]), need) if pool and len(need) > 1 else \
                    (segs[sb[0]].fblock_once(sb[1]) for sb in need)
                for sb, blk in zip(need, got, strict=True):
                    for k in by_blk[sb]:          # every top candidate in this block, so no block is read twice
                        s, si, d = top[k]
                        fw = blk[d % PREV_N]
                        e = evidence(fw, fps, win, decay, wp, wc)
                        keys[k] = (round(e, 3), s) if first else s + bonus * unit * e
                        if phr:
                            ok[(si, d)] = all(has_run(fw, pb, fpw) for pb in phr)
                nread += len(need)
                if stoppable:                     # candidates at the top key, in candidate order, are the head of the
                    for k in range(pos, stop):    # final order: once they fill the output nothing later can enter it
                        if keys[k][0] == 1.0:
                            early.feed(top[k][1], top[k][2])
                    if early.done:
                        stopped = True
                        break
                pos = stop
                step = min(2 * step, BATCH_MAX)
        finally:
            if pool:
                pool.shutdown()
        if os.environ.get("SESSION_PROX_STATS") == "1":
            print(json.dumps({"topn": len(top), "evaluated": sum(k is not None for k in keys), "blocks_read": nread,
                              "stopped": stopped, "candidates": ranked.n}), file=sys.stderr)
        if stopped:
            early.flush()
            return
        head = [(keys[k], si, d) for k, (_, si, d) in enumerate(top)]
        if first:
            head.sort(key=lambda x: (-x[0][0], -x[0][1]))
        else:
            head.sort(key=lambda x: -x[0])
        for _, si, d in head:
            out.feed(si, d)
            if out.done:
                break
        start = len(top)
        if out.done or len(top) < topn:
            out.flush()
            return
    k = max(64, 2 * start)
    while not out.done:                      # the rest of the candidates, in growing prefixes of best.py's order
        chunk = ranked.prefix(k)
        for _, si, d in chunk[start:]:
            out.feed(si, d)
            if out.done:
                break
        if len(chunk) < k:
            break
        start, k = k, 8 * k
    out.flush()


class Ranked:
    """AND candidates per segment as parallel arrays, produced in best.py's order (score descending; equal scores in
    segment order, then doc id: what its stable sort of the per-segment lists gives) one prefix at a time."""

    def __init__(self):
        self.parts = []                      # (si, ids u32, imps u8 or None, w, scores f64 or None)
        self.n = 0

    def add(self, si, ids, imps, w, sc):
        self.parts.append((si, ids, imps, w, sc))
        self.n += len(ids)

    def prefix(self, k):
        """The first k candidates of the order, as (score, si, doc)."""
        if k <= 0 or not self.parts:
            return []
        if all(p[4] is None for p in self.parts):
            return self._by_level(k)
        assert all(p[4] is not None for p in self.parts)
        return self._by_threshold(k)

    def _by_level(self, k):
        """One word: score = w * level with the same w in every segment, so the order is level descending, then
        segment, then doc id."""
        out = []
        for lv in range(QMAX, -1, -1):
            pat = bytes((lv,))
            for si, ids, imps, w, _ in self.parts:
                s = w * lv
                j = imps.find(pat)
                while j >= 0:
                    out.append((s, si, ids[j]))
                    if len(out) >= k:
                        return out
                    j = imps.find(pat, j + 1)
        return out

    def _by_threshold(self, k):
        if self.n <= k:
            allc = [(sc[j], si, ids[j]) for si, ids, _, _, sc in self.parts for j in range(len(ids))]
            allc.sort(key=lambda x: -x[0])
            return allc
        t = heapq.nlargest(k, itertools.chain.from_iterable(p[4] for p in self.parts))[-1]
        gt, eq = [], []
        for si, ids, _, _, sc in self.parts:
            for j, v in enumerate(sc):
                if v > t:
                    gt.append((v, si, ids[j]))
                elif v == t and len(eq) < k:
                    eq.append((v, si, ids[j]))
        gt.sort(key=lambda x: -x[0])
        return gt + eq[:k - len(gt)]

    def drop(self, negs, gen):
        """Remove every candidate matching a negated term or phrase (the worker's drop_negated, on the arrays)."""
        parts, n = [], 0
        for si, ids, imps, w, sc in self.parts:
            docs = dict.fromkeys(ids)
            gone = set()
            for neg in negs:
                gone.update(gen.ev(neg, si, docs))
            if gone:
                keep = [j for j in range(len(ids)) if ids[j] not in gone]
                ids = array.array("I", (ids[j] for j in keep))
                imps = None if imps is None else bytearray(imps[j] for j in keep)
                sc = None if sc is None else array.array("d", (sc[j] for j in keep))
            if ids:
                parts.append((si, ids, imps, w, sc))
                n += len(ids)
        self.parts, self.n = parts, n


class Emitter:
    """The output filter of query(): skip dead docs, docs failing a quoted run, and groups already shown; stop after
    `limit` rows (a row is kept before the count is checked, as format 2 does). group_by "count" tallies matching
    docs per file prefix in first-seen order and never stops early; "doc" makes every doc its own group."""

    def __init__(self, segs, limit, group_by, phr, fpw, ok):
        self.segs, self.limit, self.group_by, self.phr, self.fpw, self.ok = segs, limit, group_by, phr, fpw, ok
        self.seen, self.rows, self.done = set(), [], False
        self.counts, self.prefixes = collections.Counter(), {}

    def feed(self, si, d):
        if self.done:
            return
        seg = self.segs[si]
        sess, fid, ln, bi, _ = seg.doc(d)
        if fid in seg.dead:
            return
        if self.phr:
            t = self.ok.get((si, d))
            if t is None:
                fw = seg.fwd(d)
                t = all(has_run(fw, pb, self.fpw) for pb in self.phr)
            if not t:
                return
        if self.group_by == "count":
            key = (si, fid)
            if key not in self.prefixes:
                self.prefixes[key] = seg.string(seg.m["o_files"], seg.m["nfiles"], fid).split("\0", 1)[-1]
            self.counts[self.prefixes[key]] += 1
            return
        sname = seg.string(seg.m["o_sess"], seg.m["nsess"], sess)
        if self.group_by == "session" and sname in self.seen:
            return
        entry = seg.string(seg.m["o_files"], seg.m["nfiles"], fid)
        parts = entry.split("\0", 1)
        prefix = parts[-1]
        group = parts[0] if self.group_by == "file" else sname
        if self.group_by == "doc":
            group = "%s:%d:%d" % (prefix, ln, bi)
        if group in self.seen:
            return
        self.seen.add(group)
        self.rows.append(json.dumps({"session": sname, "id": "%s:%d:%d" % (prefix, ln, bi), "preview": seg.preview(d)}))
        self.done = len(self.rows) >= self.limit

    def flush(self):
        for r in self.rows:
            print(r)
        if self.group_by == "count":
            print(json.dumps({"counts": self.counts}))


def main():
    cmd = sys.argv[1]
    if cmd in ("build", "update"):
        ingest(sys.argv[2], sys.argv[3])
    elif cmd == "remove":
        remove(sys.argv[2], sys.argv[3])
    elif cmd == "query":
        parser = argparse.ArgumentParser(prog="session-index-backend query")
        parser.add_argument("--group-by", choices=("session", "file", "doc", "count"), default="session")
        args = parser.parse_args(sys.argv[5:])
        query(sys.argv[2], int(sys.argv[3]), sys.argv[4], args.group_by)
    elif cmd == "explain":
        print(json.dumps(explain(sys.argv[2])))
    elif cmd == "check":
        read_manifest(sys.argv[2])
    else:
        sys.exit("unknown command")


if __name__ == "__main__":
    main()
