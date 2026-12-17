"""Does an evaluation that waits for a cold Modal container block the API's event loop?

  python inference/experiments/event_loop_stall.py        # needs backend/requirements.txt; no network, no keys

Runs the real _evaluate and llm_router against a dead address with a 12 s readiness budget, next to a 50 ms
heartbeat, under the same asyncio.wait_for guard the arq worker uses. Media stages are stubbed out."""
import asyncio, os, sys, time
from pathlib import Path
os.environ.update(SECRET_KEY="x"*32, REFRESH_SECRET_KEY="y"*32, INTERNAL_API_TOKEN="t", POSTGRES_SERVER="localhost",
                  MODAL_LLM_URL="http://127.0.0.1:9", INFERENCE_TOKEN="t", MODAL_READY_WAIT_S="12")
os.environ.pop("REDIS_URL", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from services.evaluation import main as m, llm_router as r
m.gemini.client = None
m._extract_audio = lambda p: None
m._transcribe = lambda p: "I led the migration of our billing service to Kubernetes with zero downtime and good checks."
m._analyze_frames = lambda p: {}
m._video_duration = lambda p: 60.0
async def noop(*a, **k): pass
m._patch_interview = noop
req = m.EvaluateRequest(interview_id="i", video_path="/nope", company="c", job_description="j", questions=["q1","q2"], question_ids=["1","2"])
async def main():
    gaps, last = [], time.monotonic()
    async def heartbeat():
        nonlocal last
        while True:
            await asyncio.sleep(0.05); now = time.monotonic(); gaps.append(now-last); last = now
    hb = asyncio.create_task(heartbeat()); await asyncio.sleep(0.2)
    t = time.monotonic()
    try:
        await asyncio.wait_for(m._evaluate(req), timeout=3); out = "returned normally"
    except asyncio.TimeoutError: out = "TimeoutError"
    await asyncio.sleep(0.1); hb.cancel()
    print(f"RESULT wait_for(timeout=3s) -> {out} after {time.monotonic()-t:.1f}s; longest event-loop stall {max(gaps):.1f}s (router wait budget 12s)")
asyncio.run(main())
