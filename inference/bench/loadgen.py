"""Closed-loop load generator for MockMate's grading call, for any OpenAI-compatible server.

One "interview" is five grading requests that share a resume and job description. At concurrency 5 the server sees one
interview at a time, at 20 four at once. Every interview in a run is unique, so the prefix cache can only reuse what real
traffic could: the context shared inside one interview.

  python inference/bench/loadgen.py http://localhost:8000 --model qwen3-8b --levels 1,5 --repeats 1

All candidates are synthetic. Needs aiohttp.
"""
import argparse, asyncio, json, random, re, statistics, subprocess, time, urllib.request
from pathlib import Path

LEVELS = (1, 5, 10, 20, 40)
SLO_TTFT_S, SLO_E2E_S = 2.0, 15.0       # goodput counts only requests that meet both and return valid JSON
MAX_TOKENS, TEMPERATURE = 2048, 0.4     # same as backend/services/evaluation/llm_router.py

# (question, strong answer, medium answer, weak answer). The quality order is by construction, not human-labelled.
QA = [
 ("Tell me about a time you handled a production outage.",
  "In March our checkout API started returning 500s at 2am and I was on call. I saw the Postgres connection pool was exhausted, traced it to a release from that evening that opened a connection per item in the cart, and rolled it back within eleven minutes. Then I reproduced it in staging, fixed the query to batch the lookups, added an alert at 80 percent pool usage and wrote the postmortem. We lost about 300 orders and recovered 260 by replaying the queue. It has not happened again in the eight months since.",
  "Our API went down one night and I was on call. I looked at the dashboards and saw the database had too many connections, so I rolled back the last deploy and it came back. After that we added an alert so we would notice sooner next time.",
  "Yeah we had some outages. Usually the team just restarts the service and it works again. I helped with that a few times."),
 ("How would you design a URL shortener?",
  "First I'd pin down load: say 100 million new links a month and a 100 to 1 read ratio, so roughly 40 writes and 4,000 reads a second. I'd generate ids from a range allocator and base62 encode them, which avoids the collisions you get from truncated hashes. Storage is a key-value table partitioned by the short code, with a read-through cache because traffic is very skewed. I'd return 302 instead of 301 so we keep click analytics, and send click events through a queue so redirects never wait for them. The main risk is hot keys, which the cache and a CDN absorb.",
  "I would create a short id, probably base62, and store the mapping in a database. Reads are much more common than writes so I'd put Redis in front. For scale I'd shard the database and maybe use a CDN.",
  "I'd make a table with the long URL and the short URL and look it up when someone clicks. That should be fine for most cases."),
 ("Explain the difference between a process and a thread.",
  "A process has its own virtual address space and file descriptors, while threads in a process share them and only have their own stack and registers. That makes threads cheaper to create and switch between, and lets them share data without copying, but it means races, so you need locks or message passing. A crash in one thread can take down the whole process, which is why browsers isolate tabs in processes. In CPython the global interpreter lock also means threads help with I/O but not CPU-bound work, where I'd use multiple processes.",
  "A process has its own memory and threads share memory inside a process. Threads are lighter but you have to use locks so they don't change the same data at the same time.",
  "They are kind of the same thing, a thread is just a smaller process. You use them to make programs faster."),
 ("Describe a disagreement with a teammate and how you resolved it.",
  "A teammate wanted to split our monolith before a launch and I thought the two month delay was too risky. Instead of arguing, I profiled our deploys and found one module caused 70 percent of the build time. I showed them the data and proposed extracting only that module. They pushed back on ownership, which was fair, so we agreed they would own the new service. It took a week, deploys went from 25 minutes to 9, and we launched on time. I learned to bring measurements earlier.",
  "We disagreed on whether to split a service. We both wrote down pros and cons and talked to our lead, and we decided to split just part of it. It worked out fine in the end.",
  "I don't really have disagreements with people. If someone wants to do it their way I usually just let them."),
 ("How do you decide what to put behind a cache?",
  "I look at read to write ratio, how expensive the source is and how stale the data may be. For our product page the query took 180 milliseconds, was read about 500 times per write and could be a minute old, so I cached it with a 60 second TTL and jitter to avoid everything expiring together. I invalidate on write only where staleness is visible to the user, like stock levels. I also track hit rate and load test with the cache cold, because a cache that hides an overloaded database is an outage waiting to happen.",
  "I cache things that are read often and don't change much. I usually set a TTL of a few minutes and use Redis. You have to be careful about stale data.",
  "I would cache everything because it makes things faster. Redis is really fast."),
 ("How do you make sure a database migration is safe?",
  "I use expand and contract. First add the new column as nullable, so it doesn't rewrite the table or hold a long lock, and deploy code that writes both. Then backfill in batches of a few thousand rows with a pause, watching replication lag. After checking counts and a sample of values I switch reads, and only drop the old column a release later so rollback stays possible. I set a lock timeout so the migration fails instead of queueing every query behind it. I rehearse on a production-sized copy to get real timings.",
  "I test the migration in staging first and take a backup. Then I run it at a quiet time and check the app still works. If something breaks I restore the backup.",
  "We use an ORM so it handles the migrations. I just run the command and it updates the database."),
]
TIERS = ("strong", "medium", "weak")

_WORK = ("Built a payments ledger in Go and Postgres handling 2,000 requests per second", "Moved 14 services from EC2 to Kubernetes with blue-green releases",
 "Cut a nightly Airflow pipeline from five hours to fifty minutes", "Introduced Prometheus alerting and on-call runbooks for a team of eight",
 "Designed a Kafka event bus used by six product teams", "Reduced p99 search latency from 900 ms to 210 ms by reworking the index",
 "Led the rollout of feature flags across the web and mobile apps", "Wrote a Python SDK adopted by forty external customers",
 "Replaced a cron-based billing job with an idempotent queue worker", "Added contract tests that cut integration failures by half",
 "Mentored three junior engineers through their first production launches", "Tuned Postgres autovacuum and removed weekly maintenance downtime",
 "Built an internal deployment tool with one-click rollback", "Scaled a websocket gateway to 60,000 concurrent connections",
 "Migrated a Django monolith's auth module to a separate service", "Implemented rate limiting that stopped a credential-stuffing attack",
 "Automated AWS infrastructure with Terraform modules shared by four teams", "Improved unit test coverage of the pricing engine from 35 to 85 percent")
_NEED = ("distributed systems", "Python or Go", "relational databases and query tuning", "Kubernetes in production", "event-driven design",
         "observability and on-call experience", "clear written communication", "API design", "cloud cost awareness", "security basics")


def interview(seed: int) -> dict:
    """A unique synthetic candidate and job, about the size production sends (resume cut at 2,000 chars, JD at 600)."""
    r = random.Random(seed)
    jobs = r.sample(_WORK, 14)
    resume = f"Candidate {seed}. Backend engineer, {r.randint(2, 12)} years of experience. " + " ".join(
        f"{w}, in {r.randint(2015, 2026)}, as part of project {r.randint(100, 999)}." for w in jobs)
    jd = (f"Opening {r.randint(1000, 9999)}: backend engineer. We are looking for strong experience with "
          + ", ".join(r.sample(_NEED, 7)) + ". You will own services end to end, take part in on-call and work closely with product. ") * 2
    skills = ", ".join(r.sample(("Python", "Go", "SQL", "Postgres", "Redis", "Kafka", "Docker", "Kubernetes", "Terraform", "AWS", "Airflow", "gRPC", "React"), 9))
    return {"RESUME": resume[:2000], "JD": jd[:600], "SKILLS": skills, "COMPANY": f"Acme {seed}"}


TEMPLATE = Path(__file__).with_name("grading_prompt.txt")


def prompt(ctx: dict, question: str, answer: str, layout: str) -> str:
    """layout "current" is production's prompt. "shared_first" moves the question and answer to the end, text unchanged,
    so everything one interview's prompts have in common comes first and can be reused from the prefix cache."""
    t = TEMPLATE.read_text(encoding="utf-8")
    if layout == "shared_first":
        i, j = t.index("QUESTION: "), t.index("CANDIDATE'S RESUME")
        t = t[:i] + t[j:] + "\n\n" + t[i:j].rstrip()
    elif layout != "current":
        raise ValueError(layout)
    for k, v in {**ctx, "QUESTION": question, "ANSWER": answer}.items():
        t = t.replace(f"@@{k}@@", v)
    return t


def graded(text: str):
    """The reply's JSON object if the backend would accept it, else None (same rule as llm_router._json_object)."""
    try:
        o = json.loads(text[text.index("{"): text.rindex("}") + 1])
        return o if isinstance(o, dict) and "scores" in o and 0 <= float(o["overall"]) <= 100 else None
    except (ValueError, KeyError, TypeError):
        return None


async def request(session, url, model, text) -> dict:
    body = {"model": model, "messages": [{"role": "user", "content": text}], "temperature": TEMPERATURE, "max_tokens": MAX_TOKENS,
            "stream": True, "stream_options": {"include_usage": True}, "chat_template_kwargs": {"enable_thinking": False}}
    t0, first, last, out, usage, finish = time.perf_counter(), None, None, [], {}, None
    try:
        async with session.post(f"{url}/v1/chat/completions", json=body) as r:
            if r.status != 200:
                return {"ok": False, "error": f"http_{r.status}", "e2e": time.perf_counter() - t0}
            async for raw in r.content:
                line = raw.decode().strip()
                if not line.startswith("data:") or line == "data: [DONE]":
                    continue
                ev = json.loads(line[5:])
                usage = ev.get("usage") or usage
                for c in ev.get("choices", []):
                    finish = c.get("finish_reason") or finish
                    if c.get("delta", {}).get("content"):
                        last = time.perf_counter()
                        first = first or last
                        out.append(c["delta"]["content"])
    except Exception as e:
        return {"ok": False, "error": type(e).__name__, "e2e": time.perf_counter() - t0}
    if first is None or not usage:
        return {"ok": False, "error": "empty", "e2e": time.perf_counter() - t0}
    n, reply = usage["completion_tokens"], graded("".join(out))
    return {"ok": True, "valid": reply is not None, "overall": float(reply["overall"]) if reply else None, "finish": finish,
            "ttft": first - t0, "e2e": last - t0, "tpot": (last - first) / (n - 1) if n > 1 else None,
            "in": usage["prompt_tokens"], "out": n}


def counters(url) -> dict:
    """Prometheus samples summed by name ({} if the engine exposes none)."""
    out = {}
    try:
        with urllib.request.urlopen(f"{url}/metrics", timeout=5) as r:
            for m in re.finditer(r"^([a-zA-Z_:]+)(?:\{[^}]*\})? ([-+0-9.eE]+)$", r.read().decode(), re.M):
                out[m[1]] = out.get(m[1], 0.0) + float(m[2])
    except OSError:
        pass
    return out


def gpu() -> list:
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,power.draw,temperature.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5).stdout
        return [float(x) for x in o.strip().splitlines()[0].split(",")]
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return []


async def sample(url, rows):
    while True:
        c, g = await asyncio.gather(asyncio.to_thread(counters, url), asyncio.to_thread(gpu))
        rows.append({"running": c.get("vllm:num_requests_running"), "waiting": c.get("vllm:num_requests_waiting"),
                     "kv": c.get("vllm:kv_cache_usage_perc"),
                     **dict(zip(("util", "mem_mib", "power_w", "temp_c"), g))})
        await asyncio.sleep(1)


def pct(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, round(p / 100 * (len(xs) - 1)))], 4) if xs else None


async def level(session, url, model, layout, conc, n, seed0) -> dict:
    jobs = []
    for i in range(n):
        iv = seed0 + i // 5
        q, *answers = QA[i % len(QA)]
        # The interview number keeps repeated questions from sharing a cached prefix across interviews.
        jobs.append(prompt(interview(iv), f"(Interview {iv}) {q}", random.Random(seed0 + i).choice(answers), layout))
    slots, samples, before = asyncio.Semaphore(conc), [], counters(url)

    async def one(text):
        async with slots:
            return await request(session, url, model, text)
    sampler = asyncio.create_task(sample(url, samples))
    t0 = time.perf_counter()
    rows = await asyncio.gather(*map(one, jobs))
    wall = time.perf_counter() - t0
    sampler.cancel()
    after = counters(url)
    delta = lambda k: after.get(k, 0) - before.get(k, 0)
    ratio = lambda a, b: round(delta(a) / delta(b), 4) if delta(b) else None
    col = lambda k: [s[k] for s in samples if s.get(k) is not None]
    peak = lambda k: max(col(k), default=None)
    ok = [r for r in rows if r["ok"]]
    good = [r for r in ok if r["valid"] and r["ttft"] <= SLO_TTFT_S and r["e2e"] <= SLO_E2E_S]
    dist = lambda k: {f"p{p}": pct([r[k] for r in ok if r[k] is not None], p) for p in (50, 95, 99)}
    return {
        "concurrency": conc, "requests": n, "wall_s": round(wall, 2), "errors": n - len(ok),
        "invalid_json": sum(not r["valid"] for r in ok),
        "ttft_s": dist("ttft"), "tpot_s": dist("tpot"), "e2e_s": dist("e2e"),
        "out_tok_s": round(sum(r["out"] for r in ok) / wall, 1), "in_tok_s": round(sum(r["in"] for r in ok) / wall, 1),
        "req_s": round(len(ok) / wall, 3), "goodput_req_s": round(len(good) / wall, 3), "slo_met": round(len(good) / n, 3),
        "prefix_hit_rate": ratio("vllm:prefix_cache_hits_total", "vllm:prefix_cache_queries_total"),
        "spec_accept_rate": ratio("vllm:spec_decode_num_accepted_tokens_total", "vllm:spec_decode_num_draft_tokens_total"),
        "preemptions": delta("vllm:num_preemptions_total"), "kv_peak": peak("kv"), "waiting_peak": peak("waiting"),
        "gpu_util_mean": round(statistics.mean(col("util")), 1) if col("util") else None,
        "gpu_mem_peak_mib": peak("mem_mib"), "power_w_mean": round(statistics.mean(col("power_w")), 1) if col("power_w") else None,
        "rows": [{k: round(v, 4) if isinstance(v, float) else v for k, v in r.items()} for r in rows],
    }


async def quality(session, url, model, layout, repeats) -> dict:
    """Do scores still separate strong, medium and weak answers? The same 18 answers for every configuration."""
    ctx, slots = interview(7), asyncio.Semaphore(6)

    async def one(qi, tier):
        async with slots:
            r = await request(session, url, model, prompt(ctx, QA[qi][0], QA[qi][1 + tier], layout))
            return qi, tier, r.get("overall")
    res = await asyncio.gather(*(one(q, t) for _ in range(repeats) for q in range(len(QA)) for t in range(3)))
    cell = {(q, t): [s for a, b, s in res if (a, b) == (q, t) and s is not None] for q in range(len(QA)) for t in range(3)}
    mean = {k: statistics.mean(v) if v else None for k, v in cell.items()}
    by_tier = [[mean[q, t] for q in range(len(QA)) if mean[q, t] is not None] for t in range(3)]
    pairs = [(mean[q, a], mean[q, b]) for q in range(len(QA)) for a, b in ((0, 1), (1, 2), (0, 2)) if None not in (mean[q, a], mean[q, b])]
    tiers = {TIERS[t]: round(statistics.mean(v), 1) if v else None for t, v in enumerate(by_tier)}
    return {"calls": len(res), "valid_json": sum(s is not None for *_, s in res), "mean_score": tiers,
            "strong_minus_weak": round(tiers["strong"] - tiers["weak"], 1) if by_tier[0] and by_tier[2] else None,
            "pairs_in_order": f"{sum(a > b for a, b in pairs)}/{len(pairs)}",
            "scores": {f"q{q}_{TIERS[t]}": v for (q, t), v in cell.items()}}


async def run(url, model, layout="current", levels=LEVELS, repeats=2, quality_repeats=3, seed=1) -> dict:
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600), connector=aiohttp.TCPConnector(limit=0)) as s:
        base = seed * 1_000_000
        await level(s, url, model, layout, 5, 5, base + 900_000)  # warm-up, discarded
        out = {"layout": layout, "slo": {"ttft_s": SLO_TTFT_S, "e2e_s": SLO_E2E_S}, "levels": []}
        for rep in range(repeats):
            for conc in levels:
                n = 10 if conc == 1 else max(40, 3 * conc)
                r = await level(s, url, model, layout, conc, n, base + rep * 100_000 + conc * 1000)
                out["levels"].append({"repeat": rep, **r})
                print(f"[{layout} #{rep}] c={conc}: {r['out_tok_s']} tok/s, ttft p95 {r['ttft_s']['p95']}s, e2e p95 {r['e2e_s']['p95']}s, "
                      f"SLO {r['slo_met']:.0%}, prefix hits {r['prefix_hit_rate']}, errors {r['errors']}", flush=True)
        out["quality"] = await quality(s, url, model, layout, quality_repeats) if quality_repeats else None
        return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--model", default="qwen3-8b")
    ap.add_argument("--layout", default="current", choices=("current", "shared_first"))
    ap.add_argument("--levels", default="1,5")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--out")
    a = ap.parse_args()
    res = asyncio.run(run(a.url, a.model, a.layout, [int(x) for x in a.levels.split(",")], a.repeats))
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=1))
    print(json.dumps(res["quality"], indent=1))
