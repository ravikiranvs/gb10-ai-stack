#!/usr/bin/env python3
"""POST an API prompt to ComfyUI, sample memory while it runs, poll /history, download outputs via /view.

    python3 run_prompt.py <api.json> <out_dir>
"""
import json, subprocess, sys, threading, time, urllib.parse, urllib.request
URL = "http://127.0.0.1:8188"
body, outdir = json.load(open(sys.argv[1])), sys.argv[2]
peak = {"gpu_proc_MiB": 0, "container_GiB": 0.0, "host_used_GiB": 0.0}
stop = threading.Event()
def sample():
    while not stop.is_set():
        try:
            out = subprocess.run(["nvidia-smi", "--query-compute-apps=used_memory", "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout
            peak["gpu_proc_MiB"] = max([peak["gpu_proc_MiB"]] + [int(x) for x in out.split() if x.isdigit()])
            ds = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", "ai-stack-comfyui-1"], capture_output=True, text=True).stdout.split("/")[0].strip()
            v = float(ds[:-3]) * {"GiB": 1, "MiB": 1 / 1024, "KiB": 1 / 1048576}[ds[-3:]]
            peak["container_GiB"] = max(peak["container_GiB"], v)
            mi = dict(l.split(":") for l in open("/proc/meminfo"))
            used = (int(mi["MemTotal"].split()[0]) - int(mi["MemAvailable"].split()[0])) / 1048576
            peak["host_used_GiB"] = max(peak["host_used_GiB"], used)
        except Exception as e:
            print("sampler:", e, file=sys.stderr)
        time.sleep(1)
mi = dict(l.split(":") for l in open("/proc/meminfo"))
base = (int(mi["MemTotal"].split()[0]) - int(mi["MemAvailable"].split()[0])) / 1048576
threading.Thread(target=sample, daemon=True).start()
t0 = time.time()
req = urllib.request.Request(URL + "/prompt", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
try:
    pid = json.load(urllib.request.urlopen(req))["prompt_id"]
except urllib.error.HTTPError as e:
    print("POST failed:", e.code, e.read().decode()[:3000]); sys.exit(1)
print("prompt_id", pid, flush=True)
while True:
    h = json.load(urllib.request.urlopen(f"{URL}/history/{pid}")).get(pid)
    if h and h.get("status", {}).get("completed") is not None and (h["status"]["completed"] or h["status"].get("status_str") == "error"):
        break
    time.sleep(2)
elapsed = time.time() - t0
stop.set()
st = h["status"]
print("status", st.get("status_str"), "elapsed_s %.1f" % elapsed)
for m in st.get("messages", []):
    if m[0] in ("execution_start", "execution_success", "execution_error", "execution_cached"):
        print("  ", m[0], json.dumps(m[1])[:1500])
print("host_used_before_GiB %.1f" % base, "peaks", json.dumps({k: round(v, 1) for k, v in peak.items()}))
for node, o in h.get("outputs", {}).items():
    for img in o.get("images", []):
        q = urllib.parse.urlencode({"filename": img["filename"], "subfolder": img["subfolder"], "type": img["type"]})
        dst = f"{outdir}/{img['filename']}"
        urllib.request.urlretrieve(f"{URL}/view?{q}", dst)
        print("saved", dst, "server:", img)
