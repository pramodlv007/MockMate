"""Run the whole inference benchmark once on a Modal L4, then nothing keeps running.

  modal run inference/bench/modal_bench.py::probe         # ~1 cent: GPU, driver, bandwidth inputs
  modal run inference/bench/modal_bench.py                # everything not already in docs/benchmarks/campaign/
  modal run inference/bench/modal_bench.py --only v35-int4
  python inference/bench/report.py                        # tables from the saved JSON

Each configuration gets its own container: start the engine, wait until it serves, run loadgen.py next to it (no internet
in the measurements), save the JSON, exit. This is an ephemeral app: no endpoint is deployed and it stops when the command ends.
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.request
from pathlib import Path

import modal

HERE = Path(__file__).resolve().parent
PORT = 8000
MODEL = "qwen3-8b"
# modal.com/pricing on 2026-12-14: L4 + 4 cores + 16 GiB. Check the usage page for the real bill.
USD_PER_S = 0.000206 + 4 * 0.0000131 + 16 * 0.00000222

app = modal.App("mockmate-bench")
hf_cache = modal.Volume.from_name("huggingface-cache", create_if_missing=True)
vllm_cache = modal.Volume.from_name("vllm-cache-bench", create_if_missing=True)
FILES = ("loadgen.py", "grading_prompt.txt")


def with_files(image):
    for f in FILES:
        image = image.add_local_file(HERE / f, f"/root/{f}")
    return image


def vllm_image(version, cuda):
    return with_files(
        modal.Image.from_registry(f"nvidia/cuda:{cuda}-devel-ubuntu22.04", add_python="3.12")
        .entrypoint([]).uv_pip_install(f"vllm=={version}", "aiohttp").env({"HF_XET_HIGH_PERFORMANCE": "1"}))


V21, V35 = vllm_image("0.21.0", "12.9.0"), vllm_image("0.35.0", "13.2.1")
SGL = with_files(modal.Image.from_registry("lmsysorg/sglang:v1.0.0-runtime").entrypoint([]).pip_install("aiohttp"))

VLLM = ["--served-model-name", MODEL, "--port", str(PORT), "--max-model-len", "8192", "--enable-prefix-caching"]
EAGLE = json.dumps({"method": "eagle3", "model": "RedHatAI/Qwen3-8B-speculator.eagle3", "num_speculative_tokens": 3})
# Each step changes one thing against an earlier row. Layouts need no restart, so they share a server.
CONFIGS = {
    "v21-fp8": dict(image="v21", layouts=["current"], note="what inference/modal_app.py deploys today, minus LoRA",
                    cmd=["vllm", "serve", "Qwen/Qwen3-8B-FP8", *VLLM, "--gpu-memory-utilization", "0.80"]),
    "v35-fp8": dict(image="v35", layouts=["current", "shared_first"], note="engine upgrade; then prompt order",
                    cmd=["vllm", "serve", "Qwen/Qwen3-8B-FP8", *VLLM]),
    "v35-int4": dict(image="v35", layouts=["shared_first"], note="AWQ 4-bit weights",
                     cmd=["vllm", "serve", "Qwen/Qwen3-8B-AWQ", *VLLM]),
    "v35-int4-eagle3": dict(image="v35", layouts=["shared_first"], note="AWQ plus speculative decoding",
                            cmd=["vllm", "serve", "Qwen/Qwen3-8B-AWQ", *VLLM, "--speculative-config", EAGLE]),
    "v35-bf16": dict(image="v35", layouts=["shared_first"], note="unquantized reference for quality",
                     cmd=["vllm", "serve", "Qwen/Qwen3-8B", *VLLM]),
    "sglang-fp8": dict(image="sgl", layouts=["shared_first"], note="second engine, same weights as v35-fp8",
                       cmd=["python3", "-m", "sglang.launch_server", "--model-path", "Qwen/Qwen3-8B-FP8", "--served-model-name", MODEL,
                            "--host", "0.0.0.0", "--port", str(PORT), "--context-length", "8192", "--enable-metrics"]),
}


def bench(name: str, levels: list, repeats: int) -> dict:
    """Runs inside the container."""
    import asyncio, sys
    sys.path.insert(0, "/root")
    import loadgen

    cfg, t0 = CONFIGS[name], time.monotonic()
    server = subprocess.Popen(cfg["cmd"])
    try:
        while True:
            if server.poll() is not None:
                raise RuntimeError(f"{name}: engine exited with code {server.returncode}; see the log above")
            if time.monotonic() - t0 > 1200:
                raise TimeoutError(f"{name}: engine not ready after 20 min")
            try:
                with urllib.request.urlopen(f"http://localhost:{PORT}/health", timeout=5) as r:
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(1)
        boot = round(time.monotonic() - t0, 1)
        print(f"[{name}] engine ready after {boot}s")
        runs = [asyncio.run(loadgen.run(f"http://localhost:{PORT}", MODEL, layout, levels, repeats, seed=i + 1))
                for i, layout in enumerate(cfg["layouts"])]
    finally:
        server.terminate()
    smi = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"],
                         capture_output=True, text=True).stdout.strip()
    secs = time.monotonic() - t0
    return {"config": name, "note": cfg["note"], "cmd": cfg["cmd"], "gpu": smi, "engine_ready_s": boot,
            "container_s": round(secs), "usd_estimate": round(secs * USD_PER_S, 3), "usd_per_s": USD_PER_S, "runs": runs}


GPU = dict(gpu="L4", cpu=4, memory=16384, timeout=75 * 60, max_containers=1,  # a hung run costs at most ~$1.40
           volumes={"/root/.cache/huggingface": hf_cache, "/root/.cache/vllm": vllm_cache})


@app.function(image=V21, **GPU)
def on_v21(name, levels, repeats): return bench(name, levels, repeats)


@app.function(image=V35, **GPU)
def on_v35(name, levels, repeats): return bench(name, levels, repeats)


@app.function(image=SGL, **GPU)
def on_sgl(name, levels, repeats): return bench(name, levels, repeats)


@app.function(gpu="L4", timeout=120)
def _smi():
    return subprocess.run(["nvidia-smi"], capture_output=True, text=True).stdout


@app.local_entrypoint()
def probe():
    print(_smi.remote())


@app.local_entrypoint()
def main(only: str = "", levels: str = "1,5,10,20,40", repeats: int = 2, force: bool = False):
    dest = HERE.parents[1] / "docs" / "benchmarks" / "campaign"
    dest.mkdir(parents=True, exist_ok=True)
    total, failed = 0.0, []
    for name in (only.split(",") if only else CONFIGS):
        path = dest / f"{name}.json"
        if path.exists() and not force:
            print(f"skip {name}: {path} exists (--force to redo)")
            continue
        fn = {"v21": on_v21, "v35": on_v35, "sgl": on_sgl}[CONFIGS[name]["image"]]
        try:
            res = fn.remote(name, [int(x) for x in levels.split(",")], repeats)
        except Exception as e:  # one engine failing must not waste the others
            print(f"FAILED {name}: {e}")
            failed.append(name)
            continue
        path.write_text(json.dumps(res, indent=1))
        total += res["usd_estimate"]
        print(f"saved {path} (~${res['usd_estimate']:.2f}; ~${total:.2f} so far)")
    if failed:
        raise SystemExit(f"failed: {', '.join(failed)}")
