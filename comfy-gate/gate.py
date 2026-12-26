"""Filter between Caddy's public /comfy-api/* route and ComfyUI.

Caddy checks the bearer token. It cannot check a JSON body, and ComfyUI's POST /prompt runs any graph of any loaded node
(hundreds, including paid partner nodes, training and model-saving), so this rebuilds each request from an allowlist:
  POST /prompt        only a FLUX schnell text-to-image graph (the node types of flux-schnell-api.json), with bounded values;
                      everything outside "prompt" is dropped and images are saved under output/api/
  GET  /history/<id>  <id> must be a prompt UUID
  GET  /view          only PNGs in output/api/, so images made in the ComfyUI UI or by the agent cannot be fetched
  GET  /system_stats  without the server's command line
Standard library only. Keep it that way: it runs on a plain python image.
"""
import json
import math
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

COMFY_URL = os.environ.get("COMFY_URL", "http://comfyui:8188")
CHECKPOINT = "flux1-schnell-fp8.safetensors"
OUTPUT_SUBFOLDER = "api"
MAX_BODY = 64 * 1024
MAX_NODES = 16
MAX_QUEUE = 4  # running + pending, everyone's jobs included
MAX_REPLY = 50 * 1024 * 1024

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
NODE_ID = re.compile(r"[A-Za-z0-9_-]{1,16}")
PNG_NAME = re.compile(r"[A-Za-z0-9_-]{1,100}\.png")


class Refused(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def integer(lo, hi, step=1):
    def check(v, _):
        if type(v) is not int or not lo <= v <= hi or v % step:
            raise Refused(f"expected an integer {lo}..{hi}" + (f", multiple of {step}" if step > 1 else ""))
        return v
    return check


def number(lo, hi):
    def check(v, _):
        if type(v) not in (int, float) or not math.isfinite(v) or not lo <= v <= hi:
            raise Refused(f"expected a number {lo}..{hi}")
        return v
    return check


def matching(pattern, max_len):
    def check(v, _):
        if type(v) is not str or len(v) > max_len or not re.fullmatch(pattern, v, re.DOTALL):
            raise Refused("value not allowed")
        return v
    return check


def link(v, ids):
    if type(v) is not list or len(v) != 2 or type(v[0]) is not str or v[0] not in ids or type(v[1]) is not int or not 0 <= v[1] <= 3:
        raise Refused("expected a link [node id, output index]")
    return v


def save_prefix(v, _):
    return f"{OUTPUT_SUBFOLDER}/{matching(r'[A-Za-z0-9_-]+', 64)(v, _)}"


NODES = {
    "CheckpointLoaderSimple": {"ckpt_name": matching(re.escape(CHECKPOINT), 200)},
    "CLIPTextEncode": {"text": matching(r".*", 4000), "clip": link},
    "EmptySD3LatentImage": {"width": integer(64, 2048, 16), "height": integer(64, 2048, 16), "batch_size": integer(1, 4)},
    "KSampler": {"seed": integer(0, 2**64 - 1), "steps": integer(1, 20), "cfg": number(0, 10),
                 "sampler_name": matching(r"[a-z0-9_]+", 32), "scheduler": matching(r"[a-z0-9_]+", 32),
                 "denoise": number(0, 1), "model": link, "positive": link, "negative": link, "latent_image": link},
    "VAEDecode": {"samples": link, "vae": link},
    "SaveImage": {"filename_prefix": save_prefix, "images": link},
}
# one of each of the expensive ones, so a single request stays a single generation
SINGLE = ("EmptySD3LatentImage", "KSampler", "SaveImage")


def unique_keys(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise Refused("duplicate JSON key")
    return d


def clean_prompt(body):
    try:
        data = json.loads(body, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        raise Refused("body is not valid JSON")
    graph = data.get("prompt") if type(data) is dict else None
    if type(graph) is not dict or not 1 <= len(graph) <= MAX_NODES:
        raise Refused(f'expected {{"prompt": {{...}}}} with 1..{MAX_NODES} nodes')
    out, seen = {}, []
    for node_id, node in graph.items():
        if not NODE_ID.fullmatch(node_id) or type(node) is not dict:
            raise Refused("bad node id or node")
        class_type, inputs = node.get("class_type"), node.get("inputs")
        if type(class_type) is not str or class_type not in NODES:
            raise Refused(f"node {node_id}: class_type not allowed (allowed: {', '.join(NODES)})")
        spec = NODES[class_type]
        if type(inputs) is not dict or inputs.keys() != spec.keys():
            raise Refused(f"node {node_id}: {class_type} takes exactly {', '.join(spec)}")
        clean = {}
        for name, check in spec.items():
            try:
                clean[name] = check(inputs[name], graph)
            except Refused as e:
                raise Refused(f"node {node_id}, {name}: {e}")
        out[node_id] = {"class_type": class_type, "inputs": clean}
        seen.append(class_type)
    for class_type in SINGLE:
        if seen.count(class_type) > 1:
            raise Refused(f"at most one {class_type} node")
    return {"prompt": out}


def view_query(query):
    try:
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict")
    except ValueError:
        raise Refused("bad query")
    q = dict(pairs)
    if len(q) != len(pairs) or q.keys() != {"filename", "subfolder", "type"}:
        raise Refused("expected exactly filename, subfolder and type")
    if q["type"] != "output" or q["subfolder"] != OUTPUT_SUBFOLDER or not PNG_NAME.fullmatch(q["filename"]):
        raise Refused(f"only type=output, subfolder={OUTPUT_SUBFOLDER} and a .png filename are allowed", 403)
    return urllib.parse.urlencode(q)


def upstream(path, payload=None):
    """(status, content type, body) from ComfyUI."""
    req = urllib.request.Request(COMFY_URL + path, data=None if payload is None else json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"} if payload is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            status, ctype, body = r.status, r.headers.get("Content-Type"), r.read(MAX_REPLY + 1)
    except urllib.error.HTTPError as e:
        status, ctype, body = e.code, e.headers.get("Content-Type"), e.read(MAX_REPLY + 1)
    except OSError:
        raise Refused("ComfyUI is not reachable", 502)
    if len(body) > MAX_REPLY:
        raise Refused("reply too large", 502)
    return status, ctype or "application/octet-stream", body


submit_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "comfy-gate"
    sys_version = ""
    timeout = 30  # a client that stalls does not keep its thread

    def reply(self, status, ctype, body):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def handle_route(self, route):
        try:
            self.reply(*route())
        except Refused as e:
            self.reply(e.status, "application/json", json.dumps({"error": str(e)}).encode())

    def do_POST(self):
        self.handle_route(self.post)

    def do_GET(self):
        self.handle_route(self.get)

    def post(self):
        if self.path != "/prompt":
            raise Refused("not allowed", 403)
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or self.headers.get("Transfer-Encoding"):
            raise Refused("Content-Length required", 411)
        if int(length) > MAX_BODY:
            raise Refused("request too large", 413)
        payload = clean_prompt(self.rfile.read(int(length)))
        with submit_lock:
            status, _, body = upstream("/queue")
            if status != 200:
                raise Refused("cannot read the queue", 502)
            queue = json.loads(body)
            if len(queue["queue_running"]) + len(queue["queue_pending"]) >= MAX_QUEUE:
                raise Refused("queue is full, try again shortly", 429)
            return upstream("/prompt", payload)

    def get(self):
        path, _, query = self.path.partition("?")
        if re.fullmatch(f"/history/{UUID}", path):
            return upstream(path)
        if path == "/view":
            return upstream("/view?" + view_query(query))
        if path == "/system_stats":
            status, ctype, body = upstream("/system_stats")
            if status == 200:
                stats = json.loads(body)
                stats.get("system", {}).pop("argv", None)
                body = json.dumps(stats).encode()
            return status, ctype, body
        raise Refused("not allowed", 403)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8189), Handler).serve_forever()
