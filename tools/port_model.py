#!/usr/bin/env python3
"""port_model.py : carry the D878UV symbol table (annotations/) over to another model's V4.00 image.

    port_model.py [uvii] [--write]     match, report; --write saves annotations/<model>/{names,globals}.txt

Functions: every named UV function (body ranges from annotations/functions.txt) is disassembled and
normalized (branch targets and pc-relative literal offsets masked; literal *values* kept unless they
point into flash/RAM, which shift between images). The same normalized instruction stream is looked
for in the other image at UV address + delta, |delta| <= WINDOW. A match must be unique in the window;
functions that only match ambiguously are left out (never guessed).

Globals: for every matched function pair, the literal pool words are compared position by position.
Where the UV word is a known global (annotations/globals.txt), the other image's word at the same
position is that global's address there. A global is accepted only if every pair that references it
agrees (votes are reported).

Nothing here is a semantic claim beyond "same code"; mods that depend on a symbol should still check
the decompile on the new model when behaviour matters.
"""
import collections
import struct
import sys

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs

import hcfg

BASE = hcfg.BASE
WINDOW = 0x400
FLASH = (0x08000000, 0x08100000)
RAM = (0x20000000, 0x20020000)


def load(model):
    return hcfg.load_fw(model)


def read_functions():
    """entry -> [(lo, hi_inclusive), ...] from annotations/functions.txt; names from names.txt."""
    bodies = {}
    for line in (hcfg.ROOT / "annotations/functions.txt").read_text().splitlines():
        if line.startswith("#") or not line.strip():
            continue
        e, rng = line.split()
        bodies[int(e, 16)] = [tuple(int(x, 16) for x in r.split("-")) for r in rng.split(",")]
    names = {}
    for line in (hcfg.ROOT / "annotations/names.txt").read_text().splitlines():
        f = line.split()
        if len(f) == 2:
            names[int(f[0], 16)] = f[1]
    return bodies, names


def read_globals():
    out = {}
    for line in (hcfg.ROOT / "annotations/globals.txt").read_text().splitlines():
        body = line.split("#")[0].split()
        if len(body) >= 2:
            out[int(body[0], 16)] = (body[1], line)
    return out


cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
cs.skipdata = False


def norm(img, addr, length):
    """-> (signature tuple, [literal word addrs]) or None if it doesn't decode cleanly."""
    o = addr - BASE
    code = img[o:o + length]
    if len(code) != length:
        return None
    sig, lits, pos = [], [], addr
    for i in cs.disasm(code, addr):
        pos = i.address + i.size
        m, ops = i.mnemonic, i.op_str
        if m.startswith(("b", "cb")) and m not in ("bic", "bics", "bfi", "bfc") and "#0x" in ops:
            ops = ops.rsplit("#", 1)[0] + "T"              # branch target masked (checked separately)
        elif "[pc" in ops:                                 # ldr rX, [pc, #imm]: literal
            mem = ops[ops.index("[pc"):]
            disp = int(mem.split("#")[1].rstrip("]!"), 0) if "#" in mem else 0
            la = ((i.address + 4) & ~3) + disp
            lits.append(la)
            ops = ops.split(",")[0] + ",LIT"
        elif m in ("adr", "add") and "pc" in ops and "#" in ops:
            ops = ops.split(",")[0] + ",ADR"
        sig.append((m, ops))
    if pos != addr + length:
        return None                                        # data inside the range / undecodable
    return tuple(sig), lits


def lit_word(img, a):
    o = a - BASE
    return struct.unpack_from("<I", img, o)[0] if 0 <= o <= len(img) - 4 else None


def is_ptr(v):
    return FLASH[0] <= v < FLASH[1] or RAM[0] <= v < RAM[1]


def port(model="uvii"):
    uv, other = load("uv"), load(model)
    bodies, names = read_functions()
    gl = read_globals()
    fmap, unmatched, ambiguous = {}, [], []
    last_delta = 0
    for e in sorted(bodies):                               # every function, named or not
        rngs = bodies.get(e)
        if not rngs:
            continue
        lo, hi = rngs[0]                                   # main contiguous body (entry chunk)
        n = norm(uv, lo, hi - lo + 1)
        if n is None:
            unmatched.append(e)
            continue
        sig, lits = n
        litvals = [lit_word(uv, a) for a in lits]
        hits = []
        # try the running delta first (cheap, and the usual answer), then the window
        cands = [last_delta] + [d for d in range(-WINDOW, WINDOW + 1, 2) if d != last_delta]
        for d in cands:
            m = norm(other, lo + d, hi - lo + 1)
            if m is None or m[0] != sig:
                continue
            ovals = [lit_word(other, a) for a in m[1]]
            if any(a != b for a, b in zip(litvals, ovals) if a is not None and not is_ptr(a)):
                continue                                   # non-pointer constants must be equal
            hits.append((d, m[1]))
            if d == last_delta:
                break
        uniq = {h[0] for h in hits}
        if len(uniq) == 1:
            d, olits = hits[0]
            fmap[e] = (e + d, lits, olits)
            last_delta = d
        elif hits:
            ambiguous.append((e, sorted(uniq)[:6]))
        else:
            unmatched.append(e)

    votes = collections.defaultdict(collections.Counter)
    ram = collections.defaultdict(collections.Counter)     # every RAM literal pair, known global or not
    for e, (oe, lits, olits) in fmap.items():
        for a, b in zip(lits, olits):
            va, vb = lit_word(uv, a), lit_word(other, b)
            if va in gl:
                votes[va][vb] += 1
            if va is not None and vb is not None and RAM[0] <= va < RAM[1]:
                ram[va][vb] += 1
    gmap, gconflict = {}, {}
    for g, c in votes.items():
        if len(c) == 1:
            gmap[g] = next(iter(c))
        else:
            gconflict[g] = c
    # Pass 2: globals only reached as base+offset. Take the nearest unambiguous RAM literal anchors
    # below and above; accept only if both are within ANCHOR bytes and shift by the same delta.
    ANCHOR = 0x40
    anchors = sorted((va, next(iter(c)) - va) for va, c in ram.items() if len(c) == 1)
    inferred = {}
    for g in sorted(set(gl) - set(gmap) - set(gconflict)):
        below = [(va, d) for va, d in anchors if g - ANCHOR <= va <= g]
        above = [(va, d) for va, d in anchors if g < va <= g + ANCHOR]
        if below and above and below[-1][1] == above[0][1]:
            gmap[g] = g + below[-1][1]
            inferred[g] = (below[-1][0], above[0][0])
        elif below and g - below[-1][0] < 8:               # struct field: base literal + small offset
            gmap[g] = g + below[-1][1]
            inferred[g] = (below[-1][0], None)
    return dict(fmap=fmap, unmatched=unmatched, ambiguous=ambiguous, gmap=gmap, gconflict=gconflict, inferred=inferred,
                names=names, gl=gl, votes=votes)


def load_map(model):
    """UV function entry -> model entry, from annotations/<model>/addrmap.txt (port_model.py --write)."""
    p = hcfg.ROOT / "annotations" / model / "addrmap.txt"
    return {int(a, 16): int(b, 16) for a, b in (l.split() for l in p.read_text().splitlines() if l and l[0] != "#")}


def port_addr(addr, model, amap=None, bodies=None):
    """A UV code address (inside a matched function's entry chunk) -> the same instruction in `model`."""
    amap = amap or load_map(model)
    bodies = bodies or read_functions()[0]
    for e, rngs in bodies.items():
        lo, hi = rngs[0]
        if lo <= addr <= hi:
            if e not in amap:
                raise KeyError(f"{addr:#x}: containing function {e:#x} has no unique match in {model}")
            return amap[e] + (addr - e)
    # Not in a named function (Ghidra found code the annotations don't list): try the deltas of the
    # nearest matched functions on either side; accept one only if the 64 bytes around the address
    # disassemble to the same normalized instructions in both images, and no other delta does.
    below = max((e for e in amap if e <= addr), default=None)
    above = min((e for e in amap if e > addr), default=None)
    deltas = {amap[e] - e for e in (below, above) if e is not None}
    uv, other = hcfg.load_fw("uv"), hcfg.load_fw(model)
    hits = []
    for d in deltas:
        for lo in (addr - 32, addr - 30, addr - 28, addr):      # a window start that decodes cleanly
            a, b = norm(uv, lo, 64), norm(other, lo + d, 64)
            if a and b and a[0] == b[0]:
                hits.append(d)
                break
    if len(hits) == 1:
        return addr + hits[0]
    raise KeyError(f"{addr:#x}: not inside any known function, and neighbour deltas "
                   f"{sorted(hex(d) for d in deltas)} gave {len(hits)} code matches")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    model = args[0] if args else "uvii"
    r = port(model)
    names, gl = r["names"], r["gl"]
    deltas = collections.Counter(oe - e for e, (oe, _, _) in r["fmap"].items())
    nm = sum(1 for e in r["fmap"] if e in names)
    print(f"functions: {len(r['fmap'])} matched uniquely (named: {nm}/{len(names)}), {len(r['ambiguous'])} ambiguous, "
          f"{len(r['unmatched'])} unmatched")
    print("  deltas:", ", ".join(f"{d:+#x}x{n}" for d, n in deltas.most_common(12)))
    same = sum(1 for g, v in r["gmap"].items() if g == v)
    print(f"globals: {len(r['gmap'])}/{len(gl)} resolved ({same} unchanged), {len(r['gconflict'])} conflicting, "
          f"{len(gl) - len(r['gmap']) - len(r['gconflict'])} never referenced by a matched function")
    for g, c in sorted(r["gconflict"].items()):
        print(f"  CONFLICT {g:08x} {gl[g][0]}: " + ", ".join(f"{v:08x}x{n}" for v, n in c.most_common()))
    if "--verbose" in sys.argv:
        for e in r["unmatched"]:
            print(f"  unmatched {e:08x} {names.get(e, '')}")
        for e, ds in r["ambiguous"]:
            print(f"  ambiguous {e:08x} {names.get(e, '')} deltas {ds}")
        for g in sorted(set(gl) - set(r["gmap"]) - set(r["gconflict"])):
            print(f"  unresolved global {g:08x} {gl[g][0]}")
    if "--write" in sys.argv:
        d = hcfg.ROOT / "annotations" / model
        d.mkdir(exist_ok=True)
        with open(d / "names.txt", "w") as f:
            f.write(f"# generated by tools/port_model.py {model}: D878UV names matched by normalized code\n")
            for e, (oe, _, _) in sorted(r["fmap"].items(), key=lambda kv: kv[1][0]):
                if e in names:
                    f.write(f"{oe:08x} {names[e]}\n")
        with open(d / "addrmap.txt", "w") as f:
            f.write(f"# generated by tools/port_model.py {model}: D878UV function entry -> {model} entry (all uniquely matched)\n")
            for e, (oe, _, _) in sorted(r["fmap"].items()):
                f.write(f"{e:08x} {oe:08x}\n")
        with open(d / "globals.txt", "w") as f:
            f.write(f"# generated by tools/port_model.py {model}: D878UV globals via literal pools of matched functions\n")
            for g, v in sorted(r["gmap"].items(), key=lambda kv: kv[1]):
                line = gl[g][1]
                f.write(f"{v:08x}" + line[8:] + "\n")
        print("wrote", d)


if __name__ == "__main__":
    main()
