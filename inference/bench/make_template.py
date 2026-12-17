"""Capture the production grading prompt as a template, so benchmarks use exactly what the backend sends.

  python inference/bench/make_template.py      # needs backend/requirements.txt; rerun when the prompt changes
"""
import os, sys
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "x" * 32)
os.environ.setdefault("REFRESH_SECRET_KEY", "y" * 32)
os.environ.setdefault("INTERNAL_API_TOKEN", "t")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from services.evaluation import main as m

captured = []
m._llm = lambda prompt, **kw: captured.append(prompt)
m._evaluate_single_question("@@QUESTION@@", "@@ANSWER@@", "@@JD@@", "@@COMPANY@@", "@@RESUME@@", "@@SKILLS@@", "neutral", "standard")
out = Path(__file__).with_name("grading_prompt.txt")
out.write_text(captured[0], encoding="utf-8")
print(f"wrote {out} ({len(captured[0])} chars)")
