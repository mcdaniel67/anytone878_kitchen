#!/usr/bin/env python3
"""export_patchset.py OUT.json BUILD_DIR [BUILD_DIR...] : web-flasher patch sets from built images.

For each build (an out/<image>/ directory from patches/modbuild.py, built on the stock band plan with
`--region 0` and KERCHUNK_KEY=placeholder), compare the image with the vendor .CDD and record only
the bytes we changed or appended. The web flasher applies them in the browser to the user's own
vendor file after checking its SHA-256, so no vendor firmware is ever published. The tnc mod's
16-byte placeholder radio key is located and recorded, so the browser can drop in a fresh key.

Refuses images built on a band-unlocked baseline: the unlock is a build-it-yourself kitchen feature.
"""
import base64
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hcfg  # noqa: E402

PLACEHOLDER = b"Kerchunk-KEY-PH!"


def ranges(stock, img, gap=1):
    """Changed/appended byte runs [start, end) as offsets into img (exact diff: no vendor bytes copied)."""
    out, i, n = [], 0, len(img)
    while i < n:
        if i < len(stock) and img[i] == stock[i]:
            i += 1
            continue
        j = i
        while j < n and (j >= len(stock) or img[j] != stock[j] or
                         any(k < n and (k >= len(stock) or img[k] != stock[k]) for k in range(j, min(j + gap, n)))):
            j += 1
        out.append((i, j))
        i = j
    return out


def main():
    args = sys.argv[1:]
    local = "--local-test" in args               # never publish: your own band-unlocked build, your own key
    args = [a for a in args if a != "--local-test"]
    dst = Path(args[0])
    sets = []
    for d in map(Path, args[1:]):
        name = d.name
        if "_stock" not in name and not local:
            raise SystemExit(f"{name}: not a stock-band-plan build (patches/modbuild.py --region 0 ...)")
        model = "uvii" if name.startswith("D878UVII") else "uv"
        img = (d / (name + ".bin")).read_bytes()
        stock = hcfg.load_fw(model)
        key_at = img.find(PLACEHOLDER)
        if local and key_at < 0:
            key_at = None                         # built with work/kerchunk.key: the page keeps it
        elif key_at < 0 or img.find(PLACEHOLDER, key_at + 1) >= 0:
            raise SystemExit(f"{name}: placeholder radio key not found exactly once (KERCHUNK_KEY=placeholder?)")
        runs = ranges(stock, img)
        for a, b in runs:
            assert key_at is None or not (a <= key_at < b and key_at + 16 > b), "key straddles a run"
        mods = name.split("+")[1:]
        sets.append({
            "model": model,
            "name": name,
            "mods": mods,
            "base": hcfg.BASE,
            "vendor": {"file": hcfg.MODELS[model]["stem"] + ".CDD", "size": len(stock),
                       "sha256": hashlib.sha256(stock).hexdigest()},
            "image": {"size": len(img), "sha256_with_placeholder_key": hashlib.sha256(img).hexdigest()},
            "key_offset": key_at,
            "patches": [{"offset": a, "data": base64.b64encode(img[a:b]).decode()} for a, b in runs],
        })
        ours = sum(b - a for a, b in runs)
        print(f"{name}: {len(runs)} runs, {ours} bytes of ours (image {len(img)}, vendor {len(stock)}), key at {key_at}")
    dst.write_text(json.dumps({"format": 1, "sets": sets}, indent=1))
    print("wrote", dst)


if __name__ == "__main__":
    main()
