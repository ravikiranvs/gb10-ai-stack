#!/usr/bin/env python3
"""Check UI workflows against the running ComfyUI: node types exist, links resolve, subgraph IO is consistent.

    python3 validate_wf.py <workflow.json>...
"""
import json, sys, urllib.request
info = json.load(urllib.request.urlopen("http://127.0.0.1:8188/object_info"))
VIRTUAL = {"MarkdownNote", "Note"}
def check_graph(g, name, sg_ids, io=None):
    errs = []
    nodes = {n["id"]: n for n in g["nodes"]}
    L = g["links"]
    links = {l["id"] if isinstance(l, dict) else l[0]: (l if isinstance(l, dict) else dict(zip(["id","origin_id","origin_slot","target_id","target_slot","type"], l))) for l in L}
    for n in nodes.values():
        if n["type"] not in info and n["type"] not in VIRTUAL and n["type"] not in sg_ids: errs.append(f"unknown type {n['type']}")
        for k, i in enumerate(n.get("inputs", [])):
            if i.get("link") is not None:
                l = links.get(i["link"])
                if not l or l["target_id"] != n["id"] or l["target_slot"] != k: errs.append(f"#{n['id']}.{i['name']} link {i['link']} inconsistent")
        for k, o in enumerate(n.get("outputs", [])):
            for lid in o.get("links") or []:
                l = links.get(lid)
                if not l or l["origin_id"] != n["id"] or l["origin_slot"] != k: errs.append(f"#{n['id']} out {o['name']} link {lid} inconsistent")
    for l in links.values():
        for end, slot, kind in ((l["origin_id"], l["origin_slot"], "outputs"), (l["target_id"], l["target_slot"], "inputs")):
            if end == -10:
                if not io or slot >= len(io["inputs"]) or l["id"] not in io["inputs"][slot]["linkIds"]: errs.append(f"link {l['id']} bad subgraph input {slot}")
            elif end == -20:
                if not io or slot >= len(io["outputs"]) or l["id"] not in io["outputs"][slot]["linkIds"]: errs.append(f"link {l['id']} bad subgraph output {slot}")
            elif end not in nodes or slot >= len(nodes[end].get(kind, [])): errs.append(f"link {l['id']} dangling endpoint {end}:{slot}")
    if io:
        for x in io["inputs"] + io["outputs"]:
            for lid in x.get("linkIds", []):
                if lid not in links: errs.append(f"io {x['name']} refers to missing link {lid}")
    print(f"  {name}: {len(nodes)} nodes, {len(links)} links, {'OK' if not errs else errs}")
    return not errs
ok = True
for p in sys.argv[1:]:
    w = json.load(open(p)); sgs = w.get("definitions", {}).get("subgraphs", []); ids = {s["id"] for s in sgs}
    print(p.rsplit("/", 1)[-1])
    ok &= check_graph(w, "top", ids)
    for s in sgs:
        ok &= check_graph(s, "subgraph", ids, s)
        for n in w["nodes"]:
            if n["type"] == s["id"]:
                sg_in = [x["name"] for x in s["inputs"]]; wr_in = [i["name"] for i in n["inputs"]]
                widget_in = [x["name"] for x in s["inputs"] if x["type"] != "IMAGE"]
                good = set(wr_in) <= set(sg_in) and list(n["widgets_values_named"]) == widget_in and len(n["widgets_values"]) == len(widget_in)
                print("  wrapper inputs match subgraph:", good, "| exposed widgets:", widget_in); ok &= good
sys.exit(0 if ok else 1)
