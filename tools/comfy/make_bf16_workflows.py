#!/usr/bin/env python3
"""Make the -bf16 copies of the Qwen-Image-2.1 templates in comfyui/workflows/.

Each copy: bf16 diffusion model and text encoder, 40 steps, CFG 1, euler/simple, plain VAEDecode, and the
prompt-enhancer branch (TextGenerateV2 + its Qwen3.5 int8 model) removed, since ComfyUI v0.42.1 lacks that node
and the enhancer model has no bf16 release. The originals are only read.

    python3 tools/comfy/make_bf16_workflows.py [comfyui/workflows]
"""
import json
import pathlib
import sys

TEMPLATES = ["image_qwen_image_2_1_t2i", "image_qwen_image_2_1_image_edit", "image_qwen_image_2_1_background_removal"]
SWAP = {
    "qwen_image_2.1_int8_convrot.safetensors": ("qwen_image_2.1_bf16.safetensors", "diffusion_models"),
    "qwen3vl_8b_int8_convrot.safetensors": ("qwen3vl_8b_bf16.safetensors", "text_encoders"),
}
HF = "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/{}/{}"
# Subgraph inputs; "scheduler" feeds KSampler.sampler_name and "scheduler_1" feeds KSampler.scheduler
SAMPLING = {"steps": 40, "cfg": 1, "scheduler": "euler", "scheduler_1": "simple"}
SUBGRAPH_IO = (-10, -20)  # link endpoints for a subgraph's input and output nodes


def swap_models(n, log):
    wv = n.get("widgets_values")
    if isinstance(wv, list):
        for i, v in enumerate(wv):
            if v in SWAP:
                wv[i] = SWAP[v][0]
                log.append(f"{n['type']}#{n['id']} -> {wv[i]}")
    for m in n.get("properties", {}).get("models", []) or []:
        if m.get("name") in SWAP:
            new, d = SWAP[m["name"]]
            m.update(name=new, url=HF.format(d, new), directory=d)


def strip_prompt_enhancer(sg, log):
    """Remove TextGenerateV2 and everything that only serves it; feed the raw prompt straight to the encoder.
    Returns the names of subgraph inputs that no longer connect to anything."""
    nodes = {n["id"]: n for n in sg["nodes"]}
    links = {l["id"]: l for l in sg["links"]}
    gen = {i for i, n in nodes.items() if n["type"] == "TextGenerateV2"}
    if not gen:
        return []
    removed = set(gen)

    def inp(n, name):
        return next(i for i in n["inputs"] if i["name"] == name)

    # The switch that picks enhanced (on_true) vs raw (on_false) prompt, and an optional PreviewAny after it
    sw = next(n for n in nodes.values() if n["type"] == "ComfySwitchNode"
              and links.get(inp(n, "on_true")["link"], {}).get("origin_id") in gen)
    removed.add(sw["id"])
    raw = links[inp(sw, "on_false")["link"]]
    raw_src = (raw["origin_id"], raw["origin_slot"])
    targets = [(links[l]["target_id"], links[l]["target_slot"]) for l in sw["outputs"][0]["links"]]
    while any(nodes[t]["type"] == "PreviewAny" for t, _ in targets):
        t = next(t for t, _ in targets if nodes[t]["type"] == "PreviewAny")
        removed.add(t)
        targets = [x for x in targets if x[0] != t] + [(links[l]["target_id"], links[l]["target_slot"])
                                                       for l in nodes[t]["outputs"][0]["links"]]
    # Upstream nodes whose every output goes into removed nodes (PE CLIPLoader, system prompt, image batch)
    while True:
        more = {i for i, n in nodes.items() if i not in removed
                and (outs := [links[l]["target_id"] for o in n.get("outputs", []) for l in (o.get("links") or [])])
                and all(t in removed for t in outs)}
        if not more:
            break
        removed |= more

    dead = {i for i, l in links.items() if l["origin_id"] in removed or l["target_id"] in removed}
    before = {x["name"] for x in sg["inputs"] if x.get("linkIds")}
    sg["nodes"] = [n for n in sg["nodes"] if n["id"] not in removed]
    sg["links"] = [l for l in sg["links"] if l["id"] not in dead]
    for x in sg["inputs"]:
        x["linkIds"] = [i for i in x.get("linkIds", []) if i not in dead]
    for n in sg["nodes"]:
        for o in n.get("outputs", []):
            if o.get("links"):
                o["links"] = [i for i in o["links"] if i not in dead]
        for i in n.get("inputs", []):
            if i.get("link") in dead:
                i["link"] = None

    # Raw prompt -> encoder
    last = sg["state"]["lastLinkId"]
    for tid, tslot in targets:
        last += 1
        sg["links"].append({"id": last, "origin_id": raw_src[0], "origin_slot": raw_src[1],
                            "target_id": tid, "target_slot": tslot, "type": "STRING"})
        next(n for n in sg["nodes"] if n["id"] == tid)["inputs"][tslot]["link"] = last
        if raw_src[0] == -10:
            sg["inputs"][raw_src[1]]["linkIds"].append(last)
        else:
            next(n for n in sg["nodes"] if n["id"] == raw_src[0])["outputs"][raw_src[1]]["links"].append(last)
    sg["state"]["lastLinkId"] = last

    # Drop subgraph inputs that only fed the enhancer, and renumber the remaining input slots
    orphan = [x["name"] for x in sg["inputs"] if x["name"] in before and not x["linkIds"]]
    old = [x["name"] for x in sg["inputs"]]
    sg["inputs"] = [x for x in sg["inputs"] if x["name"] not in orphan]
    new_index = {x["name"]: k for k, x in enumerate(sg["inputs"])}
    for l in sg["links"]:
        if l["origin_id"] == -10:
            l["origin_slot"] = new_index[old[l["origin_slot"]]]
    log.append(f"removed PE nodes {sorted(nodes[i]['type'] + '#' + str(i) for i in removed)}; "
               f"prompt rewired to {targets}; dropped inputs {orphan}")
    return orphan


def convert(src, dst):
    w = json.load(open(src))
    log = []
    sg_ids = {sg["id"] for sg in w.get("definitions", {}).get("subgraphs", [])}
    for sg in w.get("definitions", {}).get("subgraphs", []):
        for n in sg["nodes"]:
            if n["type"] == "VAEDecodeTiled":
                raise SystemExit(f"{src}: tiled VAE decode in subgraph; replace by hand")
            swap_models(n, log)
            if n["type"] == "KSampler":
                n["widgets_values"][2:6] = [40, 1, "euler", "simple"]
        orphan = strip_prompt_enhancer(sg, log)
        for n in w["nodes"]:
            if n["type"] != sg["id"]:
                continue
            named = n["widgets_values_named"]  # same order as widgets_values
            assert list(named.values()) == n["widgets_values"], f"{src}: wrapper widgets out of sync"
            for k in orphan:
                named.pop(k, None)
            assert not any(i.get("link") for i in n["inputs"] if i["name"] in orphan), "dropped input is wired"
            old_names = [i["name"] for i in n["inputs"]]
            n["inputs"] = [i for i in n["inputs"] if i["name"] not in orphan]
            slot = {name: k for k, name in enumerate(i["name"] for i in n["inputs"])}
            for l in w["links"]:  # top-level links are [id, origin_id, origin_slot, target_id, target_slot, type]
                if l[3] == n["id"]:
                    l[4] = slot[old_names[l[4]]]
            for k in list(named):
                if named[k] in SWAP:
                    named[k] = SWAP[named[k]][0]
                if k in SAMPLING:
                    named[k] = SAMPLING[k]
            n["widgets_values"] = list(named.values())
            log.append(f"wrapper#{n['id']}: " + ", ".join(f"{k}={named[k]}" for k in SAMPLING))
    # Top-level nodes; the note describing the enhancer no longer applies
    w["nodes"] = [n for n in w["nodes"] if not (n["type"] == "MarkdownNote" and n.get("title") == "Note: PE")]
    for n in w["nodes"]:
        if n["type"] not in sg_ids:
            swap_models(n, log)
    w["last_link_id"] = max([w["last_link_id"]] + [sg["state"]["lastLinkId"] for sg in w["definitions"]["subgraphs"]])
    left = [n for sg in w["definitions"]["subgraphs"] for n in sg["nodes"]] + w["nodes"]
    assert not any(n["type"] == "TextGenerateV2" for n in left)
    assert not any("int8" in json.dumps(n.get("widgets_values")) for n in left if n["type"] != "MarkdownNote")
    json.dump(w, open(dst, "w"), indent=2, ensure_ascii=False)
    return log


if __name__ == "__main__":
    d = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "comfyui/workflows")
    for t in TEMPLATES:
        print(f"## {t}-bf16.json")
        print("\n".join("   " + x for x in convert(d / f"{t}.json", d / f"{t}-bf16.json")))
