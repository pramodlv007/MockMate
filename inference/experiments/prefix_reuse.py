"""Shared-prefix tokens between the grading prompts of one interview: current order vs shared-context-first.

  curl -sL https://huggingface.co/Qwen/Qwen3-8B/resolve/main/tokenizer.json -o /tmp/qwen3-tokenizer.json
  python inference/experiments/prefix_reuse.py /tmp/qwen3-tokenizer.json   # needs backend requirements + tokenizers

Offline upper bound on what vLLM's prefix cache can reuse; it measures no latency. Prompts come from the real
_evaluate_single_question; resume/JD/answers are synthetic, cut to the code's own limits (2000 / 600 chars)."""
import os, sys
from pathlib import Path
os.environ.update(SECRET_KEY="x"*32, REFRESH_SECRET_KEY="y"*32, INTERNAL_API_TOKEN="t", POSTGRES_SERVER="localhost")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from tokenizers import Tokenizer
from services.evaluation import main as m
tok = Tokenizer.from_file(sys.argv[1])
resume = ("Backend engineer, 3 years. Built a payments ledger in Go and Postgres handling 2,000 requests per second. "
  "Led a migration from EC2 to Kubernetes with blue-green releases. Wrote Python ETL jobs on Airflow, cut nightly runtime from 5h to 50m. "
  "Added Prometheus alerts and on-call runbooks. Interned on a search relevance team working on ranking features and A/B tests. ")*8
jd = "We need a backend engineer with strong distributed systems knowledge, Python or Go, SQL, Kubernetes, observability and clear communication. "*6
skills = "Python, Go, SQL, Postgres, Redis, Kafka, Docker, Kubernetes, Terraform, AWS, Airflow, Prometheus, Grafana, gRPC, REST, React"
qa = [("Tell me about a time you handled a production outage.", "Our API went down at 2am. I checked dashboards and saw the connection pool was exhausted, so I rolled back the last deploy and added an alert. "*5),
 ("How would you design a URL shortener?", "I would generate ids with base62, store them in a key value store, put a cache in front, and think about read heavy traffic. "*5),
 ("Why do you want to work here?", "I like the product and I think I can learn a lot from the team while contributing on the backend side. "*5),
 ("Explain a process versus a thread.", "A process has its own memory space, threads share memory, so they are cheaper to create but need locks. "*5),
 ("Describe a conflict with a teammate.", "We disagreed on a design so we wrote both up, compared them with data, and picked the one with lower risk. "*5)]
cap = []
m._llm = lambda p, **k: cap.append(p)
for q, a in qa: m._evaluate_single_question(q, a, jd, "Acme", resume, skills, "neutral", "standard")
def reorder(p):  # move the two per-question blocks to the end; same text otherwise
    i = p.index("QUESTION: "); j = p.index("CANDIDATE'S RESUME"); return p[:i] + p[j:] + "\n\n" + p[i:j].rstrip()
chat = lambda p: f"<|im_start|>user\n{p}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
def stats(ps):
    ids = [tok.encode(chat(p)).ids for p in ps]
    def common(a, b):
        n = 0
        while n < min(len(a), len(b)) and a[n] == b[n]: n += 1
        return n
    tot = sum(map(len, ids)); print("  prompt tokens each:", [len(x) for x in ids])
    for bs in (16, 64):  # vLLM reuses whole blocks only
        hit = sum(max(common(ids[k], ids[j]) for j in range(k))//bs*bs for k in range(1, len(ids)))
        print(f"  block {bs}: reusable {hit}/{tot} prompt tokens = {100*hit/tot:.1f}%")
print("current order"); stats(cap); print("shared context first"); stats([reorder(p) for p in cap])
