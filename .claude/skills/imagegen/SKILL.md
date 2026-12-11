---
name: imagegen
description: generates/edits raster images via local ComfyUI + Qwen-Image-2.1 bf16; use for game assets, sprites, textures, icons
---

# imagegen: local Qwen-Image-2.1 (bf16) through ComfyUI

> **⚠ Licence: Qwen Research License (`qwen-research`), non-commercial.** Images from this skill are for
> research and prototypes only: greybox art, pitches, internal playtests. Do not ship them in a commercial
> product or use them in marketing. Every image's sidecar records this, and `manifest_source.license` says so.
> Terms: https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE

This skill makes the generation and edit calls. When it's used for game art, **`create-game-assets` owns the
brief, the asset manifest and QA**, as its "Image-generation handoff" section describes. Build the prompt from
that skill's blocks, run it here, then normalise and check the result there.

## Setup this skill expects

- ComfyUI on `http://127.0.0.1:8188` (the `comfyui` service in `compose.yaml`, with `--bf16-text-enc`).
- Models in `/srv/models/comfy`: `diffusion_models/qwen_image_2.1_bf16.safetensors`,
  `text_encoders/qwen3vl_8b_bf16.safetensors`, `vae/qwen_image_2.1_vae_bf16.safetensors`.
- Workflows: `comfyui/workflows/image_qwen_image_2_1_{t2i,image_edit,background_removal}-bf16.json`
  (rebuild with `tools/comfy/make_bf16_workflows.py`). The client converts them to API prompts with
  `tools/comfy/comfy_api.py` and patches nodes by class, so edits made in the ComfyUI UI carry over, as long as
  each patched class (KSampler, TextEncodeQwenImage21, EmptyLatentImage, SaveImageAdvanced, the loaders)
  still appears exactly once.
- Python 3 with Pillow; nothing else.

## Commands

All commands print one line per image, and write `<name>.png` plus a `<name>.json` sidecar. They exit
non-zero on any error, on a timeout (the prompt is cancelled on the server), or when transparency was asked
for and the result has no fully transparent pixel. Run them from the repository root.

```bash
C=.claude/skills/imagegen/scripts/comfy_client.py

# text to image (default 1024x1024, 40 steps; sizes must be multiples of 16, native up to 2048x2048)
python3 $C t2i  --prompt "..." --out art/knight.png --seed 42 [--width 1024 --height 1024 --steps 40]

# edit, re-pose or restyle from references (first --ref is <image1>; up to 10)
python3 $C edit --prompt "Same character as <image1>, ..." --ref art/knight.png [--ref art/potion.png] \
                --out art/knight-walk.png --seed 1234 [--resolution 1024]

# cut out an existing image
python3 $C rmbg --in art/photo.png --out art/photo-cut.png
```

| Flag | Meaning |
|---|---|
| `--out` | A `.png` path, or a directory (then `<command>_s<seed>.png`). With `--batch` > 1, `_s<seed>` is appended. |
| `--seed` | Default: random. Always recorded in the sidecar. |
| `--batch N` | N images with seeds `seed … seed+N-1`, run one after another. Allow about 40–60 s each. |
| `--alpha-mode binary` | Threshold alpha to 0/255. Use for pixel art. |
| `--alpha-mode soft` (default) | Drop the faint background residue (alpha < 32), keep soft edges, and bleed edge colour 16 px into the transparent area so filtering does not pull in the old background. |
| `--no-transparent` | t2i/edit only. Keep the background (scenes, textures, backgrounds); no alpha check. |
| `--rmbg` | t2i/edit only. Skip the PNG phrase and always cut out with the background-removal workflow (adds about 50 s). |
| `--server`, `--workflow-dir`, `--timeout` | Defaults: `http://127.0.0.1:8188` (or `$COMFY_SERVER`), `comfyui/workflows`, 1800 s per image. |

`edit` output takes the size of `<image1>` resized to about `--resolution`² (aspect kept, multiples of 32).
Extra references only guide the content.

## Prompt template

Use the create-game-assets blocks in one paragraph, with the subject first:

```text
production game asset, [SUBJECT and action], [VIEW: side / top-down / three-quarter, facing],
[ART DIRECTION: style, palette roles, materials, edge/outline treatment], [GAME-SCALE READ: what must survive small],
centered, full body / whole object, transparent background, no text, no scenery
```

For edits, name the reference and say both what changes and what stays fixed:

```text
Same character as <image1>, [new pose/state], side view, full body, centered. Keep identity, palette,
proportions, outline weight and lighting unchanged. Transparent background, no text, no scenery.
```

Do not add "and output a PNG image" yourself. The client appends it when transparency is on, and skips it when
the prompt already has it.

## Seeds and references

- Same prompt, seed, workflow and models give the same image (checked: a rerun was pixel-identical).
  Record the seed of every image you keep; the sidecar does this.
- To explore, use `--batch 4` from one seed rather than rewording the prompt between runs.
- **Edit from the approved seed image every time** (first `--ref`), never from the previous output, or
  drift accumulates. Give each edit its own seed (any value; it doesn't need to differ from the seed image's).
- Refer to references as `<image1>`, `<image2>`, … in `--ref` order. Only `<image1>` sets the output size.
- References are uploaded to ComfyUI's `input/` folder as `imagegen_<sha256-prefix>.<ext>`. That folder isn't
  bind-mounted, so uploads disappear when the container is recreated. That's harmless, because each run uploads again.

## Transparency path

1. With transparency on (the default), the client appends `, and output a PNG image.` to the prompt. This makes
   Qwen-Image-2.1 output real alpha in one pass, for both t2i and edit. Without the phrase, the output is
   RGBA but opaque (alpha 238–255), even when the prompt says "transparent background".
2. The client then checks for at least one alpha-0 pixel. If none, it runs the background-removal workflow
   on the result (`transparency.method: rmbg-fallback`). `--rmbg` forces this step.
3. Then `--alpha-mode` post-processing. The sidecar keeps the alpha statistics from before (`raw_alpha`)
   and after (`final_alpha`).

Prefer step 1. The background-removal workflow leaves a light 1–3 px rim at alpha ≥ 128 that post-processing
can't remove. Single-pass output keeps the drawn dark outline at the silhouette edge.

## Sidecar and manifest

Each `<name>.json` holds the following:
- prompt (as given and as sent), seed, steps, CFG, sampler and scheduler;
- model files, and the workflow path with its sha256;
- reference paths with sha256 and slot;
- prompt ID, duration, ComfyUI version, server, timestamp;
- transparency method and alpha statistics;
- the licence.

`manifest_source` uses the same keys as create-game-assets' `asset-manifest.json` `source` block. Copy it into
the manifest entry, and fill in `creator` and `attribution`. `kind` is `generated`, for Steam's AI disclosure.

After a batch, run create-game-assets' `scripts/asset_report.py --require-alpha --json` and
`scripts/build_preview_sheet.py`. Note that `asset_report.py --require-alpha` only fails images whose alpha is
**all** 255, so it passes Qwen's near-opaque 238–255 output. Trust `transparency.final_alpha.transparent_pct`
in the sidecar (it must be > 0) for real cut-outs.

## Known limits

- **Licence:** non-commercial, prototype use only (see the top of this file).
- **Pose control is weak.** Edits keep identity, palette, proportions and outline well. But they mostly keep
  the seed's camera angle (a three-quarter seed didn't become a true side view), they don't add props the seed
  lacks (an "attack swing" without a weapon became a shield bash), and they add or enlarge capes and shields.
  Generate the seed in the final view, and name a held weapon in the seed prompt.
- **"Pixel art" is not on a pixel grid.** Output is 1024² with 50k+ colours and soft cluster edges. Downscale to
  the true grid with nearest-neighbour and quantise the palette (create-game-assets: "Pseudo pixel art").
- **Glass and other see-through materials** come out opaque in cut-outs.
- **No prompt enhancer:** ComfyUI v0.42.1 lacks `TextGenerateV2`, so the template's PE branch is removed.
- **Throughput:** one job at a time on the GB10. About 40 s for t2i at 1024² (about 1 s/step × 40), about 50 s
  for edit or rmbg, and about 2 min for the first run after a ComfyUI restart (loading 32 GB of weights).
  Peak use is about 34 GB of unified memory.
- **Text, logos and UI labels:** keep them out of images (`no text`) and draw them in code.
