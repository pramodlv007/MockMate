"""One Gemini client and model name for every service.

GEMINI_MODEL pins the model. Since 2026-12-01 Google serves `gemini-2.5-flash` requests with
`gemini-3.5-flash-lite`, so that is the default: the same model and price as before, but chosen here.
Gemini 3.5+ ignores temperature/top_p/top_k and Google says later models will reject them, so none are sent.
"""
import os
import time
from contextlib import contextmanager
from pathlib import Path

from dotenv import dotenv_values
from google import genai
from google.genai import types

_file = dotenv_values(Path(__file__).parent.parent / ".env")


def _cfg(name: str, default: str = "") -> str:
    return _file.get(name) or os.getenv(name) or default


API_KEY = _cfg("GOOGLE_API_KEY")
MODEL = _cfg("GEMINI_MODEL", "gemini-3.5-flash-lite")
TIMEOUT_S = 180
_MIME = {".webm": "video/webm", ".mp4": "video/mp4", ".ogg": "audio/ogg"}  # slim images have no mime.types file

client = genai.Client(api_key=API_KEY, http_options=types.HttpOptions(timeout=TIMEOUT_S * 1000)) if API_KEY else None


def generate(contents, *, system: str = "", json_mode: bool = False, max_tokens: int = 4000) -> str:
    """Reply text ("" if the model returned none). Raises on API errors or when no key is configured."""
    if client is None:
        raise RuntimeError("GOOGLE_API_KEY is not set")
    response = client.models.generate_content(model=MODEL, contents=contents, config=types.GenerateContentConfig(
        system_instruction=system or None,
        max_output_tokens=max_tokens,  # includes any hidden thinking tokens
        response_mime_type="application/json" if json_mode else None,
    ))
    return response.text or ""


@contextmanager
def uploaded(path):
    """Upload a media file, wait until Gemini has processed it, and always delete it afterwards."""
    if client is None:
        raise RuntimeError("GOOGLE_API_KEY is not set")
    mime = _MIME.get(Path(path).suffix.lower())
    f = client.files.upload(file=str(path), config=types.UploadFileConfig(mime_type=mime) if mime else None)
    try:
        deadline = time.monotonic() + TIMEOUT_S
        while f.state == types.FileState.PROCESSING:
            if time.monotonic() > deadline:
                raise TimeoutError("Gemini did not finish processing the upload")
            time.sleep(2)
            f = client.files.get(name=f.name)
        if f.state == types.FileState.FAILED:
            raise RuntimeError("Gemini could not process the upload")
        yield f
    finally:
        try:
            client.files.delete(name=f.name)
        except Exception as e:  # Google deletes uploads after 48 h anyway
            print(f"[Gemini] could not delete upload: {e!r}")
