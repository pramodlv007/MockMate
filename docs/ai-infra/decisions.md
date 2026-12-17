# Architecture decisions

All are **proposed** (2026-12-14) and need approval. Evidence is in [audit.md](audit.md).

## 1. Keep vLLM; compare others in isolation

**Decision.** vLLM stays the engine. SGLang and TensorRT-LLM get an isolated comparison (P2-3). TGI is excluded.

| Engine | Latest release | Position |
|---|---|---|
| vLLM | 0.35.0, 8 Dec 2026 | In use. FP8, AWQ, LoRA, EAGLE-3 and structured output already fit our needs |
| SGLang | 1.0.0, 4 Dec 2026 | Strongest challenger. Modal publishes an example with our exact model, on an H100 |
| TensorRT-LLM | 1.3.0, 20 Nov 2026 | Worth learning. More setup per model; L4 support to confirm |
| TGI | 3.3.7, Dec 2025 | Repository archived. Hugging Face points users to vLLM or SGLang |

**Switch only if** another engine gives at least 20% more goodput at equal quality on our prompts.

## 2. Build a small gateway instead of adopting one

**Problem.** Evaluation, question generation and the rubric grader each call providers their own way. Only evaluation has
routing, budgets or fallback logging.

**Decision.** Extract `llm_router.py` into a separate FastAPI service with an OpenAI-compatible API. Backends are config:
Modal vLLM, Gemini, the simulator. Build in this order:

1. Pass-through with streaming, token and latency metrics, trace propagation.
2. Deadlines, cancellation passed upstream, retries only before the first token.
3. Bounded queue that answers 429, circuit breaker per backend, health-based routing.
4. Budget and cost-aware routing, replacing today's daily GPU-seconds guard.

**Alternatives.**

| Option | Why not now |
|---|---|
| LiteLLM | Has most features, but its PyPI releases were compromised in March 2026 (1.82.7, 1.82.8) and reportedly again in 1.107.0. This process holds every provider key |
| Envoy AI Gateway | Good fit once there is a Kubernetes data plane; compare it in P2-4 |
| Keep the in-process router | Simplest, but leaves three call paths and cannot pool limits across processes |

**Trade-offs.** One more hop and one more thing to run. The 961 MB production host has no room for it, so it starts in the local
stack and the app keeps its current path until the gateway is proven. Prefix-aware routing waits until there are two
replicas; with one there is nothing to route between.

## 3. Leave production on EC2; learn Kubernetes on kind, then one short-lived GPU node

**Decision.** No migration. Build and break the cluster design on kind with the vLLM simulator at $0, then prove it on one
`g6.xlarge` (one L4) that Terraform creates and destroys in the same session.

**Why.** Most of the Kubernetes work (routing, scaling, draining, failure) does not need a GPU. The simulator exposes vLLM's
API and metrics. What it cannot show is real GPU scheduling, drivers, DCGM and weight loading, which is what the node is for.

| Option | Price found | Use |
|---|---|---|
| Modal L4 | $0.74/h GPU only, scales to zero | Benchmarks and current serving |
| EC2 `g6.xlarge`, us-east-2 | $0.80/h on demand; Spot quoted at $0.39-0.58 | GPU Operator and Nsight sessions |
| SageMaker `ml.g6.xlarge` | $1.13/h | Managed comparison only, about 40% over EC2 |
| EKS | Control plane extra; check the current rate | Only if the exam needs hands-on time |
| Bedrock custom import | Supports Qwen3; billed in 5-minute windows, rate to confirm | Managed comparison |
| OCI | Free tier is CPU only | No GPU exists there today |

**Sharing the GPU.** The L4 has no MIG support, so use time slicing. It gives no memory or fault isolation, and one vLLM server
takes most of the card, so it suits small models such as Whisper, not a second copy of the LLM.

**Not adopting yet:** KServe (one model does not need a serving platform), KubeRay and Ray Serve (no multi-node or Python model
graph), full llm-d (needs several replicas; P2-4 tries only its router). Revisit at two models or two GPU replicas.

## 4. No optimization ships without passing the quality gate

**Decision.** Freeze a hand-labelled set before the sweep. A candidate must stay within an agreed margin of the FP8 baseline on
agreement with the human labels and on the gap between strong and weak answers.

**Why.** Qwen already gave a weak answer 60-70 where Gemini gave 30. INT4 could make that worse while every speed number
improves. Fifty answers will catch large regressions, not small ones, so always report the confidence interval.
