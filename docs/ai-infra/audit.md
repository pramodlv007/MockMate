# AI infrastructure audit (2026-12-14, commit `a4789b2`)

Each finding says how it was checked:
**[ran]** executed, **[live]** observed on the running site, registry or CI, **[read]** from code only,
**[recorded]** taken from an earlier benchmark in `docs/benchmarks/`, not re-run.

No GPU was used for this audit. There was no Modal, AWS or OCI access, so whether the Modal app or an OCI VM is
currently deployed is **unknown**.

> **Update:** problems 1, 2, 3, 4 and 9 are fixed on branch `infra/eval-path-and-benchmarks` (not deployed yet).
> See the status table in [roadmap.md](roadmap.md).

## What actually runs

```
Production   browser -> nginx -> one FastAPI process on EC2 (961 MB RAM, 8 GB disk) -> Gemini
                                   evaluations run inside that same process (no REDIS_URL)

Exists, off  backend llm_router -> Modal: vLLM 0.21.0 + Qwen3-8B-FP8 on one L4, scale to zero
                                -> Modal: faster-whisper on a second L4 (nothing calls it)

In git only  Helm chart, k3s on OCI, Terraform, Prometheus/Grafana values
```

Three corrections to how this stack is usually described:

1. **The self-hosted model serves no production traffic.** `GET /evaluation/health` returns
   `"self_hosted_llm": false`. [live]
2. **There is no GPU on OCI or in Kubernetes.** The OCI Terraform creates one Arm CPU VM. The rendered Helm chart has no
   GPU resource, toleration or model server. The only GPU work so far is on Modal. [ran, read]
3. **Nothing scrapes production metrics.** The API exports Prometheus metrics, but the Prometheus config only exists for
   the k3s setup, which is not what serves the site. [read]

## Problems, worst first

| # | Finding | Evidence |
|---|---|---|
| 1 | **An evaluation freezes the whole API.** `_evaluate` is `async` but makes blocking calls (Gemini upload, transcription, vision, ffmpeg, `httpx.post`, `time.sleep`). Production has one uvicorn process and no queue, so every user waits. | [ran] 15.1 s stall with a 12 s readiness budget; the default budget is 480 s. `inference/experiments/event_loop_stall.py`. Production's lack of `REDIS_URL` comes from the 12 Nov diagnose run. |
| 2 | **The worker's timeout cannot fire.** `asyncio.wait_for` cannot interrupt blocking code, so a stuck evaluation never reaches the retry or error path. | [ran] a 3 s timeout returned normally after 15.2 s |
| 3 | **The production model changed on 1 December without a code change.** Google now routes `gemini-2.5-flash` to `gemini-3.5-flash-lite` and ignores `temperature`. The Qwen-vs-Gemini scores in `phase3-router.md` describe a model that is no longer served, and the rubric judge's "temperature 0 for every judge" rule no longer holds on Gemini. The `google-generativeai` SDK is archived. | Google deprecations page and changelog; GitHub. Model name is hard-coded in [evaluation](../../backend/services/evaluation/main.py), [questions](../../backend/services/question/engine.py) and [rubric](../../backend/services/rubric/grader.py). |
| 4 | **Anyone with the Modal URL can spend the GPU budget.** Modal web functions are public by default and any request starts a container. vLLM checks its key only on `/v1`, so `/health` and `/metrics` are open. The router's daily budget counts only its own calls. | [read] plus Modal docs. `max_containers=1` caps each service at about $18/day. Fix: `requires_proxy_auth=True`. |
| 5 | **Prefix caching is on but does nothing for grading.** The prompt puts the question and answer before the resume and job description, so prompts from one interview differ almost from the first token. | [ran] 1.2% of prompt tokens reusable now, 68.3% with shared context first (64.8% with the 64-token blocks newer vLLM uses). `inference/experiments/prefix_reuse.py` |
| 6 | **Continuous batching is on but never used.** Grading calls run one at a time and the worker takes one job at a time, so the GPU only ever sees a batch of one. | [read] |
| 7 | **There is no quality gate.** `rubric_eval/run.py` is sound (kappa, F1, bootstrap CI), but the labelled answers it needs are not in the repo. It also tests the rubric grader, not the interview scorer that was moved to Qwen. | [ran] no data file in any branch |
| 8 | **`make deploy` would fail today.** The chart renders, but CI no longer pushes the frontend image and builds the backend for amd64 only, while the k3s node is Arm. `MODAL_LLM_URL` and `INFERENCE_TOKEN` appear in neither the chart nor `.env.example`. | [ran] frontend image at HEAD: 404; backend image: linux/amd64 |
| 9 | **API errors return full tracebacks to the caller.** | [read] global handler in [app_consolidated.py](../../backend/app_consolidated.py) |
| 10 | **Earlier throughput numbers are not decode speed.** `checks.py` divides tokens by total request time, including network and prefill. TTFT, TPOT, batch throughput and KV-cache use have never been measured. | [read] |

## What is done and should not be redone

| Area | State |
|---|---|
| vLLM on Modal: FP8, CUDA graphs, compile cache, LoRA loading, thinking off, bearer auth | Working when last run [recorded]. Eager vs compiled was measured: 10.5 vs 24.2 tok/s end to end |
| Router: readiness wait, fallback reasons, JSON validation, daily budget, per-call log | Working, 8 tests. This is the seed of the gateway |
| arq queue and worker: retries, dedupe, graceful shutdown | Written, not used in production |
| Helm chart: probes, non-root, HPA, TLS, PodMonitor, dashboard | Lints and renders [ran]. CPU workloads only |
| CI/CD: tests, image smoke test against Postgres, deploy with rollback | Working [live] |
| Tests | 40 pass [ran] |
| Terraform: OCI VM, AWS IAM, S3 expiry, budget alert | Written; apply state unknown |

## Stale or dead files

- README says the backend does not call `inference/`; it can since `d5d55af`, but the feature is off.
- `docker-compose.yml` builds `services/gateway`, which no longer exists.
- `backend/Dockerfile` starts `app.main`, which no longer exists.
- `wake_services.py` (old Render URLs), `temp_out.txt` (a saved API response containing a user ID) and
  `.agent/workflows/production-rebuild.md` (a Mongo/RabbitMQ plan that was dropped) are leftovers.

## Gap against a production inference platform

| Capability | MockMate | Gap |
|---|---|---|
| Serving | One replica, Modal only | No baseline, engine 14 minor versions behind (0.21.0 vs 0.35.0) |
| Gateway | Router inside one service; questions and rubric call providers directly | No streaming, circuit breaker, cancellation, token accounting or shared limits |
| Kubernetes GPU | None | Device plugin/GPU Operator, scheduling, weight cache, long startup probes, draining |
| Autoscaling | CPU-based HPA on the API | CPU says nothing about GPU load; needs queue depth and concurrency |
| Observability | App metrics defined, not collected | Engine and GPU metrics, traces, SLOs, alerts |
| Release safety | Unit tests | Quality gate, performance regression gate, canary, model versioning |
| GPU engineering | None | Profiling, kernels |
