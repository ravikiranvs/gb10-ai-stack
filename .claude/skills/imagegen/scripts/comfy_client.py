#!/usr/bin/env python3
"""Generate and edit images with the local ComfyUI + Qwen-Image-2.1 bf16 workflows.

    comfy_client.py t2i  --prompt "..." --out out/knight.png [--width 1024 --height 1024 --seed 7 --steps 40]
    comfy_client.py edit --prompt "..." --ref seed.png [--ref other.png] --out out/walk.png [--resolution 1024 --seed 8]
    comfy_client.py rmbg --in sprite.png --out out/sprite-cut.png
    common: --server URL --workflow-dir DIR --alpha-mode soft|binary --batch N --timeout S
    t2i/edit: --no-transparent (keep the background) or --rmbg (cut out with the background-removal workflow)

Writes <out>.png plus <out>.json (provenance sidecar) per image; with --batch N > 1 each file gets a _s<seed>
suffix. Exits non-zero on any error, timeout, or (when transparency was asked for) an image without real alpha.
Standard library + Pillow only; the ComfyUI client and workflow converter come from tools/comfy/comfy_api.py.
"""
import argparse
import datetime
import hashlib
import io
import json
import os
import pathlib
import random
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[4]
sys.path.insert(0, os.environ.get("COMFY_TOOLS_DIR", str(REPO / "tools" / "comfy")))
from comfy_api import Comfy, ComfyError, find, output_images, prune, to_api  # noqa: E402

from PIL import Image, ImageChops  # noqa: E402

WORKFLOWS = {
    "t2i": "image_qwen_image_2_1_t2i-bf16.json",
    "edit": "image_qwen_image_2_1_image_edit-bf16.json",
    "rmbg": "image_qwen_image_2_1_background_removal-bf16.json",
}
PNG_PHRASE = ", and output a PNG image."  # makes Qwen-Image-2.1 emit real alpha (tested; plain wording does not)
LICENSE = "Qwen Research License (qwen-research): non-commercial, research/prototype use only"
SOFT_FLOOR = 32  # cut-outs carry faint alpha 1-31 over the whole background; treat it as fully transparent
BLEED_PX = 16
MAX_REFS = 10


def fail(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def one(api, class_type):
    ids = find(api, class_type)
    if len(ids) != 1:
        raise ComfyError(f"workflow has {len(ids)} {class_type} nodes; expected exactly 1")
    return ids[0]


# ---- alpha ----

def alpha_stats(im):
    a = im.getchannel("A") if "A" in im.getbands() else None
    if a is None:
        return {"has_alpha": False, "alpha_min": 255, "alpha_max": 255, "transparent_pct": 0.0, "opaque_pct": 100.0}
    hist, n = a.histogram(), im.width * im.height
    lo, hi = a.getextrema()
    return {"has_alpha": True, "alpha_min": lo, "alpha_max": hi,
            "transparent_pct": round(100 * hist[0] / n, 2), "opaque_pct": round(100 * hist[255] / n, 2)}


def has_real_alpha(im):
    return "A" in im.getbands() and im.getchannel("A").histogram()[0] > 0


def bleed(rgb, known, passes=BLEED_PX):
    """Copy colour from known pixels (`known` L mask = 255) into unknown neighbours, one pixel per pass."""
    for _ in range(passes):
        if known.getextrema()[0] == 255:
            break
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            sk = ImageChops.offset(known, dx, dy)
            take = ImageChops.subtract(sk, known)  # 255 where the neighbour is known and this pixel is not
            rgb = Image.composite(ImageChops.offset(rgb, dx, dy), rgb, take)
            known = ImageChops.lighter(known, sk)
    return rgb


def post_alpha(im, mode):
    im = im.convert("RGBA")
    rgb, a = im.convert("RGB"), im.getchannel("A")
    if mode == "binary":
        return Image.merge("RGBA", (*rgb.split(), a.point(lambda v: 255 if v >= 128 else 0)))
    # soft: drop the faint background residue, then give every pixel under alpha 128 the colour of the nearest
    # solid pixel, so soft edges and filtering/mipmaps do not pick up the old background (light or dark fringes)
    a = a.point(lambda v: 0 if v < SOFT_FLOOR else v)
    rgb = bleed(rgb, a.point(lambda v: 255 if v >= 128 else 0))
    return Image.merge("RGBA", (*rgb.split(), a))


# ---- workflow runs ----

class Runner:
    def __init__(self, args):
        self.args = args
        self.c = Comfy(args.server, client_id="imagegen")
        self.wdir = pathlib.Path(args.workflow_dir)
        self._info = None

    def info(self):
        if self._info is None:
            self._info = self.c.object_info()
        return self._info

    def load(self, kind):
        path = self.wdir / WORKFLOWS[kind]
        if not path.is_file():
            raise ComfyError(f"workflow not found: {path}")
        return path, to_api(json.loads(path.read_text()), self.info())

    def upload(self, path):
        p = pathlib.Path(path)
        if not p.is_file():
            raise ComfyError(f"no such image: {path}")
        Image.open(p).verify()
        return self.c.upload_image(str(p), name=f"imagegen_{sha256(p)[:16]}{p.suffix.lower() or '.png'}")

    def run(self, api, prefix):
        t0 = time.time()
        pid = self.c.queue(prune(api))
        hist = self.c.wait(pid, timeout=self.args.timeout)
        imgs = output_images(hist)
        if not imgs:
            raise ComfyError(f"prompt {pid} finished without an image")
        data = self.c.view(imgs[0])
        return Image.open(io.BytesIO(data)), {"prompt_id": pid, "server_file": imgs[0]["filename"],
                                             "duration_s": round(time.time() - t0, 1)}

    def common_patch(self, api, seed, steps=None):
        ks = api[one(api, "KSampler")]["inputs"]
        ks["seed"] = seed
        if steps is not None:
            ks["steps"] = steps
        api[one(api, "SaveImageAdvanced")]["inputs"]["filename_prefix"] = "imagegen"
        return {"steps": ks["steps"], "cfg": ks["cfg"], "sampler": ks["sampler_name"], "scheduler": ks["scheduler"],
                "models": {"diffusion_model": api[one(api, "UNETLoader")]["inputs"]["unet_name"],
                           "text_encoder": api[one(api, "CLIPLoader")]["inputs"]["clip_name"],
                           "vae": api[one(api, "VAELoader")]["inputs"]["vae_name"]}}

    def t2i(self, prompt, seed):
        a = self.args
        if a.width % 16 or a.height % 16:
            raise ComfyError("--width and --height must be multiples of 16")
        wf, api = self.load("t2i")
        api[one(api, "TextEncodeQwenImage21")]["inputs"]["prompt"] = prompt
        lat = api[one(api, "EmptyLatentImage")]["inputs"]
        lat.update(width=a.width, height=a.height, batch_size=1)
        meta = self.common_patch(api, seed, a.steps)
        im, run = self.run(api, "t2i")
        return im, {**meta, **run, "workflow": wf, "width": a.width, "height": a.height}

    def edit(self, prompt, seed):
        a = self.args
        wf, api = self.load("edit")
        enc_id = one(api, "TextEncodeQwenImage21")
        enc = api[enc_id]["inputs"]
        for k in [k for k in enc if k.startswith("images.")]:
            del enc[k]
        for k in find(api, "LoadImage"):
            del api[k]
        refs = []
        for i, ref in enumerate(a.ref, 1):
            api[f"ref{i}"] = {"class_type": "LoadImage", "inputs": {"image": self.upload(ref)}, "_meta": {"title": f"ref {i}"}}
            enc[f"images.image_{i}"] = [f"ref{i}", 0]
            refs.append({"path": str(pathlib.Path(ref).resolve()), "sha256": sha256(ref), "slot": f"image_{i}"})
        enc.update(prompt=prompt, resolution=a.resolution)
        meta = self.common_patch(api, seed, a.steps)
        im, run = self.run(api, "edit")
        return im, {**meta, **run, "workflow": wf, "resolution": a.resolution, "refs": refs}

    def rmbg_image(self, src_path, seed):
        wf, api = self.load("rmbg")
        api[one(api, "LoadImage")]["inputs"]["image"] = self.upload(src_path)
        prompt = api[one(api, "TextEncodeQwenImage21")]["inputs"]["prompt"]
        meta = self.common_patch(api, seed)
        im, run = self.run(api, "rmbg")
        return im, {**meta, **run, "workflow": wf, "prompt": prompt}


def out_paths(out, cmd, seed, batch):
    p = pathlib.Path(out)
    if p.suffix.lower() == ".png":
        stem = p.with_suffix("")
        png = p if batch == 1 else stem.parent / f"{stem.name}_s{seed}.png"
    else:
        png = p / f"{cmd}_s{seed}.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    return png, png.with_suffix(".json")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--server", default=os.environ.get("COMFY_SERVER", "http://127.0.0.1:8188"))
    common.add_argument("--workflow-dir", default=str(REPO / "comfyui" / "workflows"))
    common.add_argument("--alpha-mode", choices=["soft", "binary"], default="soft",
                        help="binary: threshold alpha to 0/255 (pixel art); soft: keep soft edges, bleed edge colour")
    common.add_argument("--batch", type=int, default=1, help="N images, seeds seed..seed+N-1")
    common.add_argument("--seed", type=int, default=None, help="default: random")
    common.add_argument("--timeout", type=int, default=1800, help="seconds per image")
    common.add_argument("--out", required=True, help="a .png path, or a directory")
    gen = argparse.ArgumentParser(add_help=False)
    gen.add_argument("--prompt", required=True)
    gen.add_argument("--no-transparent", dest="transparent", action="store_false",
                     help="keep the scene background (no PNG phrase, no alpha check, no fallback)")
    gen.add_argument("--rmbg", action="store_true",
                     help="skip the PNG phrase and always run the background-removal workflow on the result")
    gen.add_argument("--steps", type=int, default=40)
    p = sub.add_parser("t2i", parents=[common, gen], help="text to image")
    p.add_argument("--width", type=int, default=1024)
    p.add_argument("--height", type=int, default=1024)
    p = sub.add_parser("edit", parents=[common, gen], help="edit / restyle / re-pose from reference images")
    p.add_argument("--ref", action="append", required=True, help="reference image; repeat up to 10, first = image_1")
    p.add_argument("--resolution", type=int, default=1024)
    p = sub.add_parser("rmbg", parents=[common], help="remove the background of an existing image")
    p.add_argument("--in", dest="inp", required=True)
    a = ap.parse_args()

    if a.batch < 1:
        fail("--batch must be >= 1")
    if a.cmd == "edit" and len(a.ref) > MAX_REFS:
        fail(f"at most {MAX_REFS} --ref images")
    base_seed = a.seed if a.seed is not None else random.randrange(2 ** 32)
    r = Runner(a)
    try:
        version = r.c.get_json("/system_stats").get("system", {}).get("comfyui_version")
        for i in range(a.batch):
            seed = base_seed + i
            png, side = out_paths(a.out, a.cmd, seed, a.batch)
            transparent = a.cmd == "rmbg" or a.transparent or a.rmbg
            rmbg_pass = None
            if a.cmd == "rmbg":
                user_prompt = None
                im, meta = r.rmbg_image(a.inp, seed)
                sent = meta.pop("prompt")
                meta["input"] = {"path": str(pathlib.Path(a.inp).resolve()), "sha256": sha256(a.inp)}
                method = "rmbg"
            else:
                user_prompt = a.prompt
                phrase = transparent and not a.rmbg and "output a PNG image" not in a.prompt
                sent = a.prompt.rstrip() + (PNG_PHRASE if phrase else "")
                im, meta = (r.t2i if a.cmd == "t2i" else r.edit)(sent, seed)
                method = "png-phrase" if phrase else "none"
                if a.rmbg or (transparent and not has_real_alpha(im)):
                    # background-removal workflow on the generated image: asked for, or the phrase gave no alpha
                    tmp = png.with_name(png.stem + ".pre-rmbg.png")
                    im.save(tmp)
                    before = alpha_stats(im)
                    try:
                        im, rm = r.rmbg_image(str(tmp), seed)
                    finally:
                        tmp.unlink()
                    rm_wf = rm.pop("workflow")
                    rmbg_pass = {"workflow": {"path": str(rm_wf.resolve()), "sha256": sha256(rm_wf)}, "prompt": rm["prompt"],
                                 "prompt_id": rm["prompt_id"], "server_file": rm["server_file"],
                                 "duration_s": rm["duration_s"], "alpha_before": before}
                    meta["duration_s"] = round(meta["duration_s"] + rm["duration_s"], 1)
                    method = "rmbg" if a.rmbg else "rmbg-fallback"
            raw_alpha = alpha_stats(im)
            if transparent:
                if not has_real_alpha(im):
                    raise ComfyError(f"no real alpha in the result (min alpha {raw_alpha['alpha_min']})")
                im = post_alpha(im, a.alpha_mode)
            im.save(png)
            now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            wf = meta.pop("workflow")
            record = {
                "file": str(png.resolve()), "command": a.cmd, "prompt": user_prompt, "prompt_sent": sent, "seed": seed,
                **{k: v for k, v in meta.items()},
                "workflow": {"path": str(wf.resolve()), "sha256": sha256(wf)},
                "transparency": {"requested": transparent, "method": method, "alpha_mode": a.alpha_mode if transparent else None,
                                 "raw_alpha": raw_alpha, "final_alpha": alpha_stats(im)},
                "rmbg_pass": rmbg_pass,
                "server": a.server, "comfyui_version": version, "created_at": now,
                "license": LICENSE,
                # Fields named as in create-game-assets' asset-manifest.json "source" block
                "manifest_source": {
                    "kind": "generated",
                    "url_or_tool": f"ComfyUI {version} + Qwen-Image-2.1 bf16 (huggingface.co/Comfy-Org/Qwen-Image-2.1), imagegen skill",
                    "creator": "", "created_at": now,
                    "license": "qwen-research (non-commercial; prototype use only)",
                    "attribution": "",
                    "prompt_or_source_record": str(side.resolve()),
                },
            }
            side.write_text(json.dumps(record, indent=2) + "\n")
            print(f"{png}  seed={seed}  {meta['duration_s']}s  transparency={method}  "
                  f"alpha0={record['transparency']['final_alpha']['transparent_pct']}%", flush=True)
    except ComfyError as e:
        fail(str(e))
    except (OSError, ValueError) as e:
        fail(f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
