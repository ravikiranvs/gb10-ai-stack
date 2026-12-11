"""Minimal ComfyUI client and UI-workflow -> API-prompt converter. Python standard library only.

    from comfy_api import Comfy, to_api, find, prune
    c = Comfy("http://127.0.0.1:8188")
    api = to_api(json.load(open("workflow.json")), c.object_info())
    api[find(api, "KSampler")[0]]["inputs"]["seed"] = 7
    pid = c.queue(prune(api))
    hist = c.wait(pid, timeout=900)

to_api flattens subgraphs (inner node ids become "<wrapper id>:<inner id>") and names each node's widget values with
the server's input_order, the same way the frontend does, so patches can target nodes by class_type or title instead
of by hard-coded ids.
"""
import json
import mimetypes
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

VIRTUAL = {"MarkdownNote", "Note"}  # frontend-only nodes
VALUE_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
_UNSET = object()  # an optional socket left unconnected


class ComfyError(RuntimeError):
    pass


class Comfy:
    def __init__(self, server="http://127.0.0.1:8188", client_id=None):
        self.server = server.rstrip("/")
        self.client_id = client_id or f"comfy-api-{uuid.uuid4().hex[:8]}"
        self._info = None

    def _req(self, path, data=None, headers=None, timeout=60):
        req = urllib.request.Request(self.server + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise ComfyError(f"{path}: HTTP {e.code}: {e.read().decode(errors='replace')[:4000]}") from None
        except urllib.error.URLError as e:
            raise ComfyError(f"{path}: cannot reach {self.server}: {e.reason}") from None

    def get_json(self, path):
        return json.loads(self._req(path))

    def object_info(self):
        if self._info is None:
            self._info = self.get_json("/object_info")
        return self._info

    def upload_image(self, path, name=None, overwrite=True):
        """Upload to ComfyUI's input/ folder; returns the name LoadImage should use."""
        name = name or path.rsplit("/", 1)[-1]
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
            + open(path, "rb").read() + b"\r\n",
            f'--{boundary}\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\n{str(overwrite).lower()}\r\n'.encode(),
            f"--{boundary}--\r\n".encode(),
        ]
        r = json.loads(self._req("/upload/image", b"".join(parts), {"Content-Type": f"multipart/form-data; boundary={boundary}"}))
        return f"{r['subfolder']}/{r['name']}" if r.get("subfolder") else r["name"]

    def queue(self, api_prompt):
        body = json.dumps({"prompt": api_prompt, "client_id": self.client_id}).encode()
        r = json.loads(self._req("/prompt", body, {"Content-Type": "application/json"}))
        if r.get("node_errors"):
            raise ComfyError(f"node errors: {json.dumps(r['node_errors'])[:4000]}")
        return r["prompt_id"]

    def cancel(self, prompt_id):
        """Drop a queued prompt, or interrupt it if it is already running."""
        q = self.get_json("/queue")
        if any(item[1] == prompt_id for item in q.get("queue_running", [])):
            self._req("/interrupt", json.dumps({"prompt_id": prompt_id}).encode(), {"Content-Type": "application/json"})
        else:
            self._req("/queue", json.dumps({"delete": [prompt_id]}).encode(), {"Content-Type": "application/json"})

    def wait(self, prompt_id, timeout=1800, poll=2.0):
        """Poll /history until the prompt finishes. Raises ComfyError on execution error or timeout (after
        cancelling the prompt, so the server does not keep working on it)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            h = self.get_json(f"/history/{prompt_id}").get(prompt_id)
            st = (h or {}).get("status", {})
            if st.get("status_str") == "error":
                err = [m[1] for m in st.get("messages", []) if m[0] == "execution_error"]
                raise ComfyError(f"execution error: {json.dumps(err)[:4000]}")
            if st.get("completed"):
                return h
            time.sleep(poll)
        try:
            self.cancel(prompt_id)
            note = "cancelled on the server"
        except ComfyError as e:
            note = f"cancel failed: {e}"
        raise ComfyError(f"timed out after {timeout}s waiting for {prompt_id} ({note})")

    def view(self, image):
        q = urllib.parse.urlencode({k: image[k] for k in ("filename", "subfolder", "type")})
        return self._req(f"/view?{q}", timeout=300)


def output_images(history):
    return [img for o in history.get("outputs", {}).values() for img in o.get("images", [])]


# ---- UI workflow -> API prompt ----

def _widget_names(spec, values, prefix=""):
    """Yield (input_name, value) pairs by walking an input spec in input_order, consuming widgets_values."""
    names = []
    order = spec.get("input_order") or {s: list(spec["input"].get(s, {})) for s in ("required", "optional")}
    for section in ("required", "optional"):
        for name in order.get(section, []):
            t, *rest = spec["input"][section][name]
            opts = rest[0] if rest and isinstance(rest[0], dict) else {}
            names += _consume(prefix + name, t, opts, values)
    return names


def _consume(name, t, opts, values):
    if opts.get("forceInput"):
        return []
    if t == "COMFY_DYNAMICCOMBO_V3":
        key = values.pop(0)
        option = next(o for o in opts["options"] if o["key"] == key)
        out = [(name, key)]
        sub = option.get("inputs", {})
        for section in ("required", "optional"):
            for sname, (st, *srest) in sub.get(section, {}).items():
                out += _consume(f"{name}.{sname}", st, srest[0] if srest and isinstance(srest[0], dict) else {}, values)
        return out
    if isinstance(t, list) or t in VALUE_TYPES:
        out = [(name, values.pop(0))]
        if opts.get("control_after_generate"):
            values.pop(0)  # "fixed"/"randomize" control value, frontend-only
        if opts.get("image_upload") or opts.get("video_upload") or opts.get("audio_upload"):
            values.pop(0)  # upload button value
        return out
    return []  # sockets (MODEL, IMAGE, ...) and display-only widgets hold no value


def _links(graph):
    out = {}
    for l in graph.get("links", []):
        if isinstance(l, list):
            l = dict(zip(("id", "origin_id", "origin_slot", "target_id", "target_slot", "type"), l))
        out[l["id"]] = l
    return out


def to_api(workflow, object_info):
    subgraphs = {s["id"]: s for s in workflow.get("definitions", {}).get("subgraphs", [])}
    api = {}

    def resolve(graph, links, link_id, scope, parent):
        """Return ["node_id", slot] or a literal value for whatever feeds link_id."""
        l = links[link_id]
        oid, slot = l["origin_id"], l["origin_slot"]
        if oid == -10:  # subgraph input -> the wrapper node's input of the same name, in the parent graph
            pgraph, plinks, pscope, pparent, wrapper = parent
            name = graph["inputs"][slot]["name"]
            winp = next((i for i in wrapper.get("inputs", []) if i["name"] == name), None)
            if winp and winp.get("link") is not None:
                return resolve(pgraph, plinks, winp["link"], pscope, pparent)
            return (wrapper.get("widgets_values_named") or {}).get(name, _UNSET)
        node = next(n for n in graph["nodes"] if n["id"] == oid)
        if node["type"] in subgraphs:  # output of a nested subgraph
            sg = subgraphs[node["type"]]
            sl = _links(sg)
            inner = next(x for x in sl.values() if x["target_id"] == -20 and x["target_slot"] == slot)
            return resolve(sg, sl, inner["id"], f"{scope}{oid}:", (graph, links, scope, parent, node))
        if node.get("mode", 0) == 4:
            raise ComfyError(f"bypassed node {node['type']}#{oid} is not supported")
        return [f"{scope}{oid}", slot]

    def walk(graph, scope, parent):
        links = _links(graph)
        for n in graph["nodes"]:
            t = n["type"]
            if t in VIRTUAL or n.get("mode", 0) == 2:
                continue
            if t in subgraphs:
                walk(subgraphs[t], f"{scope}{n['id']}:", (graph, links, scope, parent, n))
                continue
            if t not in object_info:
                raise ComfyError(f"node type {t!r} (#{n['id']}) is not installed on the server")
            wv = n.get("widgets_values")
            inputs = {}
            if isinstance(wv, dict):
                inputs.update(wv)
            elif wv:
                rest = list(wv)
                inputs.update(_widget_names(object_info[t], rest))
                if rest:
                    raise ComfyError(f"{t}#{n['id']}: {len(rest)} widget values left over {rest}")
            for i in n.get("inputs", []):
                if i.get("link") is not None:
                    v = resolve(graph, links, i["link"], scope, parent)
                    if v is not _UNSET:
                        inputs[i["name"]] = v
            api[f"{scope}{n['id']}"] = {"class_type": t, "inputs": inputs, "_meta": {"title": n.get("title") or t}}

    walk(workflow, "", None)
    return api


def find(api, class_type=None, title=None):
    """Node ids matching a class_type and/or title, in id order."""
    return [k for k, v in sorted(api.items()) if (class_type is None or v["class_type"] == class_type)
            and (title is None or v["_meta"]["title"] == title)]


def prune(api, keep_outputs=None):
    """Keep only the given output nodes (default: every SaveImage*) and what they depend on."""
    roots = keep_outputs or [k for k, v in api.items() if v["class_type"].startswith("SaveImage")]
    keep, stack = set(), list(roots)
    while stack:
        k = stack.pop()
        if k in keep:
            continue
        keep.add(k)
        stack += [v[0] for v in api[k]["inputs"].values() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)]
    return {k: v for k, v in api.items() if k in keep}
