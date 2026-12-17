# AI infrastructure roadmap

Created 2026-12-14 from [audit.md](audit.md). Decisions are in [decisions.md](decisions.md). This replaces
`.agent/workflows/production-rebuild.md` for infrastructure work.

## Direction (set 2026-12-14)

Traffic is 1-5 interviews a day. The plan is to **build and measure once, keep the evidence, then leave the public demo
running as cheaply as possible.** That means:

- Production stays on Gemini. No GPU runs in production; the Modal app scales to zero and only runs for benchmarks.
- All GPU work happens in one campaign inside Modal's $30 monthly credit. AWS GPU work (P2-2, P2-5) is optional.
- Kubernetes work happens on a local kind cluster with the vLLM simulator, at $0.

## Status

| Item | State |
|---|---|
| P0-1 evaluation path | **Done on branch `infra/eval-path-and-benchmarks`, not deployed.** Stall 15.1 s → 0.1 s; a 3 s timeout now fires at 3.1 s; questions graded in parallel. Question generation and uploads no longer block the server either |
| P0-2 Gemini | **Done on the branch.** `common/gemini.py`, `google-genai` SDK, model pinned by `GEMINI_MODEL`, uploads deleted after use, transcription sends audio only. **Not yet tried against the real API: no key here** |
| P0-3 Modal auth | **Done in code.** Takes effect on the next `modal deploy` |
| Site-wide daily cap | **Done on the branch.** `MAX_INTERVIEWS_PER_DAY_TOTAL`, default 25 |
| Tracebacks in API errors | **Fixed on the branch** (same wording as the unmerged `privacy-consent` branch) |
| P0-4 benchmark | **Built and checked against a fake engine**; not yet run on a GPU. See "Running the campaign" |
| P0-5 quality gate | Replaced for now by 18 answers written as strong, medium or weak (in the benchmark). A human-labelled set is still better |
| Everything else | Proposed |

## Running the campaign (needs your Modal login; ~$3-5 of the free credit)

```bash
pip install modal && modal token new                        # once
modal run inference/bench/modal_bench.py::probe              # ~1 cent: confirms the L4 and its driver
modal run inference/bench/modal_bench.py                     # all six configurations, ~2.5-3.5 h, resumable
python inference/bench/report.py                             # writes docs/benchmarks/campaign/README.md
```

| Configuration | What it isolates |
|---|---|
| `v21-fp8` | Today's deployment: the baseline |
| `v35-fp8` | Engine upgrade 0.21 → 0.35, then prompt order (current vs shared context first) on the same server |
| `v35-int4` | AWQ 4-bit weights |
| `v35-int4-eagle3` | Plus EAGLE-3 speculative decoding (the drafter was trained with thinking off, as we run it) |
| `v35-bf16` | Unquantized reference, for quality |
| `sglang-fp8` | Second engine, same weights |

Each one runs concurrency 1, 5, 10, 20 and 40 twice (5 is one interview's grading calls), plus the 18-answer quality check.
Results are saved after each configuration, so a failure costs only that one. Assumptions not yet checked on Modal: that
the L4 driver supports the CUDA 13.2 build vLLM 0.35 uses (`probe` shows the driver), and that SGLang 1.0 starts on an L4.

## After the campaign: what keeps running

| Item | Cost |
|---|---|
| Gemini, at 1-5 interviews a day | Estimated $0.04 per 10-minute interview (text $0.008, audio transcription ~$0.01, video analysis ~$0.02), so about $1.50-6 a month. Before the audio-only change it was about $0.05 |
| Gemini worst case | The site-wide cap of 25 a day limits it to about $1 a day. Also set a spend cap in Google AI Studio |
| EC2, S3, Supabase | Unchanged. Check the bill: a 1 GB instance plus a public IPv4 address is roughly $11 a month after the free tier |
| Modal | $0 when idle: both apps scale to zero, and the benchmark is not deployed at all |

Gemini figures come from the published per-token rates and per-second token counts, with an assumed 10 minutes per interview. Check
real usage in AI Studio after a week. Google's free tier would cost $0, but on that tier your users' recordings
may be used to improve Google's products, so the paid tier is the right choice for a public demo.

**Before deploying the branch:** run one real interview locally with a Gemini key, since the new SDK path has only been tested
with mocks.

## Two facts that shape the plan

**1. Decoding on an L4 is limited by memory bandwidth, not compute.** Each generated token reads all the weights once.
At the L4's 300 GB/s that caps a single request at roughly:

| Format | Weights on disk | Ceiling, one request | Measured |
|---|---|---|---|
| FP16 | 15.26 GiB (computed) | ~20 tok/s | not measured |
| FP8 (current) | 8.79 GiB | ~37 tok/s | 24.2 tok/s, including network and prefill |
| INT4 AWQ | 5.68 GiB | ~62 tok/s | not measured |

The ceiling is bandwidth divided by weights, leaving out the input embedding table. So the levers that matter are fewer
bytes per token (INT4), more tokens per pass (speculative decoding), and sharing each pass across requests (batching).

**2. Self-hosting does not save money at current traffic.** For the text calls of a five-question interview (about 6,400 tokens
in and 2,500 out, estimated from prompt sizes and recorded latencies):

| Option | Cost per interview |
|---|---|
| Gemini 3.5 Flash-Lite ($0.30 / $2.50 per million tokens) | ~$0.008 |
| Self-hosted, cold start | ~$0.11, about 13x more |
| Self-hosted, GPU kept busy | Equal at ~90 interviews/hour (~63 output tok/s sustained) |

The L4 rate is $0.74/hour for the GPU alone; CPU and memory are extra. Whether one L4 can sustain 63 tok/s within a
latency target is the first thing the benchmark should answer. The honest case for this platform is learning, control
over the model, and a measured break-even point. It is not "we cut costs".

## Priorities

Scores are 1 to 5: **L**earning, **C**areer relevance, practical **I**mpact, comple**X**ity. Effort is focused hours.

### P0: essential

| ID | Task | Effort | Cost | Needs | L/C/I/X |
|---|---|---|---|---|---|
| P0-1 | **Fix the evaluation path.** Move blocking work to threads, make the timeout real, grade questions in parallel | 5 h | $0 | none | 3/3/5/2 |
| P0-2 | **Put Gemini back under control.** Model name in config, `google-genai` SDK, drop ignored sampling settings, stop returning tracebacks | 4 h | <$1 | Gemini key | 1/2/5/2 |
| P0-3 | **Close the open GPU endpoint** with Modal proxy auth | 1 h | <$1 | Modal | 2/3/4/1 |
| P0-4 | **Benchmark harness and baseline.** MockMate-shaped prompts, fixed seeds, config saved with every result | 10 h | ~$4 | Modal, P0-3 | 5/5/4/3 |
| P0-5 | **Quality gate.** 50 labelled answers, agreement and score-gap thresholds | 8 h, mostly your labelling | <$2 | your judgement | 3/4/5/2 |

### P1: performance and reliability

| ID | Task | Effort | Cost | Needs | L/C/I/X |
|---|---|---|---|---|---|
| P1-1 | **Optimization sweep on L4** (table below) | 12 h | ~$8 | P0-4, P0-5 | 5/5/4/3 |
| P1-2 | **Cold start.** GPU memory snapshots; 466 s recorded baseline | 8 h | ~$4 | P0-4 | 4/5/4/3 |
| P1-3 | **Inference gateway**, extracted from `llm_router.py` | 20 h | $0 | P0-1 | 5/5/4/4 |
| P1-4 | **Traces, metrics, SLOs** from API to gateway to vLLM; Grafana dashboard; alerts | 12 h | $0 local | P1-3 | 4/5/4/3 |
| P1-5 | **Local Kubernetes inference stack** on kind with the llm-d vLLM simulator: probes, draining, network policy, RBAC, PDB, quotas, canary | 16 h | $0 | Docker on the Mac | 4/5/3/3 |
| P1-6 | **Autoscaling comparison** on the simulator: CPU HPA vs KEDA on queue depth, concurrency and KV cache, under spikes | 10 h | $0 | P1-5 | 5/5/3/3 |
| P1-7 | **Failure drills:** kill, stall, reject, partition, OOM; record recovery time | 8 h | $0 | P1-3, P1-5 | 4/5/4/3 |
| P1-8 | **CI release gates:** chart lint, gateway load test on the simulator, quality gate, manual GPU regression job | 8 h | ~$1/run | P0-5, P1-3 | 3/4/4/2 |

### P2: depth and differentiation

| ID | Task | Effort | Cost | Needs | L/C/I/X |
|---|---|---|---|---|---|
| P2-1 | **CUDA/Triton lab** (below) | 40 h | ~$10 | P0-4 | 5/5/1/5 |
| P2-2 | **Real GPU node on Kubernetes:** one AWS `g6.xlarge`, k3s, GPU Operator, DCGM, time slicing, real vLLM; Terraform with automatic teardown | 16 h | ~$5-10 | AWS GPU quota, P1-5 | 5/5/2/4 |
| P2-3 | **Engine comparison:** vLLM, SGLang, TensorRT-LLM on the same L4 and prompts | 14 h | ~$10 | P0-4, P0-5 | 4/5/2/4 |
| P2-4 | **Inference routing:** Gateway API InferencePool with the llm-d picker, against plain round robin | 12 h | $0 on simulator | P1-5 | 4/5/2/4 |
| P2-5 | **Managed vs self-hosted:** Bedrock custom import and SageMaker against our numbers | 8 h | ~$5 | P0-4 | 3/4/2/2 |
| P2-6 | **Model lifecycle:** pinned revisions, promotion record, one-command rollback | 8 h | $0 | P0-5, P1-8 | 3/4/3/2 |

### P3: experimental or expensive, separate approval each

| ID | Task | Cost | Note |
|---|---|---|---|
| P3-1 | Tensor vs pipeline parallelism, NCCL measurements on 2x L4 | ~$5 | L4s connect over PCIe only, so expect communication to dominate. Useful to show when *not* to do it |
| P3-2 | Prefill/decode disaggregation, KV transfer | ~$10 | Prompts are ~1,100 tokens; little to gain. Do it on the simulator first |
| P3-3 | KV offload to CPU | ~$3 | Only worth testing if P0-4 shows KV pressure |
| P3-4 | Multi-node, expert parallelism, distributed weight loading | $50+ | No workload here needs it |

Total through P2 is roughly **$50-60** of GPU time. Modal gives $30/month of credit, so most Modal work fits inside it if
spread over two months. The AWS items (P2-2, P2-5) do not. These are estimates, not quotes.

## Original two-week plan (about 28 hours)

| Days | Work | Done when |
|---|---|---|
| 1-2 | P0-1, P0-2, P0-3 | `event_loop_stall.py` shows a stall under 0.2 s and the 3 s timeout fires at 3 s; unauthenticated requests no longer start a GPU |
| 3-5 | P0-4 harness; baseline with FP8, current flags and current prompts | A committed report with TTFT, TPOT, throughput and goodput at 1 to 32 concurrent requests |
| 5-7 | P0-5 labelling, alongside | Frozen, hashed dataset; current Qwen and Gemini scores recorded |
| 8-11 | P1-1: prompt order, then INT4, then speculation | Each change measured alone, with its quality result |
| 12-14 | P1-2 snapshots; write-up | Cold start before and after, at least 5 runs each |

**The interview story this should produce:** "I found the workload was bandwidth-bound and its prefix cache was doing nothing,
changed X and Y, and moved goodput from A to B at the same quality." A and B come from the runs.

## Technique decisions

| Technique | Verdict | Why |
|---|---|---|
| Continuous batching, PagedAttention, CUDA graphs, chunked prefill | Already in vLLM; measure and tune | New requests join the running batch at each step, and KV memory is allocated in blocks. We have only ever sent one request at a time |
| Prefix caching | **Do: reorder the prompt** | Reuses KV blocks for an identical leading span. 1.2% to 68.3% reusable. Helps TTFT, not decode |
| INT4 (AWQ / GPTQ W4A16) | **Do** | 35% fewer bytes per token and ~3 GiB more KV space. Risk is grading quality |
| FP16 / BF16 | Measure as quality reference | Fits in 24 GB with little KV room |
| INT8 | Skip | Same size as FP8; the L4 runs FP8 natively |
| Speculative decoding | **Do: n-gram, then EAGLE-3** | Drafts several tokens and verifies them in one pass. Best at low concurrency; can lose when the batch is full. Published Qwen3-8B drafter adds 1.9 GiB |
| Context length | Do with the baseline | Measure real prompt lengths, then set the limit. 6 GiB of KV is about 44,000 tokens |
| Priority and admission control | Do in the gateway first | Newer vLLM also has queue limits (`--max-num-queued-reqs`) |
| Streaming | Gateway feature | Results are read after the job, so users gain little; needed to measure TTFT |
| FlashAttention | Comes with the engine | Study it in the CUDA lab |
| GPU snapshots | **Do** | Restores an initialised process. Alpha on Modal; its docs warn about `torch.compile`. Cannot remove time spent waiting for a free L4 |
| CPU offload, disaggregation, multi-GPU | P3 | The model fits on one GPU and prompts are short |

**Upgrade first:** 0.21.0 to 0.35.0 changes things we set. `gpu_memory_utilization` should now be left out, cache blocks grow
from 16 to 64 tokens, the old model runner is gone, and the default build is CUDA 13.2. Baseline the old version, upgrade
on its own, then run the sweep on the new one.

## Benchmark rules

- **Tools:** AIPerf (NVIDIA's successor to GenAI-Perf) for load, GuideLLM to cross-check one configuration.
- **Workloads:** grading (~1,100 in / 300 out), summary (~900 in / 1,000 out), segmentation (~2,000 in / 2,000 out).
- **Load:** concurrency 1, 2, 4, 8, 16, 32, plus random arrivals and a burst of one interview's five calls.
- **Draft SLO, to confirm from the baseline:** grading p95 under 15 s, TTFT p95 under 2 s, errors under 1%. Goodput counts
  only requests that meet all three.
- Run the client inside Modal so the home network is not measured. Warm up first; at least 3 repeats; report the spread.
- One change at a time. Record the engine version, flags, model revision, GPU and cost. Publish regressions too.

## Autoscaling hypothesis (P1-6)

Scale on **waiting requests**, with running requests per replica as the steady signal and KV-cache use as a safety limit.
GPU utilization is a poor signal because it sits near 100% at very different loads. TTFT reacts too late: by the time it
rises, users are waiting. With a cold start of several minutes, no reactive rule can absorb a short spike, so compare
every policy with simply keeping one replica warm. Simulator results show control-loop behaviour, not GPU performance.

## CUDA lab (P2-1), in `gpu-lab/`, never imported by the app

1. Memory basics: coalesced vs strided access, shared memory, pinned vs pageable copies, streams, events.
2. Parallel reduction and matrix multiply, compared with cuBLAS.
3. **Main experiment:** a 4-bit grouped matrix-vector kernel, the core of INT4 decoding, in CUDA C++ and Triton, exposed as a
   PyTorch extension. Compare with FP16 `torch.matmul` and vLLM's own W4A16 kernel. Success is explaining the gap with a
   roofline plot, not beating the optimized kernel.
4. Nsight Systems and Nsight Compute traces. Nsight Compute needs hardware counters that serverless containers usually
   block, so plan those sessions on the `g6.xlarge` from P2-2.

## Certification overlap

| Exam | Tasks |
|---|---|
| CKA | P1-5, P1-6, P1-7, P2-2: scheduling, probes, RBAC, network policy, storage, node failure |
| AWS Solutions Architect | P2-2, P2-5: Spot, quotas, IAM, VPC, cost trade-offs |
| AWS ML Engineer | P0-5, P1-8, P2-5, P2-6: endpoints, registry, monitoring, CI/CD for models |

## Record for every finished task

Save to `docs/ai-infra/experiments/<id>.md`: problem, mechanism, why this option, alternatives, implementation, measured
results with raw data, trade-offs, interview questions. Resume lines are written only from these files.

## Approval needed before

- Any Modal run (credit), any AWS GPU instance, any EKS or SageMaker resource.
- Installing Docker and Kubernetes tools on the Mac.
- Turning the self-hosted model on in production.
- Moving production off EC2. Not proposed.

## Open questions

- Real interviews per day. It decides whether a warm GPU can ever make sense.
- Is the Modal app still deployed, and how much credit is left this month?
- Does the AWS account have a G-instance quota? Increases can take days, so ask early.

## Sources

[vLLM releases](https://github.com/vllm-project/vllm/releases) ·
[Gemini deprecations](https://aistudio.google.com/docs/deprecations) ·
[Gemini pricing](https://aistudio.google.com/docs/pricing) ·
[Modal pricing](https://modal.com/pricing) ·
[Modal snapshots](https://modal.com/docs/guide/memory-snapshots) ·
[Modal proxy auth](https://modal.com/docs/guide/webhook-proxy-auth) ·
[AIPerf](https://github.com/ai-dynamo/aiperf) ·
[GuideLLM](https://github.com/vllm-project/guidellm) ·
[EKS inference autoscaling](https://docs.aws.amazon.com/eks/latest/userguide/ml-inference-autoscaling-hpa-keda.html) ·
[llm-d simulator](https://github.com/llm-d/llm-d-inference-sim) ·
[NVIDIA L4](https://www.nvidia.com/en-us/data-center/l4/) ·
[Generative AI on Kubernetes](https://www.oreilly.com/library/view/generative-ai-on/9781098171919/) (chapters 2, 3 and 5 match P2-2 and P1-4; only its public listing was read)
