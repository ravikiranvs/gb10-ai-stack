#!/usr/bin/env python3
"""Build an API-format prompt from a -bf16 UI workflow's exposed settings (models, steps, CFG, sampler).

    python3 build_api.py t2i       <t2i-bf16.json>                <out.json> "<prompt>" <seed> <filename_prefix>
    python3 build_api.py bgremoval <background_removal-bf16.json> <out.json> "<name.png [output]>" <seed> <filename_prefix>
"""
import json, sys
def wrapper_values(path):
    w = json.load(open(path))
    sg_ids = {s["id"] for s in w["definitions"]["subgraphs"]}
    return [n for n in w["nodes"] if n["type"] in sg_ids][0]["widgets_values_named"]

def common(v, prompt, seed, latent_from):
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": v["unet_name"], "weight_dtype": "default"}},
        "2": {"class_type": "QwenImage21Cache", "inputs": {"model": ["1", 0], "device": v["device"], "dtype": v.get("dtype_1", v.get("dtype"))}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": v["clip_name"], "type": "qwen_image", "device": "default"}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": v["vae_name"]}},
        "7": {"class_type": "KSampler", "inputs": {"model": ["2", 0], "positive": ["5", 0], "negative": ["5", 1], "latent_image": latent_from,
              "seed": seed, "steps": v["steps"], "cfg": v["cfg"], "sampler_name": v["scheduler"], "scheduler": v["scheduler_1"], "denoise": 1.0}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["4", 0]}},
    }

mode, wf, out = sys.argv[1], sys.argv[2], sys.argv[3]
v = wrapper_values(wf)
if mode == "t2i":
    prompt, seed, prefix = sys.argv[4], int(sys.argv[5]), sys.argv[6]
    p = common(v, prompt, seed, ["6", 0])
    p["5"] = {"class_type": "TextEncodeQwenImage21", "inputs": {"clip": ["3", 0], "prompt": prompt, "negative_prompt": v["negative_prompt"], "resolution": 1024}}
    p["6"] = {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}}
else:  # bgremoval: switch=false -> latent comes from the encoder's reference latent (same as the template)
    image, seed, prefix = sys.argv[4], int(sys.argv[5]), sys.argv[6]
    p = common(v, v["prompt"], seed, ["5", 2])
    p["9"] = {"class_type": "LoadImage", "inputs": {"image": image}}
    p["5"] = {"class_type": "TextEncodeQwenImage21", "inputs": {"clip": ["3", 0], "prompt": v["prompt"], "negative_prompt": v["negative_prompt"],
              "resolution": v["resolution"], "vae": ["4", 0], "images.image_1": ["9", 0]}}
    assert v["switch"] is False
p["10"] = {"class_type": "SaveImageAdvanced", "inputs": {"images": ["8", 0], "filename_prefix": prefix, "format": "png",
           "format.bit_depth": "8-bit", "format.input_color_space": "sRGB"}}
json.dump({"prompt": p, "client_id": "qwen21-smoke"}, open(out, "w"), indent=1)
print(json.dumps({k: v[k] for k in ("steps", "cfg", "scheduler", "scheduler_1", "unet_name", "clip_name", "vae_name")}))
