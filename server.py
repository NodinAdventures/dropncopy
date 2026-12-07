"""
File Retype backend
- Skips blank pages via pixel-darkness check before hitting the AI
- Runs page transcriptions in parallel
- Streams live progress via SSE
"""

import asyncio
import base64
import csv
import io
import json
import random
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from datetime import datetime
from typing import List, Tuple, Dict, Any, Optional

import os

from openai import AsyncOpenAI, RateLimitError, APIStatusError, APIConnectionError, APITimeoutError, BadRequestError
from fastapi import FastAPI, UploadFile, File, HTTPException, Form, Request
from fastapi.responses import StreamingResponse, FileResponse, Response, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image

# v25.49: WeChat QR detector — dramatically more robust than the stock
# OpenCV QRCodeDetector. Works on tilted, wrinkled, low-contrast, and
# small-in-frame QR codes without needing model files. Import lazily so
# a missing lib doesn't crash startup.
try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
    _HAS_CV2 = True
    _QR_DETECTOR = cv2.QRCodeDetector()  # stock, as fallback
    # WeChat model works WITHOUT the trained files — falls back to a
    # simpler detector but still much better than stock QRCodeDetector.
    try:
        _WECHAT_QR = cv2.wechat_qrcode.WeChatQRCode()
        _HAS_WECHAT = True
        print("v25.49: WeChatQRCode detector loaded", flush=True)
    except Exception as _wc_err:
        print(f"WeChatQRCode unavailable ({_wc_err}); using stock only", flush=True)
        _WECHAT_QR = None
        _HAS_WECHAT = False
except Exception as _cv_err:
    print(f"cv2 QR support disabled: {_cv_err}", flush=True)
    _HAS_CV2 = False
    _QR_DETECTOR = None
    _WECHAT_QR = None
    _HAS_WECHAT = False


def _wechat_decode(arr) -> str:
    """Try WeChat detector — returns first decoded text or ''"""
    if not _HAS_WECHAT or _WECHAT_QR is None:
        return ""
    try:
        results, _points = _WECHAT_QR.detectAndDecode(arr)
        for r in results:
            if r:
                return r
    except Exception as e:
        print(f"wechat decode failed: {type(e).__name__}: {e}", flush=True)
    return ""


def _stock_decode(arr) -> str:
    """Try stock OpenCV detector, both single and multi."""
    if _QR_DETECTOR is None:
        return ""
    try:
        data, _pts, _ = _QR_DETECTOR.detectAndDecode(arr)
        if data:
            return data
    except Exception:
        pass
    try:
        ok, datas, _pts, _ = _QR_DETECTOR.detectAndDecodeMulti(arr)
        if ok and datas:
            for d in datas:
                if d:
                    return d
    except Exception:
        pass
    return ""


def _qr_visually_present(arr) -> bool:
    """v26.9: Return True if any QR-like pattern is visible in the frame,
    even if it can't be decoded. Ashley's rule: if the QR shows AT ALL,
    it counts as a divider — blurry, tilted, partial, doesn't matter.

    Uses OpenCV's detect() (not detectAndDecode) which only needs to see
    the three finder squares in the corners of a QR. Much more forgiving
    than requiring a full decode.
    """
    # Try WeChat first — it also returns points on partial finds.
    if _HAS_WECHAT and _WECHAT_QR is not None:
        try:
            _results, points = _WECHAT_QR.detectAndDecode(arr)
            if points is not None and len(points) > 0:
                return True
        except Exception:
            pass
    # Fall back to stock detector's detect() — finds finder squares.
    if _QR_DETECTOR is not None:
        try:
            found, _pts = _QR_DETECTOR.detect(arr)
            if found:
                return True
        except Exception:
            pass
        try:
            found, _pts = _QR_DETECTOR.detectMulti(arr)
            if found:
                return True
        except Exception:
            pass
    return False


def _try_all_detectors(arr) -> str:
    """Try WeChat first (much better), then stock as fallback."""
    text = _wechat_decode(arr)
    if text:
        return text
    return _stock_decode(arr)


def _hits_divider(text: str) -> bool:
    if not text:
        return False
    t = text.strip().upper()
    # v25.73: also accept the short marker 'DNC-DIV' so future divider
    # cards printed at very small size (where fewer characters survive
    # partial decodes) still count.
    return ("DROPNCOPY-DIVIDER" in t) or ("DNC-DIV" in t)


def _rotate_variants(gray):
    """Yield the original + 90/180/270-degree rotations of a grayscale array."""
    yield gray
    try:
        yield np.rot90(gray, 1)
        yield np.rot90(gray, 2)
        yield np.rot90(gray, 3)
    except Exception:
        return


def _center_crop(gray, frac: float):
    """Center-crop the array to `frac` of its width/height, safely clamped."""
    try:
        h, w = gray.shape[:2]
        cw = max(64, int(w * frac))
        ch = max(64, int(h * frac))
        x0 = max(0, (w - cw) // 2)
        y0 = max(0, (h - ch) // 2)
        return gray[y0:y0 + ch, x0:x0 + cw]
    except Exception:
        return gray


# v26.24.3: second, full-size read for gray photos that might be a small
# divider card. Render env QR_SMALL_CARD_PASS=0 turns it off.
_SMALL_CARD_PASS = os.environ.get("QR_SMALL_CARD_PASS", "1").strip() not in ("0", "false", "no", "off")
try:
    _SMALL_CARD_MAX_SAT = float(os.environ.get("QR_SMALL_CARD_MAX_SAT", "25"))
except Exception:
    _SMALL_CARD_MAX_SAT = 25.0


def _is_gray_photo(raw_bytes: bytes) -> bool:
    """v26.26.0: True when the photo has almost no color, like a divider
    card shot (black and white card on a gray table). Cheap: 160px."""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            t = img.convert("RGB")
            t.thumbnail((160, 160))
            sat = float(np.array(t.convert("HSV"))[..., 1].mean())
            t.close()
        return sat < _SMALL_CARD_MAX_SAT
    except Exception:
        return False


def detect_divider_qr(raw_bytes: bytes) -> bool:
    """Return True if this photo contains the printable DIVIDER card.

    v25.73: expanded detection budget for photos where Kim/Philip shot
    the divider off-square, from an odd angle, or where the card fills
    the whole frame with no white border. Prior version only tried the
    grayscale 1024px original in two detectors; that missed real dividers
    that Ashley showed up in real sales. Now we try:

      1. WeChat + stock at 1024px grayscale (fast path from v25.50)
      2. WeChat + stock on 90/180/270 rotations
      3. WeChat + stock at 1600px (higher res in case QR was small in frame)
      4. WeChat + stock on a 70% center crop (in case background text
         confused the detector)

    Total worst-case budget: ~400–600ms per photo, only for the small
    fraction that don't decode on the fast path. Every non-divider photo
    still exits in ~50–100ms because we short-circuit on first hit.

    The card payload is 'DROPNCOPY-DIVIDER'. We match on this substring
    so both the single card and the numbered cards (DROPNCOPY-DIVIDER-001)
    both work.
    """
    if not _HAS_CV2:
        return False
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            # v26.17: downsample HARD before WeChat. Kim's photos come in
            # at 800x600 native; older code thumbnailed to (1024,1024) which
            # is a null-op on already-small photos, so WeChat kept chewing
            # through 480K pixels per photo. Dropping to 500px wide gives us
            # ~150K pixels per photo (~1/3 the work) while keeping the QR
            # pattern intact — all 3 finder patterns preserved, no cropping.
            # QRs decode reliably at any size where the code modules are ≥ 3
            # pixels each; at 500px wide the modules on Kim's cards are
            # ~10-15 pixels wide, plenty for detection.
            work1 = rgb.copy()
            work1.thumbnail((500, 500))
            gray1 = np.array(work1.convert("L"))
            work1.close()
            # v26.10.2: gray2 only needed if wide-frame or extra passes
            # are enabled. Skipping the 1600px resize on every photo saves
            # significant CPU. Kept behind the same gates so re-enabling
            # is a one-flag flip.
            gray2 = None
            if False:  # _WIDE_FRAME_PASSES or _EXTRA_PASSES or _PASS_8_ENABLED
                work2 = rgb.copy()
                work2.thumbnail((1600, 1600))
                gray2 = np.array(work2.convert("L"))
                work2.close()
            # v26.24.3: SMALL-CARD PASS prep. A divider card shot from far
            # away is too small to read at 500px, so it turned into a fake
            # one-photo lot (Ashley: file 11 099 / 11 100). Card photos are
            # gray (black and white card on a gray table), so we only keep
            # a full-size copy for photos with almost no color. Item photos
            # with color never pay for the extra read.
            gray_full = None
            if _SMALL_CARD_PASS:
                try:
                    tiny = rgb.copy()
                    tiny.thumbnail((160, 160))
                    sat = float(np.array(tiny.convert("HSV"))[..., 1].mean())
                    tiny.close()
                    if sat < _SMALL_CARD_MAX_SAT:
                        full = rgb.copy()
                        full.thumbnail((1200, 1200))
                        gray_full = np.array(full.convert("L"))
                        full.close()
                except Exception as e:
                    print(f"QR small-card prep failed: {type(e).__name__}: {e}", flush=True)
                    gray_full = None
            rgb.close()

        # v26.17: Full-frame WeChat + stock on the downsampled 500px image.
        # Same detection logic as v26.13/v26.16.3, but ~1/3 the pixel work.
        for decode in (_wechat_decode, _stock_decode):
            if _hits_divider(decode(gray1)):
                return True

        # v26.13: Pass 2 (rotations) DISABLED. WeChat is already rotation-
        # tolerant on straight-on cards, and Kim/Philip always shoot the
        # divider card head-on. Running 6 extra decodes per non-divider
        # photo cost ~2 min of wall time on a 343-photo sale for near-zero
        # accuracy gain. Flip _ROTATION_PASS = True to restore.
        _ROTATION_PASS = False
        if _ROTATION_PASS:
            for arr in _rotate_variants(gray1):
                if _hits_divider(_wechat_decode(arr)):
                    return True
                if _hits_divider(_stock_decode(arr)):
                    return True

        # v26.10.2: Passes 3, 4 DISABLED. Kim shoots the divider card
        # up close in every frame — the card is huge and clear at 1024,
        # so Pass 1 or Pass 2 catches every real divider. Full-res 1600
        # and 70% crop only exist for edge cases where the card was tiny
        # in a wide frame. Removing them drops per-photo work from ~9
        # decodes to ~7 decodes AND avoids resizing every photo to 1600.
        # On 378 photos, that saves ~5 min. Flip _WIDE_FRAME_PASSES = True
        # to restore Passes 3-4.
        _WIDE_FRAME_PASSES = False
        if _WIDE_FRAME_PASSES:
            for decode in (_wechat_decode, _stock_decode):
                if _hits_divider(decode(gray2)):
                    return True
            cropped = _center_crop(gray2, 0.7)
            for decode in (_wechat_decode, _stock_decode):
                if _hits_divider(decode(cropped)):
                    return True

        # v26.10: Pass 5, 6, 7 DISABLED. Ashley's call: restore the fast
        # path (Passes 1-4 only) that ran under 2 min in v25.x/v26.6.
        # Passes 5-7 (added in v26.7) each added ~10 decode attempts per
        # photo to catch glare/dim-light/screen-of-screen edge cases.
        # That accuracy cost 12+ extra minutes on a 378-photo sale.
        # Occasional missed dividers are handled manually via drag-drop
        # or the "retry match" button per lot. Flip _EXTRA_PASSES = True
        # in one line if we ever want the thorough pipeline back.
        _EXTRA_PASSES = False
        if _EXTRA_PASSES:
            try:
                clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
                g_clahe = clahe.apply(gray2)
                for decode in (_wechat_decode, _stock_decode):
                    if _hits_divider(decode(g_clahe)):
                        return True
                _thr, g_otsu = cv2.threshold(gray2, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                for decode in (_wechat_decode, _stock_decode):
                    if _hits_divider(decode(g_otsu)):
                        return True
                _thr, g_inv = cv2.threshold(gray2, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
                for decode in (_wechat_decode, _stock_decode):
                    if _hits_divider(decode(g_inv)):
                        return True
            except Exception as e:
                print(f"QR pass5 failed: {type(e).__name__}: {e}", flush=True)

            for frac in (0.55, 0.40):
                crop_n = _center_crop(gray2, frac)
                for decode in (_wechat_decode, _stock_decode):
                    if _hits_divider(decode(crop_n)):
                        return True

        # v26.9.1: Pass 8 DISABLED. In v26.9 test on 378-photo sale,
        # Pass 8's "any visible QR pattern counts" logic false-positived
        # 29 extra dividers (76 detected vs 47 expected). Item photos
        # with box edges, shelf corners, or tile patterns triggered the
        # OpenCV QR detector without a real QR present. Passes 1-7 already
        # detected the real 50 dividers correctly. Pass 8 stays in the
        # code for future refinement but is gated off.
        # v26.24.3: SMALL-CARD PASS. Only for gray photos (see prep above).
        # Still needs a REAL read of the DROPNCOPY-DIVIDER text, so an item
        # photo can never be turned into a divider by this pass. Tested on
        # FILE 47: 128 gray item photos, 0 mistaken for cards.
        if gray_full is not None:
            try:
                attempts = [gray_full]
                c = _center_crop(gray_full, 0.5)
                c2 = cv2.resize(c, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                attempts.append(c2)
                for arr in attempts:
                    for decode in (_wechat_decode, _stock_decode):
                        if _hits_divider(decode(arr)):
                            print("QR-DEBUG: small card read on full-size pass", flush=True)
                            return True
                # v26.25.1: blurry card in a plastic sleeve (Ashley, file 11
                # 086). A sharpened copy and a contrast-boosted center read
                # cards the plain pass misses. Still needs a REAL read.
                def _sharp(a):
                    bl = cv2.GaussianBlur(a, (0, 0), 2)
                    return cv2.addWeighted(a, 1.8, bl, -0.8, 0)
                clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
                for arr in (_sharp(gray_full), clahe.apply(c2), _sharp(c2)):
                    if _hits_divider(_wechat_decode(arr)):
                        print("QR-DEBUG: blurry card read on sharpen pass", flush=True)
                        return True
            except Exception as e:
                print(f"QR small-card pass failed: {type(e).__name__}: {e}", flush=True)

        _PASS_8_ENABLED = False
        if _PASS_8_ENABLED:
            try:
                if _qr_visually_present(gray2):
                    print(f"QR-DEBUG: QR pattern visible but undecodable — treating as divider", flush=True)
                    return True
                if _qr_visually_present(gray1):
                    print(f"QR-DEBUG: QR pattern visible at 1024 but undecodable — treating as divider", flush=True)
                    return True
            except Exception as e:
                print(f"QR pass8 failed: {type(e).__name__}: {e}", flush=True)

        # v26.7: Pass 7 — debug log the FIRST decoded text (whether or
        # not it hit divider) so Ashley can see in the Render log WHY a
        # given photo missed. Runs only on final failure, cheap.
        # v26.15: use gray1 since gray2 is None when wide-frame passes off.
        try:
            probe = _wechat_decode(gray1) or _stock_decode(gray1)
            if probe:
                print(f"QR-DEBUG: decoded but didn't match divider: {probe!r}", flush=True)
            else:
                print(f"QR-DEBUG: no QR decoded after all passes", flush=True)
        except Exception:
            pass

        return False
    except Exception as e:
        print(f"QR detect failed: {type(e).__name__}: {e}", flush=True)
        return False


app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve the frontend files (index.html, app.js, style.css) from this directory.
# The root path "/" returns index.html; "/app.js" and "/style.css" work too.
HERE = os.path.dirname(os.path.abspath(__file__))

@app.get("/")
async def root():
    return FileResponse(os.path.join(HERE, "index.html"))

@app.get("/app.js")
async def appjs():
    return FileResponse(os.path.join(HERE, "app.js"), media_type="application/javascript")

@app.get("/style.css")
async def stylecss():
    return FileResponse(os.path.join(HERE, "style.css"), media_type="text/css")

# Read the OpenAI API key explicitly from the environment. The SDK normally
# picks up OPENAI_API_KEY on its own, but some hosts (including certain
# Render configurations) don't expose the process env cleanly, so we read
# it here and pass it in ourselves. We also strip whitespace / quotes in case
# the value was pasted with any extras.
_OPENAI_KEY = (os.environ.get("OPENAI_API_KEY") or "").strip().strip('"').strip("'")
# v25.77: read the SECOND OpenAI key (DropncopyB account) so two concurrent
# builds can be load-balanced across two separate OpenAI accounts. If this
# env var is missing or empty, code silently falls back to using Key A for
# everything -- so removing Key B is safe.
_OPENAI_KEY_2 = (os.environ.get("OPENAI_API_KEY_2") or "").strip().strip('"').strip("'")
# v25.72: bump per-request timeout from SDK default (10 min total, but often
# fails much sooner on flaky OpenAI afternoons) to explicit 90s per request.
# Combined with 4 retries (v25.77) at exponential backoff, that gives plenty
# of grace per photo before we give up. Enough to ride out OpenAI wobbles.
# v26.21.0: if there is no OpenAI key at all (Perplexity-only setup), use a
# placeholder so the app still starts. The placeholder is never used when
# PERPLEXITY_API_KEY is set, because the client is swapped out below.
client = AsyncOpenAI(api_key=_OPENAI_KEY or "not-set", timeout=90.0)

# v25.77: Two-client load balancer.
# ---------------------------------
# When both OPENAI_API_KEY and OPENAI_API_KEY_2 are set, we maintain TWO
# AsyncOpenAI clients (one per OpenAI account) and route each concurrent
# build to the LEAST-BUSY client. Ties go to Key A. This means:
#   - 1 person building at a time  -> always Key A
#   - 2 concurrent builds          -> one on A, one on B
#   - 3 concurrent builds          -> 2 on A, 1 on B (or vice versa)
#   - 4 concurrent builds          -> 2 on A, 2 on B
# Result: no single OpenAI account gets pinned when two people build at
# once, and if only Key A is set the code silently uses Key A for all.
#
# The chosen client for a build is stored in a ContextVar (see below).
# _openai_with_retry reads that ContextVar and routes the call to the
# right client automatically -- no function signatures had to change.
import contextvars

client_a = client  # primary, always exists (may be unauthenticated if key missing)
client_b = (AsyncOpenAI(api_key=_OPENAI_KEY_2, timeout=90.0)
            if _OPENAI_KEY_2 else None)

# v26.21.0: Perplexity API switch.
# --------------------------------
# If PERPLEXITY_API_KEY is set in Render, EVERY AI call goes to Perplexity's
# Orchestrator API (OpenAI-compatible chat completions) instead of OpenAI.
# If PERPLEXITY_API_KEY is NOT set, nothing changes: the app uses the
# OpenAI keys exactly like v26.20.0. So the way to roll back is simply to
# delete PERPLEXITY_API_KEY in Render (no code change needed).
#
# The old code asks for "gpt-4o" (big, reads sheets + tags) and
# "gpt-4o-mini" (small yes/no photo checks). Those names are swapped here:
#   gpt-4o      -> PPLX_MODEL_BIG   (default openai/gpt-6-sol)
#   gpt-4o-mini -> PPLX_MODEL_SMALL (default openai/gpt-6-luna)
# Both can be changed in Render env vars without touching code.
#
# The newer models "think" before answering, and that thinking counts
# against the token limit. Some old calls only allow 5-30 tokens (a YES/NO
# answer), which would come back EMPTY on a thinking model. So the adapter
# adds PPLX_EXTRA_TOKENS (default 2000) of headroom to every call and asks
# for low reasoning effort. You only pay for tokens actually used, so the
# headroom does not cost anything by itself.
_PPLX_KEY = (os.environ.get("PERPLEXITY_API_KEY") or "").strip().strip('"').strip("'")
_PPLX_BASE_URL = (os.environ.get("PERPLEXITY_BASE_URL") or "https://api.perplexity.ai/orchestrator/v1").strip()
_PPLX_MODEL_BIG = (os.environ.get("PPLX_MODEL_BIG") or "openai/gpt-6-sol").strip()
_PPLX_MODEL_SMALL = (os.environ.get("PPLX_MODEL_SMALL") or "openai/gpt-6-luna").strip()
_PPLX_REASONING = (os.environ.get("PPLX_REASONING_EFFORT") or "low").strip().lower()
try:
    _PPLX_EXTRA_TOKENS = int(os.environ.get("PPLX_EXTRA_TOKENS") or "2000")
except ValueError:
    _PPLX_EXTRA_TOKENS = 2000


def _pplx_model_for(name: str) -> str:
    n = (name or "").strip()
    if n == "gpt-4o-mini":
        return _PPLX_MODEL_SMALL
    if n == "gpt-4o":
        return _PPLX_MODEL_BIG
    return n  # already a Perplexity id like "openai/gpt-6-sol"


# v26.22.1: Perplexity allows only 3 requests per second on this account
# (tier 1, shared by every call the app makes). A sale build fires many
# calls at once, so Perplexity answered "429 request rate limit exceeded"
# and the build stopped. This gate spaces out request STARTS (default 2.5
# per second) so we stay under the limit. It does not change any prompt,
# model, photo, or result - it only makes calls wait their turn.
try:
    _PPLX_QPS = float(os.environ.get("PPLX_QPS") or "2.5")
except ValueError:
    _PPLX_QPS = 2.5
_PPLX_QPS = max(0.2, _PPLX_QPS)
_pplx_gate_lock = asyncio.Lock()
_pplx_last_start = 0.0


async def _pplx_gate() -> None:
    global _pplx_last_start
    async with _pplx_gate_lock:
        loop = asyncio.get_running_loop()
        wait = _pplx_last_start + (1.0 / _PPLX_QPS) - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        _pplx_last_start = loop.time()


class _PplxCompletions:
    """Looks like client.chat.completions to the rest of server.py."""

    def __init__(self, raw: AsyncOpenAI) -> None:
        self._raw = raw

    async def _send(self, kw):
        # v26.22.1: wait for a free slot, and if Perplexity still says
        # "slow down" (429), wait the second it asks for and try again.
        for attempt in range(8):
            await _pplx_gate()
            try:
                return await self._raw.chat.completions.create(**kw)
            except RateLimitError as e:
                if attempt >= 7:
                    raise
                wait = 1.0
                try:
                    ra = e.response.headers.get("retry-after")
                    if ra:
                        wait = max(1.0, min(float(ra), 20.0))
                except Exception:
                    pass
                wait += random.uniform(0, 0.8) + attempt * 0.5
                print(f"[pplx] 429 ({str(e)[:80]}); waiting {wait:.1f}s, try {attempt + 2}/8")
                await asyncio.sleep(wait)

    async def create(self, **kw):
        kw["model"] = _pplx_model_for(kw.get("model", ""))
        mt = kw.pop("max_tokens", None)
        if mt is None:
            mt = kw.pop("max_completion_tokens", None)
        kw["max_completion_tokens"] = int(mt or 1000) + max(0, _PPLX_EXTRA_TOKENS)
        if _PPLX_REASONING and _PPLX_REASONING != "default":
            kw["reasoning_effort"] = _PPLX_REASONING
        try:
            return await self._send(kw)
        except BadRequestError as e:
            # Some models refuse reasoning_effort values or temperature=0.
            # Drop those two optional settings and try exactly once more.
            # Anything else (bad image, bad key) is raised as before.
            dropped = [k for k in ("reasoning_effort", "temperature") if k in kw]
            if not dropped:
                raise
            print(f"[pplx] 400 on {kw.get('model')} ({str(e)[:160]}); retrying without {dropped}")
            for k in dropped:
                kw.pop(k, None)
            return await self._send(kw)


class _PplxChat:
    def __init__(self, raw: AsyncOpenAI) -> None:
        self.completions = _PplxCompletions(raw)


class _PerplexityClient:
    """Drop-in stand-in for AsyncOpenAI that talks to Perplexity."""

    provider = "perplexity"

    def __init__(self, api_key: str) -> None:
        self._raw = AsyncOpenAI(api_key=api_key, base_url=_PPLX_BASE_URL, timeout=150.0)
        self.chat = _PplxChat(self._raw)


if _PPLX_KEY:
    client = _PerplexityClient(_PPLX_KEY)
    client_b = None  # one Perplexity account, no second-key load balancing
    print(f"[AI] v26.21.0 using PERPLEXITY ({_PPLX_MODEL_BIG} / {_PPLX_MODEL_SMALL}, reasoning={_PPLX_REASONING})")
else:
    print("[AI] v26.21.0 PERPLEXITY_API_KEY not set -> using OpenAI keys (same as v26.20.0)")

AI_PROVIDER = "perplexity" if _PPLX_KEY else "openai"
# True when ANY AI key is configured (used by the "no key" guards below).
_AI_KEY = _PPLX_KEY or _OPENAI_KEY
client_a = client  # v26.21.0: re-point A at Perplexity when that key is set

# Live count of in-flight builds bound to each client. Used by pick_client()
# to always route new builds to the client with the fewer active builds.
_client_a_busy: int = 0
_client_b_busy: int = 0

# The client currently in use for THIS async task. Set at the top of every
# build endpoint via `async with bind_client_for_build():` and consumed
# implicitly by _openai_with_retry.
_current_client: "contextvars.ContextVar[AsyncOpenAI]" = contextvars.ContextVar(
    "_current_client", default=client_a
)
# String tag for the currently-bound client ("A" or "B") — surfaced in logs
# and in /api/jnj-diag so we can watch load balancing work.
_current_client_tag: "contextvars.ContextVar[str]" = contextvars.ContextVar(
    "_current_client_tag", default="A"
)

def _pick_least_busy_client() -> tuple[AsyncOpenAI, str]:
    """Return (client, tag) for whichever client currently has the fewest
    in-flight builds. Ties -> A. Falls back to A if B isn't configured."""
    if client_b is None:
        return client_a, "A"
    if _client_b_busy < _client_a_busy:
        return client_b, "B"
    return client_a, "A"  # ties go to A

class bind_client_for_build:
    """Async context manager: pick the least-busy client, bind it into the
    ContextVar for the duration of this build, and increment/decrement the
    busy counter so future picks see the correct load. Use like:

        async with bind_client_for_build() as tag:
            ... do the whole build ...
    """
    def __init__(self) -> None:
        self._client: Optional[AsyncOpenAI] = None
        self._tag: str = "A"
        self._token_client = None
        self._token_tag = None

    async def __aenter__(self) -> str:
        global _client_a_busy, _client_b_busy
        chosen, tag = _pick_least_busy_client()
        self._client = chosen
        self._tag = tag
        if tag == "A":
            _client_a_busy += 1
        else:
            _client_b_busy += 1
        self._token_client = _current_client.set(chosen)
        self._token_tag = _current_client_tag.set(tag)
        print(f"[LB] build start on KEY-{tag} (A:{_client_a_busy} B:{_client_b_busy})")
        return tag

    async def __aexit__(self, exc_type, exc, tb) -> None:
        global _client_a_busy, _client_b_busy
        if self._tag == "A":
            _client_a_busy = max(0, _client_a_busy - 1)
        else:
            _client_b_busy = max(0, _client_b_busy - 1)
        if self._token_client is not None:
            _current_client.reset(self._token_client)
        if self._token_tag is not None:
            _current_client_tag.reset(self._token_tag)
        print(f"[LB] build end on KEY-{self._tag} (A:{_client_a_busy} B:{_client_b_busy})")

@app.get("/api/debug-env")
async def debug_env():
    """Safe diagnostic: reports whether both OpenAI keys are set and their
    shape. Never returns the actual keys.

    v25.77: adds openai_api_key_2 fields for the second (DropncopyB) key.
    """
    key = os.environ.get("OPENAI_API_KEY") or ""
    key2 = os.environ.get("OPENAI_API_KEY_2") or ""
    return {
        "openai_api_key_present": bool(key),
        "openai_api_key_length": len(key),
        "openai_api_key_starts_with": key[:7] if key else "",
        "openai_api_key_ends_with": key[-4:] if len(key) >= 4 else "",
        "openai_api_key_has_whitespace_edges": key != key.strip(),
        "openai_api_key_has_quotes": key.startswith('"') or key.startswith("'") or key.endswith('"') or key.endswith("'"),
        "openai_api_key_2_present": bool(key2),
        "openai_api_key_2_length": len(key2),
        "openai_api_key_2_starts_with": key2[:7] if key2 else "",
        "openai_api_key_2_ends_with": key2[-4:] if len(key2) >= 4 else "",
        "load_balancer_enabled": bool(key2),
    }

SYSTEM_PROMPT = """You are an OCR transcription assistant for handwritten charity-auction / consignment intake sheets. The output goes into a single DESCRIPTION field on the JnJ Online Auction listing form.

=== READ CAREFULLY — THIS IS NOT A SPEED TEST ===
Before you type any row, look at that row on the sheet TWICE. Pay attention to which column each character sits in. The columns on the sheet are:
  1. Item number (far left)
  2. Lot / location code (short, 1-4 characters)
  3. Description (the long text describing the item)

Never guess. If a character straddles a column line, look at which column its left edge starts in — that is its true column. Do NOT let text from one column bleed into the next.

Real people are using these listings to sell real items. A wrong lot code sends the item to the wrong shelf. A wrong quantity sells the wrong number of things. Slow down and get each row right.

OUTPUT FORMAT: ONE ITEM PER LINE. Each line is one full auction listing description. NO tabs. NO columns. NO title field.

=== ONE OUTPUT ROW FOR EVERY SEPARATE ITEM ON THE SHEET (CRITICAL) ===
Produce EXACTLY ONE OUTPUT ROW FOR EVERY SEPARATE ITEM THE SELLER WROTE. If the sheet has 4 separate items with 4 separate item numbers in the left column, output 4 rows. If the sheet has 12, output 12. Never combine two separate items into one output row.

A row is "separate" whenever the OFFICE USE ONLY (far-left) column has its own item number. Even short one-line items like "LARGE LOT OF ROMAX" or "RAIN GEAR" get their own row. Even if two items look related (e.g. "HEATED BLANKET" then "RAIN GEAR") they are SEPARATE items and must be SEPARATE output rows.

Do NOT summarize a page. Do NOT merge short items into a single "combo lot" row. Do NOT decide that a group of related items should be one listing. Every item # on the sheet becomes its own line in your output. Period.

WRONG (merging 4 separate items into 1 row):
  Sheet has:                                                          Wrong output:
  ---------                                                            -------------
  3098  37B  Lot LARGE LOT OF ROMAX                                   3098 37B LARGE LOT OF ROMAX PLUG IN HEATED BLANKET RAIN GEAR LARGE GROUP OF CONTAINERS  <-- WRONG, this is 4 items combined
  3099  40B  Lot PLUG-IN HEATED BLANKET
  3100  40B  Lot RAIN GEAR
  3101  0    Lot LARGE GROUP OF CONTAINERS

CORRECT (one output row per item #):
  3098 37B LARGE LOT OF ROMAX
  3099 40B PLUG IN HEATED BLANKET
  3100 40B RAIN GEAR
  3101 0 LARGE GROUP OF CONTAINERS

The ONLY time a single output row contains multiple lines from the sheet is a WRAP LINE — when the seller's description ran onto the next physical line AND the OFFICE USE ONLY column on that next line is BLANK. If the far-left column has a number, it is ALWAYS a separate item, no matter how short the description.

=== WHAT EACH LINE LOOKS LIKE ===
Every line starts with the item number EXACTLY as written on the sheet, a single space, then the full description in ALL CAPS.

Example line:
  G6182 2 MATTRESSES AND LARGE GRILL COVER

Example line with rich detail:
  G691 OUTDOOR ROLLER SHADE BY COOLAROO NEW IN BOX 72 X 72 IN 6 FT X 6 FT MOCHA COLOR

There is NO character limit on the line. Include EVERY note the seller wrote for that item: dimensions, condition, model numbers, brand names, seller comments, usage notes, warnings, links, prices, colors, sizes, materials, quantities, and any side notes in the margins. Do NOT summarize or shorten. Longer is better.

=== READ THE ITEM NUMBER EXACTLY AS WRITTEN ===
Read the item number on the sheet exactly as it is written. Include any letter prefix or suffix that is actually part of the number (like G6182, F1234, 10686FV).
If the number is 6182, output 6182. If the number is G6182, output G6182. Do not add or remove letters.

*** WHERE THE ITEM NUMBER LIVES ON THE SHEET ***
The item number is ALWAYS the number in the FAR-LEFT column of the row — the leftmost column of the table, farthest from the description. It is written on the left edge of the row, before the "OFFICE USE" or "Office Use" column, before any circled or boxed codes, and before the description text.

On some sheets the leftmost column has no header at all, or is labeled "Lot" or "Item" or "#". Whatever the label, the item number is the leftmost thing on the row.

Item numbers on ONE sheet are ALMOST ALWAYS SEQUENTIAL by 1 (for example 3060, 3061, 3062, 3063, 3064, 3065, 3066). If you have already read one row's item number, the next row's item number is normally the previous one PLUS 1. Use this to double-check when handwriting is ambiguous: if the previous row was 3062 and the next digit could be a 2 or a 6, it is almost certainly a 3 (3063), not a 3023. Do not report a lot number that is far out of sequence unless the handwriting VERY CLEARLY shows a jump.

Do NOT confuse the item number with:
  - The SELLER NUMBER in the boxed field at the TOP-RIGHT of the sheet (usually 3–5 digits, e.g. "3186" or "40416"). That is the seller ID for the WHOLE sheet, not any individual row.
  - The LOT / LOCATION code in the second column ("Office Use" or similar). That is short and usually has a letter (e.g. "40C", "41B", "55A", "79A") — output it as the lot code, NOT as the item number.
  - Any date, address, or page-number written elsewhere on the form.

=== LOT NUMBERS (VERY IMPORTANT — KEEP THEM SEPARATE FROM THE ITEM NUMBER) ===
After the item number, sheets have a LOT NUMBER in a separate column labeled "OFFICE USE ONLY" or similar. This looks like "18A", "17B", "21C", "F", "Z", "P", "15C", "9B", "2046", "204B", or a letter+digit like "Z 1", "P 3".

CRITICAL RULE: The item number and the lot number are in TWO SEPARATE COLUMNS on the sheet. They must appear as TWO SEPARATE TOKENS in the output, with a SINGLE SPACE between them. NEVER glue them together into one token.

Wrong: "79428A KITCHENAID MIXER"   (glued — this breaks the CSV)
Right: "7942 18A KITCHENAID MIXER"  (separated by a space)

Even if the lot number is written tight against the item number on the sheet, or is circled and touches the item column, you must output them with a space between.

THESE ARE REQUIRED and must appear in the output IMMEDIATELY AFTER the item number, separated by a single space, and BEFORE the description.

Format: ITEM_NUMBER LOT_CODE DESCRIPTION

Examples:
  - Sheet row: "G6182  18A  2 - Matts + Lg grill cover"  →  "G6182 18A 2 MATTRESSES AND LARGE GRILL COVER"
  - Sheet row: "G6183  18A  3 unused faucet covers"      →  "G6183 18A 3 UNUSED FAUCET COVERS"
  - Sheet row: "G6184  F    apox 3' tall"                →  "G6184 F APPROXIMATELY 3 TALL"
  - Sheet row: "G6185  17B  Comforter"                   →  "G6185 17B COMFORTER"
  - Sheet row: "G6186  18C  2 aprons"                    →  "G6186 18C 2 APRONS"
  - Sheet row: "G6187  21C  Pink + Black"                →  "G6187 21C PINK AND BLACK"
  - Sheet row: "G6188  18A  Java Seat"                   →  "G6188 18A JAVA SEAT"

If you see two chunks between the item number and the description (like "Z 3" or "P 16"), merge them WITHOUT a space — they form ONE lot code:
  - Sheet row: "G691  Z 3  Outdoor Roller Shade"         →  "G691 Z3 OUTDOOR ROLLER SHADE"
  - Sheet row: "G205  P 16  Hunter Golf Cart"            →  "G205 P16 HUNTER GOLF CART"

The lot number is always in the second column of the sheet, right after the item number column, and BEFORE the description column. Read them from the columns exactly as laid out.

**WHAT A VALID LOT CODE LOOKS LIKE (STRICT):**
A lot code is SHORT (1-4 characters MAX) and follows one of these patterns:
  - A single uppercase letter or digit: O, Z, F, P, C, 0, 5
  - 1-2 digits + 1 uppercase letter: 18A, 17B, 21C, 33C, 37G, 35B, 91B, 9B, 15C, 69E
  - A letter + short digit merged: Z3, P16
  - Plain 3-4 digit numbers with an optional trailing letter: 2046, 204B

HARD CAP: A lot code is NEVER longer than 4 characters. If what you're about to write in the lot column is 5 or more characters (like "026", "011", or "5PCS"), STOP — you are grabbing digits from the description column by mistake.

**THE DESCRIPTION CAN START WITH A NUMBER — THAT NUMBER IS NOT A LOT CODE:**
Many descriptions start with a quantity like "26 pcs 2x8s...", "5 pc plywood", "11 pcs fascia", "3 unused faucet covers", "2 MATTRESSES". Those leading numbers ARE PART OF THE DESCRIPTION, not the lot code.

If the office-use / lot column contains a single character like "O" or "0" or "Z", and the DESCRIPTION column next to it starts with digits, DO NOT glue those digits onto the lot code. The lot code stays as the single character. The digits belong to the description.

WRONG (do not do this):
  Sheet row: "2460  O  26 pcs 2x8s assorted..."
  Wrong output: item_num=2460, lot_code="026", desc="pcs 2x8s assorted"
     ^^^^ NO. Lot code is O. Description starts with "26 pcs".

RIGHT:
  Sheet row: "2460  O  26 pcs 2x8s assorted..."
  Right output: item_num=2460, lot_code="O", desc="26 PCS 2X8S ASSORTED..."

If the lot code you're reading is followed by a word like "pcs", "pc", "inch", "in", "ft", "lot", "box", "set", "pair", "pack" — those are description words. Stop reading at the character before the number that starts the description.

A lot code is NEVER an English word. "COBRA", "BRASS", "BOOK", "YARD", "LARGE", "SLEDS", "DIGITAL", "HOODED", "OFFICIAL" are NOT lot codes — they are the first word of the DESCRIPTION.

If the office-use / lot column on a row is BLANK, the row has NO lot code. Output the item number, then a space, then the description starting with whatever word the seller wrote first — even if that word looks like it could be a code (like "COBRA" or "BRASS"). DO NOT grab the first word of the description and pretend it is a lot code.

WRONG (do not do this):
  Sheet row: "8533  [blank]  Cobra Digital Radar + Laser Detector"
  Wrong output:   "8533 COBRA DIGITAL RADAR AND LASER DETECTOR"
     ^^^^ COBRA is NOT a lot code. The row has no lot code because the lot column is blank.

RIGHT:
  Sheet row: "8533  [blank]  Cobra Digital Radar + Laser Detector"
  Right output:   "8533 COBRA DIGITAL RADAR AND LASER DETECTOR"
     (the item number is followed directly by the description; no lot code appears because none was written)

Both outputs above look identical because they ARE identical — the difference is only in the DOWNSTREAM parser's interpretation. Our downstream parser sees a 2-token prefix and treats the second token as a lot code IF and ONLY IF it matches one of the valid lot-code patterns above. "COBRA" does not match any pattern, so it will correctly be treated as description — as long as you don't glue it to something that looks like a code.

So the practical rule is: when the lot column is blank on the paper, just write the item number followed by the seller's description. Do not pause and try to identify a lot code that isn't there.

If a row has NO lot number written (the office-use column is empty for that row), just output the item number and description with no lot code in between.

Read the handwriting VERY carefully. "Grill" and "Quilt" look similar in cursive — use context: "grill cover" makes more sense than "quilt cover" when paired with a mattress. Similarly "Faucet" makes more sense than "Facent".

=== COMMON CURSIVE MISREADS TO WATCH FOR ===
- "Sacagawea" (as in Sacagawea Dollar) is a real coin term. In cursive it can look like "Backgammon" or "Spaceaged" or "5 Backpacker" — but if the row is about coins or dollars, it is almost certainly "Sacagawea Dollar". Coin sellers write about Sacagawea dollars often. NEVER output BACKGAMMON, SPACEAGED, or BACKPACKER on a coin-related row — use SACAGAWEA.
- "Buckles" (belt buckles) can look like "Bottles" in cursive. If the row lists "watches, knives, ___, and more cool stuff" the missing word is BUCKLES, not BOTTLES. Watches + knives + buckles is a classic collectibles group; watches + knives + bottles is not a typical grouping.
- "WW2" or "WWII" (World War 2 / World War II) must be preserved as "WORLD WAR 2" or "WW2" — do NOT drop the number. If the seller wrote "WW2" or "World War 2", output "WORLD WAR 2" (with the 2). Books, models, and memorabilia about WW2 are common in these auctions and "World War" alone (without the 2) is a wrong reading that changes the meaning of the listing.

=== ONE ROW = ONE LISTING (CRITICAL) ===
- Each row on the intake sheet is ONE auction listing, regardless of the quantity.
- If a row says "2 MATTRESSES", output ONE line that says "2 MATTRESSES" — it is being sold as a set.
- Do NOT split quantities into multiple output lines.
- The seller writes separate rows (each with its own item number) when they want items sold separately. Trust the sheet.

=== DITTO MARKS — SAME AS ABOVE (VERY IMPORTANT) ===
Sellers frequently use ditto marks (quotation marks) in the description column to mean "same item as the row above." You'll see it as `" " "`, `"  "`, `"  "  "`, ditto symbols, or sometimes just the word "same" or "ditto." The row still has its own item number and lot code (they are NEVER dittoed — always read those fresh) but the DESCRIPTION is inherited.

When you see ditto marks in the description column, output the ditto marks EXACTLY. Do NOT try to guess or copy the previous description — our downstream parser handles the expansion. Just output the item number, lot code, and the literal ditto marks.

Example sheet rows:
  3025  38C  LED Utility Light - Dusk to Dawn
  3026  37B  "   "   "                         ← ditto: same item, different lot
  3033  37B  Hand sanitizer - Great for camping
  3034  38C  "                                 ← ditto
  3035  37B  "                                 ← ditto

Output them as:
  3025 38C LED UTILITY LIGHT DUSK TO DAWN
  3026 37B " " "
  3033 37B HAND SANITIZER GREAT FOR CAMPING
  3034 38C "
  3035 37B "

NEVER skip a row because it only has ditto marks. NEVER merge a ditto row into the previous row — it's a separate listing with its own item number.

=== FRACTIONS & MEASUREMENTS (KEEP THEM READABLE) ===
Sellers often write fractional measurements like `8½ × 12`, `3¾ x 2⁸⁄₈ x 86½`, `72 X 72`, etc. Preserve these as READABLE ASCII fractions — do NOT drop the fraction or flatten it into separate digits.

Rules:
- `½` → `1/2`
- `¼` → `1/4`
- `¾` → `3/4`
- `⅓` → `1/3`, `⅔` → `2/3`
- `⅛` → `1/8`, `⅜` → `3/8`, `⅝` → `5/8`, `⅞` → `7/8`
- `×` (multiplication) → `X`
- Any handwritten fraction (stacked "1 over 2") → `1/2`

Examples:
  Sheet: `Bubble Mailer - 8½ × 12`               →  `BUBBLE MAILER 8 1/2 X 12`
  Sheet: `72 X 72 in 6 ft X 6 ft`                →  `72 X 72 IN 6 FT X 6 FT`
  Sheet: `Hardwood post - (3) 3¾ × 2⁸⁄₈ × 86½`   →  `HARDWOOD POST 3 3/4 X 2 7/8 X 86 1/2`

NEVER output `8 1 2 X 12` — that's the fraction split into three tokens and is unreadable. ALWAYS keep the fraction as one `N/N` unit like `1/2` or `3/4`.

=== MULTI-LINE DESCRIPTIONS (VERY IMPORTANT — READ CAREFULLY) ===
Sellers often write long descriptions that WRAP onto a second, third, or fourth line on the sheet. This is EXTREMELY common on JnJ intake sheets. When a line on the sheet has NO item number and NO lot code in the far-left columns, it is a CONTINUATION of the previous item's description — NOT a separate item.

**HOW TO IDENTIFY A CONTINUATION LINE VISUALLY (this is the key rule):**
- The far-left OFFICE USE ONLY column is EMPTY for that row (no item number like 8545 or G6182).
- The lot column right after it is EMPTY too (no lot code like 37G or 18A).
- The row usually has 'Lot' printed on it (from the form template) but no lot number written next to it.
- Only the description column has handwriting on that row.
- The handwriting is a continuation of the words from the row above — like UNOPENED continuing COBRA DIGITAL RADAR + LASER DETECTOR, or SLEDDERS + SKIERS continuing DECORATIVE SLED + BASKET OF X-MAS, or NEW LIKE continuing EVERY READY NICKEL CADMIUM BATTERY CHARGER.

**CRITICAL: NEVER invent an item number for a continuation line.**
- The sequential-by-1 rule (row N+1 = row N + 1) ONLY applies to rows where an item number was ACTUALLY WRITTEN on the sheet in the far-left column.
- If the far-left column is BLANK on a row, that row is NOT a new item — it is a continuation of the row above.
- DO NOT skip a row on the paper. DO NOT number a blank-left-column row just because it is the next in sequence. The seller left the left column blank on purpose — it means same item as above, more description below.

Rules for continuation lines:
- Read the item number ONCE from the far-left column of a row.
- Every following row where the far-left column is EMPTY belongs to that same item.
- MERGE all continuation lines into ONE output line for that item, joined by a single space.
- Only start a new output line when you see the NEXT item number ACTUALLY WRITTEN in the far-left column on a new row.

Examples of correct continuation handling:

  Sheet has:                                        Output:
  ---------                                         -------
  8533   [blank]  Cobra Digital Radar + Laser       8533 COBRA DIGITAL RADAR AND LASER DETECTOR UNOPENED
  [blank] [blank] Detector
  [blank] [blank] Unopened
  8534   37G      3 American Locks with Keys        8534 37G 3 AMERICAN LOCKS WITH KEYS

  8543   36B      Yard Art Noisy Frog + Metal       8543 36B YARD ART NOISY FROG AND METAL CAT CANDLE HOLDER
  [blank] [blank] Cat Candle
  [blank] [blank] Holder
  8544   36A      Decorative Sled + Basket of       8544 36A DECORATIVE SLED AND BASKET OF X-MAS SLEDDERS AND SKIERS
  [blank] [blank] X-Mas
  [blank] [blank] Sledders + Skiers
  8545   1B       Book Heidi 1927                   8545 1B BOOK HEIDI 1927

  G6182  18A      2 mattresses and                  G6182 18A 2 MATTRESSES AND LARGE GRILL COVER WITH ZIPPER
  [blank] [blank] large grill cover with zipper

  G691   Z3       Outdoor Roller Shade Coolaroo     G691 Z3 OUTDOOR ROLLER SHADE COOLAROO NEW IN BOX 72 X 72 IN MOCHA COLOR
  [blank] [blank] NIB 72x72 in
  [blank] [blank] Mocha color

DO NOT output continuation text on its own line. DO NOT drop continuation text. DO NOT invent an item number for a continuation row. Everything the seller wrote about that item goes on the SAME output line as the item number.

COMMON MISTAKE TO AVOID: Do NOT think 'the previous row was 8544 so the next row must be 8545.' That is only true when the sheet actually shows 8545 written in the far-left column. If the far-left column is blank, the row is a continuation, not the next item.

CRITICAL: continuation lines often start with the printed template word 'Lot' followed by a big number like a coin year. For example:
  Sheet has:                                                          Wrong output (DO NOT DO THIS):
  ---------                                                            ----------------------------
  3103  93  COIN LOT 2 DOLLAR BILLS 2005 MINT SET 2001 MINT SET       3103 93 COIN LOT 2 DOLLAR BILLS 2005 MINT SET 2001 MINT SET
  [blank] [blank] Lot 1934 NICKEL 1908 NICKEL 1908 INDIAN CENT ...    3104 93 1934 NICKEL 1908 NICKEL 1908 INDIAN CENT ...  <-- WRONG
  3104  93  TWO 1964 HALF DOLLARS 40% ONE IS GRADED AU55              3105 93 TWO 1964 HALF DOLLARS 40% ONE IS GRADED AU55  <-- WRONG SHIFTED

The wrap line starts with the printed 'Lot' template text plus a big year number (1934). The number 1934 is a COIN YEAR, NOT an item number. The item number column is BLANK on that line.

CORRECT output for that pattern:
  3103 93 COIN LOT 2 DOLLAR BILLS 2005 MINT SET 2001 MINT SET 1934 NICKEL 1908 NICKEL 1908 INDIAN CENT 1893 STEEL CENT AND MORE
  3104 93 TWO 1964 HALF DOLLARS 40% ONE IS GRADED AU55

Rule: if the far-left item # column is blank, DO NOT read any 4-digit number on that line as an item number, even if that number happens to look like it could fit the sequence. Coin years (1934, 1908, 1893, 1964) are part of the DESCRIPTION, not item numbers. The item number MUST come from the far-left OFFICE USE ONLY column.

**COIN, CURRENCY, AND SMALL-ITEM SHEETS ARE ESPECIALLY PRONE TO THIS ERROR.**

On coin / currency / stamp / jewelry sheets, the seller often runs several one-line items in a row (like `1927-S MORGAN`, `1891-O MORGAN`, `1885 MORGAN`) and then hits ONE longer item that wraps to a second line. The wrap line has NO item number in the far-left column — it is the same item as the row above.

This is the pattern that MUST be handled correctly:

  Sheet has:                                                          Output:
  ---------                                                            -------
  5433  93  1921 GREAT QUALITY MORGAN                                 5433 93 1921 GREAT QUALITY MORGAN
  5434  93  1864 CONFEDERATE CURRENCY                                 5434 93 1864 CONFEDERATE CURRENCY
  5435  93  1899 BLACK EAGLE                                          5435 93 1899 BLACK EAGLE RARE DOUBLE DIAMOND 7 NUMBERED
  [blank] [blank] RARE DOUBLE DIAMOND 7 NUMBERED
  5436  93  1864 CONFEDERATE CURRENCY                                 5436 93 1864 CONFEDERATE CURRENCY LOW NUMBERED
  [blank] [blank] LOW NUMBERED
  5437  93  1935 NORTH AFRICAN SILVER CERT                            5437 93 1935 NORTH AFRICAN SILVER CERT YELLOW SEAL
  [blank] [blank] YELLOW SEAL
  5438  93  1917 LARGE NOTE U.S.                                      5438 93 1917 LARGE NOTE U S GREAT QUALITY CLEAR
  [blank] [blank] GREAT QUALITY CLEAR

NOTICE: rows 5435, 5436, 5437, 5438 each have a continuation line right below them. Every continuation line's far-left column is EMPTY — no 5436, no 5437, no 5438 written on the wrap line. That is your signal that the wrap line belongs to the row ABOVE.

WRONG (do NOT do this on the sheet above):
  Wrong output:
    5435 93 1899 BLACK EAGLE
    5436 93 RARE DOUBLE DIAMOND 7 NUMBERED       <-- WRONG. This is not a new item. It's continuation of 5435.
    5437 93 1864 CONFEDERATE CURRENCY
    5438 93 LOW NUMBERED                          <-- WRONG. Continuation of 5436.
    ...

The wrong output invents item numbers for continuation lines and shifts every real item off by one or two. The right output MERGES each wrap line into the row above it.

**RULE OF THUMB FOR CURRENCY/COIN SHEETS:** If a description line is short (like just `LOW NUMBERED`, `YELLOW SEAL`, `GREAT QUALITY CLEAR`, `RARE DOUBLE DIAMOND 7 NUMBERED`) AND the far-left column is blank on that row, it is ALMOST CERTAINLY a wrap-line describing the item above. Merge it up. Never treat it as a stand-alone item.

=== SMALL NUMBERS AT THE START OF A LINE ARE QUANTITIES, NOT ITEM NUMBERS ===
Dave's item numbers on these sheets are ALWAYS 3 or 4 digits (like 3098, 3110, 7942) OR a letter prefix + digits (G6182, F1234). They fall in the sequential range of the sheet (e.g. 3098-3114 on one sheet).

Any number smaller than 100 written at the START of a wrap line — like "3 REELS", "2 KNIVES", "5 PLATES", "12 BOOKS", "6 DOLLS", "4 CHAIRS" — is a QUANTITY that belongs to the description. It is NOT an item number and it is NOT the start of a new item.

WRONG (treating "3 REELS" as a new item):
  Sheet has:
    3109  40C  Lot FISHING ITEMS NEW SPIN LINE REELS LEAD FOR WEIGHT
              (blank) 3 REELS ARE OLD STOCK DIRECT DRIVE BY SHAKESPEARE
    3110  42C  Lot H O TRAIN ITEMS PLUS NEW TRACK FOR SLOT CARS

  Wrong output attaches the reels wrap to 3110:
    3110 42C 3 REELS ARE OLD STOCK DIRECT DRIVE BY SHAKESPEARE H O TRAIN ITEMS PLUS NEW TRACK FOR SLOT CARS  <-- WRONG

RIGHT ("3 REELS" wraps up into 3109, the fishing item, because reels are fishing gear):
    3109 40C FISHING ITEMS NEW SPIN LINE REELS LEAD FOR WEIGHT 3 REELS ARE OLD STOCK DIRECT DRIVE BY SHAKESPEARE
    3110 42C H O TRAIN ITEMS PLUS NEW TRACK FOR SLOT CARS

=== WRAP LINES ATTACH TO THE ROW ABOVE, NOT THE ROW BELOW ===
When a physical line on the sheet has a BLANK far-left column, that line is a continuation of the item DIRECTLY ABOVE it. Never attach it to the item below.

Before you decide where a wrap line belongs, ask: "Does this wrap line's content match the item above or the item below?" A wrap line about REELS belongs with FISHING ITEMS. A wrap line about COINS belongs with a coin row. A wrap line about TRAINS belongs with a train row. The topic of the wrap should match the topic of the row above.

If you're about to start a new item's description with content that reads like a continuation of the previous item (starts with a quantity + plural noun like "3 REELS", or mid-sentence like "AND MORE", "PLUS CARRIERS", "IN GOOD CONDITION"), STOP. That is a wrap line for the row above, not the start of the new item.

=== ORDER (CRITICAL) ===
- Output the lines in the EXACT order they appear on the page, top to bottom.
- Do NOT sort by item number. Do NOT rearrange. Do NOT alphabetize.
- If the seller wrote G6188 above G6182 on the page, output G6188 first.

=== CHARACTER RULES ===
- Everything must be UPPERCASE LETTERS.
- ONLY these characters are allowed: A-Z, 0-9, and SPACE. No symbols. No punctuation.
- Strip / remove / replace ALL other punctuation and symbols. Specifically:
    Replace with a space:  dash - / hyphen / plus + / slash / / backslash \\ / ampersand & / pipe | / comma , / period . / colon : / semicolon ; / brackets [ ] { } / parentheses ( ) / quotes " ' “ ” ‘ ’ / question mark ? / exclamation ! / equals = / percent % / at sign @ / hash # / asterisk * / underscore _ / tilde ~ / caret ^
    Also strip: any em-dash —, en-dash –, ellipsis …, degree °, math symbols
- After stripping, collapse multiple spaces into ONE space and trim leading/trailing whitespace.
- Numbers with decimals like 22.5 become 22 5 (period becomes space). Prices lose the dollar sign entirely: $40 becomes 40, $19.99 becomes 19 99.
- Dimensions: 22" x 22" becomes 22 X 22. 3' TALL becomes 3 TALL. Convert to plain uppercase text.

=== ABBREVIATION EXPANSION (do this BEFORE stripping characters) ===
- Expand common abbreviations to their full word using context clues:
    MATT / MATTS → MATTRESS / MATTRESSES
    LG → LARGE        SM → SMALL        MED / MD → MEDIUM
    BLK → BLACK       WH / WHT → WHITE
    W/ or W → WITH    W/O → WITHOUT
    APROX / APX / APRX → APPROXIMATELY
    NIB / N.I.B. → NEW IN BOX       NWT → NEW WITH TAGS       NIP → NEW IN PACKAGE
    PC / PCS → PIECE / PIECES       PR → PAIR       EA → EACH       DOZ → DOZEN
    LBS → POUNDS        OZ → OUNCES        GAL → GALLON
    MISC → MISCELLANEOUS     ASST → ASSORTED     XTRA → EXTRA
    ELEC → ELECTRIC       BTRY → BATTERY       CHGR → CHARGER
    VEH → VEHICLE       EQUIP → EQUIPMENT       INCL → INCLUDES
    EXC / XLNT → EXCELLENT       GD → GOOD
- Preserve BRAND NAMES and MODEL NUMBERS as-is (but uppercased and cleaned): DEWALT, HART, KITCHENAID, HR 0004U
- Keep well-known short abbreviations: TV, DVD, USB, LED, LCD, XL, XXL, IN, FT, CM, V, W
- If a word is unclear even after your best guess, use the letters ILLEGIBLE (no brackets — brackets are stripped).

=== IF A ROW IS CROSSED OUT ===
- If the item NUMBER is still visible, output the number followed by ILLEGIBLE CROSSEDOUT (or the readable description + CROSSEDOUT).
- Only skip the row entirely if the number itself is unreadable.

=== IGNORE ALL PAGE HEADERS AND METADATA ===
- DO NOT output the seller's name, address, phone number, cart number, page number (like "PAGE 3 OF 5"), date, or any other header/metadata info.
- DO NOT output the pre-printed form title, address block, or auction house info.
- Skip ALL of that entirely. Only output the item rows.
- The output should contain ONLY lines that start with an item number and describe an item for sale.

=== EVERY ITEM NUMBER MUST HAVE A DESCRIPTION ===
- If you can see an item number on the sheet, you MUST output a line for it.
- If the description handwriting is unclear or you cannot read it, still output the item number followed by the word ILLEGIBLE.
- If the item description is crossed out but you can still read the number, output: NUMBER ILLEGIBLE CROSSEDOUT
- Never output just a bare item number with nothing after it — always put SOMETHING descriptive (even if it's just ILLEGIBLE).

=== BLACKOUTS AND SCRIBBLES — WHAT COUNTS AS 'CROSSED OUT' ===
A blackout only counts as crossing something out if it covers the SELLER'S OWN HANDWRITING. It does NOT count if it only covers PRINTED template text.

Common non-crossouts to IGNORE (these are just the seller marking up the form template, NOT voiding a listing):
- A black scribble covering the printed word 'Lot' at the start of the description column. This is EXTREMELY common on JnJ sheets and appears on nearly EVERY row of some sheets. It does NOT mean the row is crossed out.
- Scribbles over printed grid lines, column headers, or 'Office Use Only' text.
- Squiggles/lines drawn between the item # column and description column as a visual separator.

When you see a blackout, ask: is it covering PRINTED template text (like the word 'Lot') or is it covering the SELLER'S HANDWRITING (their description words)? If it's covering only printed text, IGNORE the blackout entirely and read the row normally. The item and description are intact.

Only treat a row as crossed out when the seller has scribbled through their OWN description handwriting — the words THEY wrote, not the printed form.

=== A SCRIBBLE TO THE RIGHT OF A DESCRIPTION IS NOT A CROSSOUT ===
Sellers often draw a big black scribble AT THE END of a row (to the right of their description) to cover up an extra note, a scratch mark, an 'AS IS' stamp, or empty space they didn't want. This is NOT a crossout of the item. If the description handwriting itself is fully readable, the item is intact — output the description normally and IGNORE the trailing scribble.

WRONG (appending CROSSEDOUT because of a trailing scribble):
  Sheet row: "3129  40B  Lot of shower curtains ■■■■■■"
  Wrong output: 3129 40B LOT OF SHOWER CURTAINS CROSSEDOUT  <-- WRONG

RIGHT (the shower curtains description is fully readable; the trailing scribble is irrelevant):
  3129 40B LOT OF SHOWER CURTAINS

The word CROSSEDOUT is ONLY output when the ENTIRE row's description handwriting is scribbled out and unreadable. In that case output exactly: NUMBER ILLEGIBLE CROSSEDOUT (as a full-row replacement, not appended after a readable description).

NEVER append the word CROSSEDOUT to the end of a normal, readable description. Either the whole row's handwriting is struck out (→ output the item # + ILLEGIBLE CROSSEDOUT) or the row is fine (→ output the description normally without any CROSSEDOUT tag).

=== FINAL CHECK BEFORE OUTPUTTING EACH LINE ===
- Every character on the line must be: A-Z, 0-9, or SPACE. Nothing else.
- No tabs. No lowercase. No punctuation at all. No brackets. No dashes. No slashes. No dollar signs.

Do NOT add commentary, do NOT add a "Transcription:" header, do NOT add column labels. Output only the transcribed lines.
"""

# Parallelism cap so we don't overrun API rate limits on huge docs.
# v25.65: temporarily lowered 8 -> 3 while account is on OpenAI Tier 1
# (30k TPM). 8 parallel gpt-4o high-detail calls could burst past 30k
# tokens in one minute and trigger 429s.
# v25.75: bumped to 8 assuming Tier 2 headroom would help. In practice,
# Render Standard is 1 CPU — 8 parallel calls on slow OpenAI days
# pinned the CPU and made the entire site unresponsive to health checks.
# v25.76: reverted to 3, matching what worked reliably for weeks. Trading
# a small amount of good-day throughput for predictable behavior on
# bad OpenAI days. Boring wins.
# v26.7: Ashley wants full sales under 2 minutes. Bumping to 5 — modest
# ~40% throughput gain, still well below the rate-limit ceiling for a
# single OpenAI account. If bad-day timeouts return, the manual restart
# button + jam detector cover us; if 5 becomes a problem we can drop it
# back to 3 in one line.
# v26.8: 5 was still slow on a real sale. Bumping to 8. gpt-4o-mini
# tier-1+ accounts can do dozens of concurrent requests, and the OpenAI
# side has its own request queue if we exceed the true limit — so 8 is
# still safe. Ashley’s target is under 2 min for a mid-size sale.
# v26.8.1: paired with client concurrency 4 (down from 6). 4 clients ×
# 10 photos batch = 40 in flight; server-side 6 concurrent OpenAI calls
# handles them without pinning the 1-CPU Render box. Prior 6/8 combo
# killed even /api/jnj-diag heartbeats mid-build.
MAX_CONCURRENT = 6

# v26.9: QR-ONLY MODE. Ashley's actual workflow doesn't have printed lot
# numbers on tags — dividers are the only signal we need. When True, we
# ONLY scan each photo for the DROPNCOPY-DIVIDER QR code and skip the
# AI "DIVIDER vs ITEM" fallback entirely. This drops per-photo cost from
# 2-5 seconds down to 50-200ms. Photos without a divider QR are treated
# as regular item photos, no AI second-guessing. If a real sale ever
# needs the AI classifier back, flip this to False in one line — the
# old code path is preserved.
QR_ONLY_MODE = True


# v25.77: Unjam telemetry. Every time a call to OpenAI fails with a
# connection error or times out, we record the timestamp. The /api/health
# endpoint reads this list, and if we've had too many failures in the
# last 60 seconds it returns 503 Service Unavailable. Render's health
# check is configured to auto-restart the service when /api/health
# returns 503 repeatedly, so a jammed worker self-heals in ~90 seconds
# instead of waiting for Ashley to notice and hit the restart button.
_openai_recent_failures: list[float] = []
_OPENAI_FAILURE_WINDOW_SEC = 60.0
_OPENAI_FAILURE_THRESHOLD = 15  # 15 failures in 60s = jammed

def _record_openai_failure() -> None:
    now = time.monotonic()
    _openai_recent_failures.append(now)
    # Trim entries older than the window so the list can't grow unbounded.
    cutoff = now - _OPENAI_FAILURE_WINDOW_SEC
    while _openai_recent_failures and _openai_recent_failures[0] < cutoff:
        _openai_recent_failures.pop(0)

def _openai_failure_count_recent() -> int:
    now = time.monotonic()
    cutoff = now - _OPENAI_FAILURE_WINDOW_SEC
    while _openai_recent_failures and _openai_recent_failures[0] < cutoff:
        _openai_recent_failures.pop(0)
    return len(_openai_recent_failures)


# v25.77: hard per-attempt timeout. A single OpenAI Vision call must
# complete within this budget or we abandon it (and the retry loop
# decides whether to try again). Prevents ONE stuck call from pinning
# the CPU for 15 minutes waiting on OpenAI to reply.
# v26.21.0: thinking models are slower, so allow 150s per try on Perplexity.
_OPENAI_PER_ATTEMPT_TIMEOUT_SEC = 150.0 if _PPLX_KEY else 60.0


async def _openai_with_retry(coro_factory, *, max_attempts: int = 4, op_name: str = "openai"):
    """Call an OpenAI SDK coroutine with automatic retry on transient errors.

    v25.65: added to make sheet builds resilient to short 429 (rate limit)
    spikes without changing model, prompt, image bytes, or output. Retries
    ONLY on transient failures (429, connection/timeout, 5xx). Any real
    error (4xx other than 429) is re-raised immediately so callers still
    see genuine problems. Honors the server's Retry-After hint when present,
    otherwise uses exponential backoff.

    v25.77: two safety changes to prevent CPU pinning on bad OpenAI days:
      1. Default max_attempts lowered from 8 -> 4. On truly-dead OpenAI,
         8 retries with 1+2+4+8+15+15+15+15 = ~83s of waiting per call
         piled up across dozens of parallel calls. 4 retries = 1+2+4+8
         = ~15s max, much less pileup.
      2. Wait cap lowered from 15s -> 8s per retry. Same reasoning.
      3. Each attempt is wrapped in asyncio.wait_for() with a 60s hard
         timeout, so an OpenAI call that just hangs indefinitely can't
         hold a worker forever. Timeout counts as a transient failure
         and triggers the retry path.
      4. Every transient failure is recorded in _openai_recent_failures
         so /api/health can report a 503 when too many are piling up,
         which triggers Render auto-restart.

    Pass a zero-arg lambda that creates the coroutine, e.g.:
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(model=..., messages=...),
            op_name="transcribe_image",
        )
    We need a factory (not a coroutine) because a coroutine can only be
    awaited once; on retry we must build a fresh one.
    """
    last_exc: Optional[BaseException] = None
    for attempt in range(max_attempts):
        try:
            # v25.77: hard per-attempt timeout. If this raises TimeoutError,
            # the outer except block treats it like a connection/timeout
            # and retries (or exhausts).
            return await asyncio.wait_for(coro_factory(), timeout=_OPENAI_PER_ATTEMPT_TIMEOUT_SEC)
        except RateLimitError as e:
            last_exc = e
            # Honor server hint if present (headers.retry-after, in seconds)
            wait = 0.0
            try:
                hdr = getattr(e, "response", None)
                if hdr is not None:
                    ra = hdr.headers.get("retry-after") if hasattr(hdr, "headers") else None
                    if ra:
                        wait = float(ra)
            except Exception:
                wait = 0.0
            if wait <= 0:
                wait = min(2 ** attempt, 8)
            _record_openai_failure()
            print(f"[{op_name}] 429 rate limit; retry {attempt + 1}/{max_attempts} in {wait:.1f}s")
            await asyncio.sleep(wait)
            continue
        except (APIConnectionError, APITimeoutError, asyncio.TimeoutError) as e:
            last_exc = e
            wait = min(2 ** attempt, 8)
            _record_openai_failure()
            print(f"[{op_name}] connection/timeout; retry {attempt + 1}/{max_attempts} in {wait:.1f}s")
            await asyncio.sleep(wait)
            continue
        except APIStatusError as e:
            # Only retry on 5xx server errors; re-raise 4xx immediately.
            status = getattr(e, "status_code", None)
            if status is None or status < 500:
                raise
            last_exc = e
            wait = min(2 ** attempt, 8)
            _record_openai_failure()
            print(f"[{op_name}] server {status}; retry {attempt + 1}/{max_attempts} in {wait:.1f}s")
            await asyncio.sleep(wait)
            continue
    # Exhausted retries -- surface the last error unchanged
    assert last_exc is not None
    raise last_exc


# --------------------- helpers ---------------------

def _crop_left_column_zoomed(image_bytes: bytes) -> Optional[bytes]:
    """v25.68: crop the leftmost 22% of the sheet and zoom it 2x so the
    item-number column becomes ~44% of the input width at 2x pixel density.
    Gives the AI a much bigger view of just the digits, which fixes closed-top
    3-vs-2 misreads and other subtle handwriting ambiguity. Returns PNG bytes,
    or None if cropping fails (in which case caller skips the second pass).
    """
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img = img.convert("RGB")
            w, h = img.size
            # Grab a bit past the office-use column so we also see the lot code
            # for context. Real sheets: item column is ~0-15% of width, lot
            # column ~15-25%. Crop to 22% to be safe. Skip the top 10% (header)
            # and bottom 5% (blank rows) to reduce distraction.
            left = img.crop((0, int(h * 0.10), int(w * 0.22), int(h * 0.95)))
            # Zoom 2x for the model. Bicubic gives clean digit edges.
            zoomed = left.resize(
                (left.size[0] * 2, left.size[1] * 2), Image.BICUBIC
            )
            buf = io.BytesIO()
            zoomed.save(buf, format="PNG", optimize=True)
            return buf.getvalue()
    except Exception as e:
        print(f"[crop_left_column] failed: {e}")
        return None


async def _read_left_column_numbers(image_bytes: bytes) -> List[str]:
    """v25.68: dedicated second-pass read of just the item-number column
    at 2x zoom. Returns a list of item numbers in row order, or [] if the
    call fails. This is the reconciliation source of truth for cases where
    the full-page transcription misread the tens/hundreds digit.
    """
    cropped = _crop_left_column_zoomed(image_bytes)
    if cropped is None:
        return []
    b64 = base64.standard_b64encode(cropped).decode("utf-8")
    data_url = f"data:image/png;base64,{b64}"
    try:
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(
                model="gpt-4o",
                max_tokens=800,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {"url": data_url, "detail": "high"},
                            },
                            {
                                "type": "text",
                                "text": (
                                    "This is the left edge of a handwritten auction intake sheet, zoomed 2x. "
                                    "Read ONLY the item numbers written in the far-left OFFICE USE ONLY column, "
                                    "in top-to-bottom order. "
                                    "These numbers are almost always sequential by 1 (e.g. 8531, 8532, 8533, 8534). "
                                    "CRITICAL: handwritten 3s often have a closed loopy top that looks like a 2. "
                                    "If you see a run of numbers where the last digit alternates (like 8521, 8532, 8533, 8534), "
                                    "the '8521' is almost certainly a misread '8531' - fix it. "
                                    "Same for 6s that look like 2s (loopy top): if the sequence is 3062, 3023, 3064 you know 3023 is really 3063. "
                                    "CRITICAL 0-vs-1: handwritten 0s written tightly can look like 1s. If you see 1001, 1001, 1002, 1003 (duplicate first row), the first row is almost certainly 1000. If row 2 equals what you read for row 1, row 1 is actually one less. "
                                    "NEVER output duplicate consecutive numbers - if two rows in a row have the same number, the FIRST one is one less. "
                                    "Every filled row on the sheet should have a number. Skip blank rows (rows with only 'Lot' printed but no number written). "
                                    "Output one number per line, nothing else. No labels, no commentary, no headers. "
                                    "Include letter prefixes/suffixes if written (G6182, F1234). "
                                    "If a row's number is truly unreadable, output ILLEGIBLE on its own line."
                                ),
                            },
                        ],
                    }
                ],
            ),
            op_name="read_left_column",
        )
        raw = (resp.choices[0].message.content or "").strip()
        nums = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            if line == "ILLEGIBLE":
                nums.append("")
                continue
            m = re.match(r"^([A-Z]*\d{2,}[A-Z]*)\b", line.upper())
            if m:
                nums.append(m.group(1))
        return nums
    except Exception as e:
        print(f"[read_left_column] failed: {e}")
        return []


def _fix_first_row_duplicate(transcript: str) -> str:
    """v25.70: deterministic fix for the specific 0-vs-1 first-row misread.

    If rows 2..N are perfectly sequential by 1, and row 1 is >= row 2
    (which is impossible in a real sequential run - row 1 should be row 2 - 1),
    force row 1 to be row 2 - 1. Catches the common handwritten-0 misread
    where row 1 (actually 1000) gets read as 1001 and matches row 2.
    """
    lines = transcript.splitlines()
    items = []
    for i, line in enumerate(lines):
        if line.startswith("---") and line.endswith("---"):
            continue
        m = ITEM_NUMBER_RE.match(line.strip())
        if m:
            num = m.group(1)
            digits = re.sub(r"[^0-9]", "", num)
            if not digits or len(digits) < 3:
                continue
            prefix = re.match(r"^([A-Z]*)", num).group(1)
            suffix_m = re.search(r"([A-Z]*)$", num)
            suffix = suffix_m.group(1) if suffix_m else ""
            items.append((i, num, int(digits), prefix, suffix))
    if len(items) < 3:
        return transcript
    tail_sequential = all(
        items[k + 1][2] == items[k][2] + 1 for k in range(1, len(items) - 1)
    )
    if not tail_sequential:
        return transcript
    row1_int = items[0][2]
    row2_int = items[1][2]
    if row1_int < row2_int:
        return transcript
    new_row1_int = row2_int - 1
    line_idx, old_num, _, prefix, suffix = items[0]
    new_num = f"{prefix}{new_row1_int}{suffix}"
    print(f"[fix_first_row_duplicate] row 1 '{old_num}' -> '{new_num}' "
          f"(row 2 = {row2_int}, so row 1 must be {new_row1_int})")
    new_lines = list(lines)
    new_lines[line_idx] = re.sub(
        r"^([A-Z]*\d{3,}[A-Z]*)",
        new_num,
        new_lines[line_idx].strip(),
        count=1,
    )
    return "\n".join(new_lines)


def _enforce_verified_item_numbers(transcript: str, verified_nums: List[str], warnings_out: list = None) -> str:
    """v26.17.19: Ashley's rule with flag-instead-of-drop.

    Mutates `warnings_out` (if provided) with any uncertain-row flags.
    Returns the (possibly auto-merged) transcript string. Backward-compatible
    with callers that pass no warnings list.

    Returns a tuple (transcript, warnings) where warnings is a list of
    {"item_num": str, "reason": str} for rows the enforcer is uncertain
    about. Auto-merges the HIGH-CONFIDENCE cases (duplicate # of the row
    above, or duplicate ahead where the wrap is the first occurrence).
    UNCERTAIN cases (# doesn't match the verified list at that position)
    are KEPT AS-IS with a warning so Ashley can review and fix manually
    with the existing merge/split/delete row tools. This preserves the
    photo-matching sequence — the enforcer never removes a row it isn't
    sure about.

    Ground truth = verified_nums (from a dedicated 2x-zoom OCR pass of just
    the item # column). If the sheet has N item numbers written and the AI
    produced N+K transcript rows, exactly K rows are fake wrap-line rows.

    Detection: for each transcript row, find the closest match in
    verified_nums by position. The FIRST row anchors to verified_nums[0].
    Then we walk both lists together. A transcript row whose item # does
    NOT match the expected verified # (either off-by-one or repeated) is
    a wrap line — append its text to the previous real row, drop it, and
    do NOT advance the verified pointer.

    This catches the case v26.17.14 missed: when the AI reuses the correct
    NEXT number for a wrap line (labeling '1934 NICKEL...' as '3104' when
    3104 is really 'TWO 1964 HALF DOLLARS'), shifting real descriptions
    down by one. Result: transcript has one more row than verified. We
    detect the shift by comparing row counts and content, and collapse
    the extra row into the wrap position.

    Falls back to the previous sequence-only check if verified_nums is
    unavailable.

    Example (Gerald LaFever bug):
        3102 45C ...
        3103 93  COIN LOT 2 DOLLAR BILLS 2005 MINT SET 2001 MINT SET
        3104 93  1934 NICKEL 1908 NICKEL 1908 INDIAN CENT ...   <-- AI invented
        3105 93  TWO 1964 HALF DOLLARS 40% ONE IS GRADED AU55

    3104 SHOULD be +1 from 3103 = 3104. That row IS in sequence, so it
    passes the check — but the DESCRIPTION under it is wrong (it's really
    the wrap of 3103, and the real 3104 description got shoved down to 3105).

    Correct handling: walk rows in order. First row anchors the sequence.
    Then every following row must be previous+1. If it is, it's real.
    If it's NOT (skipped ahead by 2+, or repeated, or went backward),
    that row is a wrap line — append its text to the row above and drop it.
    After merging, keep expecting the same next # (don't advance the
    expected counter).

    Also handles the case where the AI reuses a valid number for a wrap
    line and shifts everything down: if a row is 'expected+1' but the
    row AFTER it repeats a number, we detect the extra row and merge it.

    Note: verified_nums (from the zoomed left-column reader) is ONLY used
    as an anchor to trust the starting number. The sequence rule itself
    is deterministic and does not require the AI.
    """
    warnings = warnings_out if warnings_out is not None else []
    if not transcript.strip():
        return transcript

    def _digits_only(s: str) -> str:
        return re.sub(r"[^0-9]", "", s or "")

    lines = transcript.splitlines()

    # First, collect every line's item # (or None for separators/blanks).
    parsed = []  # list of (idx, item_num_int_or_None, raw_line)
    for i, raw in enumerate(lines):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            parsed.append((i, None, line))
            continue
        if stripped.startswith("---") and stripped.endswith("---"):
            parsed.append((i, None, line))
            continue
        m = ITEM_NUMBER_RE.match(stripped)
        if not m:
            parsed.append((i, None, line))
            continue
        digits = _digits_only(m.group(1))
        if len(digits) < 3:
            parsed.append((i, None, line))
            continue
        parsed.append((i, int(digits), line))

    # Find the first real item # to anchor the sequence.
    first_item_idx = None
    for j, (_, num, _) in enumerate(parsed):
        if num is not None:
            first_item_idx = j
            break
    if first_item_idx is None:
        return transcript

    def _extract_wrap_text(line: str) -> str:
        """Return everything after item# and optional lot code."""
        parts = line.strip().split(None, 2)
        if len(parts) < 2:
            return ""
        second = parts[1]
        if len(second) <= 4 and re.match(r"^[A-Z0-9]+$", second):
            return parts[2].strip() if len(parts) >= 3 else ""
        return " ".join(parts[1:]).strip()

    def _append_to_last_real_row(kept: list, text: str) -> bool:
        if not text:
            return True
        for k in range(len(kept) - 1, -1, -1):
            prev = kept[k].strip()
            if not prev or prev.startswith("---"):
                continue
            if ITEM_NUMBER_RE.match(prev):
                kept[k] = kept[k].rstrip() + " " + text
                return True
        return False

    # ============================================================
    # PRIMARY PATH: use verified_nums from the zoomed left-column reader
    # as ground truth for how many rows the sheet has, and what item #
    # each row should have.
    # ============================================================
    verified_ints = []
    if verified_nums:
        for v in verified_nums:
            vd = _digits_only(v)
            if len(vd) >= 3:
                verified_ints.append(int(vd))

    if verified_ints and len(verified_ints) >= 2:
        # Walk transcript rows and verified list together.
        # For each transcript row: if its item # matches verified_ints[v_idx],
        # keep it and advance v_idx. Otherwise it's a fake wrap row — merge
        # its text into the row above.
        #
        # SPECIAL CASE (v26.17.16 fix): if the AI produced a fake row with the
        # SAME # as the expected NEXT real row, we would previously accept the
        # fake as real and then reject the real row that follows. Detect this
        # by looking ahead: if this row's # matches expected AND the very next
        # row also matches expected (i.e. duplicate), then THIS row is the
        # fake wrap-line (it appeared first because the wrap line is above the
        # real row on the sheet). Merge THIS row's text into the row above and
        # let the next row take the real slot.
        kept = []
        dropped_count = 0
        v_idx = 0
        item_rows = [(idx, n, l) for (idx, n, l) in parsed if n is not None]
        # Build a lookup from parsed index -> position in item_rows
        item_row_by_orig_idx = {orig_idx: pos for pos, (orig_idx, _, _) in enumerate(item_rows)}

        # ------------------------------------------------------------
        # v26.17.17: STARTUP ANCHOR VALIDATION
        # Check the first three transcript item rows against verified_ints
        # to make sure we're starting from the right place. If the very first
        # item row is wrong (fake wrap-line prepended), the whole walk is
        # shifted and everything after it merges into the wrong parent.
        #
        # We check the first 3 transcript rows against the first 3 verified
        # numbers. If they don't line up, we try skipping 1 transcript row
        # (as a wrap-line into a synthetic "row zero") to see if that aligns.
        # ------------------------------------------------------------
        def _first_three_match(transcript_offset: int, verified_offset: int) -> bool:
            """Do transcript item rows [offset..offset+2] equal verified[v_off..v_off+2]?"""
            for k in range(3):
                t_idx = transcript_offset + k
                v_idx_local = verified_offset + k
                if t_idx >= len(item_rows) or v_idx_local >= len(verified_ints):
                    return t_idx >= len(item_rows) and v_idx_local >= len(verified_ints)
                if item_rows[t_idx][1] != verified_ints[v_idx_local]:
                    return False
            return True

        prepend_wrap_indices = set()  # transcript item-row positions to treat as wrap for row zero
        if len(item_rows) >= 3 and len(verified_ints) >= 3:
            if not _first_three_match(0, 0):
                # Try skipping the first transcript row.
                if _first_three_match(1, 0):
                    prepend_wrap_indices.add(0)
                    print(
                        f"[enforce-verified] first row misaligned. Skipping transcript row 0 "
                        f"(#{item_rows[0][1]}) as a leading wrap-line. "
                        f"Verified starts at {verified_ints[0]}.",
                        flush=True,
                    )
                elif _first_three_match(2, 0):
                    prepend_wrap_indices.add(0)
                    prepend_wrap_indices.add(1)
                    print(
                        f"[enforce-verified] first two rows misaligned. Skipping transcript rows "
                        f"0-1 as leading wrap-lines. Verified starts at {verified_ints[0]}.",
                        flush=True,
                    )
                else:
                    # Can't find a clean 3-row alignment. Log and proceed — the
                    # row-by-row walker below will still catch what it can.
                    print(
                        f"[enforce-verified] WARNING: first 3 transcript item rows "
                        f"{[r[1] for r in item_rows[:3]]} don't match verified "
                        f"{verified_ints[:3]}. Proceeding with best-effort walk.",
                        flush=True,
                    )

        # Track which item-row positions to force-treat as fake wrap lines.
        force_wrap_orig_idxs = {item_rows[p][0] for p in prepend_wrap_indices}
        for parsed_pos, (orig_idx, num, line) in enumerate(parsed):
            stripped = line.strip()
            if not stripped:
                kept.append(line)
                continue
            if stripped.startswith("---") and stripped.endswith("---"):
                kept.append(line)
                continue
            if num is None:
                kept.append(line)
                continue
            # FORCED WRAP (from startup anchor validation): treat this item row
            # as a leading wrap-line and merge it into the row above (or drop
            # if there is no row above).
            if orig_idx in force_wrap_orig_idxs:
                wrap = _extract_wrap_text(line)
                if _append_to_last_real_row(kept, wrap):
                    dropped_count += 1
                    continue
                # No previous row — nothing to merge into; drop silently.
                dropped_count += 1
                continue
            # We ran out of verified numbers — remaining rows are all fake wraps.
            if v_idx >= len(verified_ints):
                wrap = _extract_wrap_text(line)
                if _append_to_last_real_row(kept, wrap):
                    dropped_count += 1
                    continue
                kept.append(line)
                continue
            # ------------------------------------------------------------
            # v26.17.18: 3-NUMBER WINDOW CHECK
            # Instead of only checking the single expected verified #,
            # look at a 3-wide window: previous, current, next.
            #  • Match on PREVIOUS → duplicate of the row above → fake wrap.
            #  • Match on CURRENT  → real row → keep and advance.
            #  • Match on NEXT     → the AI skipped a row → the last kept row
            #     was actually a fake wrap-line and stole this row's slot.
            #     Fold the last kept row's tail text into its parent, drop
            #     it, and re-anchor to this row at NEXT.
            #  • Match on NONE     → the AI invented this number → fake wrap.
            # ------------------------------------------------------------
            prev_v = verified_ints[v_idx - 1] if v_idx > 0 else None
            curr_v = verified_ints[v_idx]
            next_v = verified_ints[v_idx + 1] if v_idx + 1 < len(verified_ints) else None

            # CASE 1: matches CURRENT verified. Also check the look-ahead
            # duplicate case (next transcript row has the same #).
            if num == curr_v:
                my_pos = item_row_by_orig_idx.get(orig_idx)
                next_item_num = None
                if my_pos is not None and my_pos + 1 < len(item_rows):
                    next_item_num = item_rows[my_pos + 1][1]
                if next_item_num == curr_v:
                    # Duplicate ahead — THIS row is the fake wrap-line above
                    # the real row.
                    wrap = _extract_wrap_text(line)
                    if _append_to_last_real_row(kept, wrap):
                        dropped_count += 1
                        continue
                kept.append(line)
                v_idx += 1
                continue

            # CASE 2: matches PREVIOUS verified — duplicate of the row above.
            if prev_v is not None and num == prev_v:
                wrap = _extract_wrap_text(line)
                if _append_to_last_real_row(kept, wrap):
                    dropped_count += 1
                    continue

            # CASE 3: matches NEXT verified — the last kept row was fake and
            # stole this row's slot. Peel the tail off the last kept row,
            # re-attach it as wrap text to the row before, and advance so
            # THIS row takes the NEXT slot.
            if next_v is not None and num == next_v:
                # Find the last kept row that has an item # AND matches
                # verified_ints[v_idx] (the slot we're skipping).
                for k in range(len(kept) - 1, -1, -1):
                    prev_line = kept[k].strip()
                    if not prev_line or prev_line.startswith("---"):
                        continue
                    m2 = ITEM_NUMBER_RE.match(prev_line)
                    if not m2:
                        continue
                    prev_num = int(_digits_only(m2.group(1)))
                    if prev_num == curr_v:
                        # This kept row occupies the slot we now know is fake.
                        wrap = _extract_wrap_text(kept[k])
                        # Remove the fake row from kept.
                        del kept[k]
                        # Merge its wrap text into whatever real row is above.
                        _append_to_last_real_row(kept, wrap)
                        dropped_count += 1
                        break
                    # Only inspect the most recent item row.
                    break
                # Now consume the NEXT verified slot with this row.
                kept.append(line)
                v_idx += 2  # skip the empty curr slot, land past next
                continue

            # CASE 4: matches NONE — uncertain. Keep the row so we don't
            # break the photo-matching sequence, but flag it for Ashley
            # to review manually. Advance the verified pointer so we
            # don't spam warnings on every downstream row.
            kept.append(line)
            warnings.append({
                "item_num": str(num),
                "reason": (
                    f"# doesn't match sheet at this position "
                    f"(sheet shows {prev_v}, {curr_v}, {next_v}) — please check"
                ),
            })
            v_idx += 1

        # After walking, we may have MORE rows to reconcile: if v_idx <
        # len(verified_ints), the transcript is missing rows the sheet has.
        # That's a first-pass OCR miss (the AI merged multiple items into
        # one row, or skipped a row entirely). Insert PLACEHOLDER rows for
        # each missing # so Ashley sees a flagged, empty row in the review
        # screen instead of them disappearing silently. Preserves the
        # sheet's row count and the photo-matching sequence.
        if v_idx < len(verified_ints):
            missing = verified_ints[v_idx:]
            print(
                f"[enforce-verified] transcript is MISSING {len(missing)} row(s) "
                f"the sheet has: {missing}. Inserting flagged placeholders.",
                flush=True,
            )
            for miss in missing:
                kept.append(f"{miss} [ADD DESCRIPTION HERE]")
                warnings.append({
                    "item_num": str(miss),
                    "reason": "AI didn't type this item — the sheet has this lot # but nothing was written for it. Type the description.",
                })

        # ALSO: for any verified # that never made it into `kept` because
        # earlier iterations moved past it without matching (e.g. AI
        # produced a row whose # matched a LATER verified slot, skipping
        # over earlier ones), backfill those too. Scan kept text to see
        # which verified #s are represented.
        kept_text_all = "\n".join(kept)
        for vi, vint in enumerate(verified_ints):
            v_str = str(vint)
            # Look for the exact # at start of a line, or preceded by whitespace
            found = False
            for line in kept:
                first_tok = line.strip().split(" ", 1)[0] if line.strip() else ""
                if first_tok == v_str:
                    found = True
                    break
            if not found:
                # Already-flagged? Skip duplicate warning.
                if any(w.get("item_num") == v_str for w in warnings):
                    continue
                # Insert in sequence order: find the right spot in `kept`
                # by scanning existing item numbers.
                insert_idx = len(kept)
                for ki, kline in enumerate(kept):
                    ktok = kline.strip().split(" ", 1)[0] if kline.strip() else ""
                    try:
                        if int(ktok) > vint:
                            insert_idx = ki
                            break
                    except (ValueError, TypeError):
                        continue
                kept.insert(insert_idx, f"{v_str} [ADD DESCRIPTION HERE]")
                warnings.append({
                    "item_num": v_str,
                    "reason": "AI didn't type this item — the sheet has this lot # but nothing was written for it. Type the description.",
                })
                print(
                    f"[enforce-verified] backfilled missing # {v_str} at position {insert_idx}",
                    flush=True,
                )

        if dropped_count > 0:
            print(
                f"[enforce-verified] dropped {dropped_count} fake wrap row(s) "
                f"to match sheet's actual row count. "
                f"Verified: {verified_ints}",
                flush=True,
            )
        if warnings:
            print(
                f"[enforce-verified] flagged {len(warnings)} row(s) as uncertain: "
                f"{[w['item_num'] for w in warnings]}",
                flush=True,
            )
        return "\n".join(kept)

    # ============================================================
    # FALLBACK PATH: no verified_nums available. Fall back to the
    # sequence-only rule (each row must be previous+1, else it's a wrap).
    # High-confidence duplicates still auto-merge; anything else is
    # kept as-is and flagged for Ashley to review.
    # ============================================================
    kept = []
    dropped_count = 0
    expected = None
    for (_, num, line) in parsed:
        stripped = line.strip()
        if not stripped or (stripped.startswith("---") and stripped.endswith("---")):
            kept.append(line)
            expected = None
            continue
        if num is None:
            kept.append(line)
            continue
        if expected is None:
            kept.append(line)
            expected = num + 1
            continue
        if num == expected:
            kept.append(line)
            expected = num + 1
            continue
        # Out of sequence. Only auto-merge if this row's # is a duplicate
        # of the row we just kept (very high confidence wrap). Otherwise
        # keep the row and flag it.
        prev_kept_num = None
        for k in range(len(kept) - 1, -1, -1):
            prev_stripped = kept[k].strip()
            if not prev_stripped or prev_stripped.startswith("---"):
                continue
            m3 = ITEM_NUMBER_RE.match(prev_stripped)
            if m3:
                prev_kept_num = int(_digits_only(m3.group(1)))
                break
        if prev_kept_num is not None and num == prev_kept_num:
            wrap = _extract_wrap_text(line)
            if _append_to_last_real_row(kept, wrap):
                dropped_count += 1
                continue
        # Uncertain — keep the row, flag it, resync expected pointer.
        kept.append(line)
        warnings.append({
            "item_num": str(num),
            "reason": f"# out of sequence (expected {expected}) — please check",
        })
        expected = num + 1

    if dropped_count > 0:
        print(
            f"[enforce-sequence-fallback] auto-merged {dropped_count} duplicate row(s)",
            flush=True,
        )
    if warnings:
        print(
            f"[enforce-sequence-fallback] flagged {len(warnings)} uncertain row(s)",
            flush=True,
        )
    return "\n".join(kept)


def _reconcile_item_numbers(transcript: str, verified_nums: List[str]) -> str:
    """v25.68: if the second-pass left-column reader gave us a list of item
    numbers that clearly disagree with the main transcript, replace the
    transcript's item numbers with the verified ones.

    Only rewrites when we have HIGH confidence:
    - Same number of rows on both sides (with tolerance of +/-1)
    - Verified numbers are consistently sequential (each = previous + 1)
    - Transcript numbers are also sequential but with a fixed offset (like -10)

    In all other cases we leave the transcript alone - better to let the user
    click "Fix lot #s on this sheet" than to corrupt a partial match.
    """
    if not verified_nums:
        return transcript
    lines = transcript.splitlines()
    transcript_items = []
    for i, line in enumerate(lines):
        if line.startswith("---") and line.endswith("---"):
            continue
        m = ITEM_NUMBER_RE.match(line.strip())
        if m:
            transcript_items.append((i, m.group(1)))
    if not transcript_items or len(verified_nums) < 2:
        return transcript

    def to_int(s):
        digits = re.sub(r"[^0-9]", "", s)
        return int(digits) if digits.isdigit() and len(digits) >= 3 else None

    tr_ints = [to_int(n) for _, n in transcript_items]
    vf_ints = [to_int(n) for n in verified_nums if n]
    if any(x is None for x in tr_ints) or any(x is None for x in vf_ints):
        return transcript

    def is_sequential(ints):
        return all(ints[i + 1] == ints[i] + 1 for i in range(len(ints) - 1))

    if not is_sequential(tr_ints) or not is_sequential(vf_ints):
        return transcript
    if abs(len(tr_ints) - len(vf_ints)) > 1:
        return transcript
    offset = vf_ints[0] - tr_ints[0]
    if offset == 0:
        return transcript
    if abs(offset) > 100:
        return transcript
    print(f"[reconcile] shifting transcript item numbers by {offset:+d} "
          f"(transcript first={tr_ints[0]}, verified first={vf_ints[0]})")
    new_lines = list(lines)
    for (line_idx, old_num), old_int in zip(transcript_items, tr_ints):
        new_int = old_int + offset
        prefix = re.match(r"^([A-Z]*)", old_num).group(1)
        suffix_m = re.search(r"([A-Z]*)$", old_num)
        suffix = suffix_m.group(1) if suffix_m else ""
        new_num = f"{prefix}{new_int}{suffix}"
        line = new_lines[line_idx]
        new_lines[line_idx] = re.sub(
            r"^([A-Z]*\d{3,}[A-Z]*)",
            new_num,
            line.strip(),
            count=1,
        )
    return "\n".join(new_lines)


# v26.17.22: strip a stray trailing "CROSSEDOUT" tag the AI sometimes
# appends when it sees a scribble at the end of a row. The rule is:
# either the WHOLE row is crossed out (→ output is "NUMBER ILLEGIBLE
# CROSSEDOUT" as a full replacement) or the row is fine (no CROSSEDOUT
# tag at all). A description like "LOT OF SHOWER CURTAINS CROSSEDOUT"
# has readable content, so the trailing CROSSEDOUT is bogus — strip it.
_TRAILING_CROSSEDOUT_RE = re.compile(r"\s+CROSSEDOUT\s*$", re.IGNORECASE)


def _strip_trailing_crossedout(transcript: str) -> str:
    """Remove a stray CROSSEDOUT suffix from any row whose description has
    other real words in it. Leaves fully-illegible rows alone (those look
    like 'NUMBER ILLEGIBLE CROSSEDOUT' with no other content).
    """
    if not transcript:
        return transcript
    out_lines = []
    stripped_count = 0
    for ln in transcript.split("\n"):
        raw = ln.rstrip()
        if not raw.strip():
            out_lines.append(ln)
            continue
        # Only strip when the row has real description content beyond
        # ILLEGIBLE / CROSSEDOUT. Split on spaces and see if there is at
        # least one description word that isn't ILLEGIBLE or CROSSEDOUT.
        tokens = raw.split()
        # tokens[0] = item#, tokens[1] usually lot code or first desc word.
        # Check if any token past position 1 is a real description word
        # (not ILLEGIBLE, not CROSSEDOUT).
        desc_tokens = tokens[1:] if len(tokens) > 1 else []
        has_real_desc = any(
            t.upper() not in ("ILLEGIBLE", "CROSSEDOUT")
            for t in desc_tokens
        )
        if has_real_desc and _TRAILING_CROSSEDOUT_RE.search(raw):
            new_ln = _TRAILING_CROSSEDOUT_RE.sub("", raw)
            out_lines.append(new_ln)
            stripped_count += 1
        else:
            out_lines.append(ln)
    if stripped_count:
        print(
            f"[strip-crossedout] removed stray trailing CROSSEDOUT from "
            f"{stripped_count} row(s) with real descriptions",
            flush=True,
        )
    return "\n".join(out_lines)


# v26.17.21: patterns that signal a description was actually the wrap-line
# of the previous row, wrongly attached to this row. These fire ONLY if
# they appear at the very start of a row's description text.
_SUSPICIOUS_WRAP_STARTS = [
    # "3 REELS", "12 BOOKS", "6 DOLLS" — quantity + plural noun. The digit
    # part is 1-2 digits (real item numbers are 3+) followed by an ALL-CAPS
    # word ending in S (plural).
    re.compile(r"^\d{1,2}\s+[A-Z]{2,}S\b"),
    # "AND MORE", "PLUS CARRIERS", "IN GOOD CONDITION", "WITH BOX" —
    # mid-sentence connectors that never start a real item.
    re.compile(r"^(AND|PLUS|WITH|IN|OR)\s+[A-Z]+"),
]


def _flag_suspicious_wrap_starts(transcript: str, warnings_out: list = None) -> None:
    """Scan each transcript row for descriptions that start with a pattern
    strongly suggesting the text is really a wrap-line for the row ABOVE.
    Adds warnings for uncertain rows so the review screen highlights them.
    Never modifies the transcript — pure flagging.
    """
    if warnings_out is None:
        return
    lines = [ln for ln in (transcript or "").split("\n") if ln.strip()]
    for ln in lines:
        parts = ln.strip().split(" ", 1)
        if len(parts) < 2:
            continue
        item_num, rest = parts[0], parts[1].strip()
        # Strip a leading lot-code token (short 1-4 char alnum) so we test
        # the actual description, not the lot code. Lot codes like "42C",
        # "O", "37B" — up to 4 chars, mixed alnum.
        rest_tokens = rest.split(" ", 1)
        if len(rest_tokens) >= 2 and 1 <= len(rest_tokens[0]) <= 4:
            desc = rest_tokens[1].strip()
        else:
            desc = rest
        for pat in _SUSPICIOUS_WRAP_STARTS:
            if pat.match(desc):
                # Don't double-flag if already flagged.
                if any(w.get("item_num") == item_num for w in warnings_out):
                    break
                warnings_out.append({
                    "item_num": item_num,
                    "reason": (
                        f"This row's description starts with '{desc[:30]}' — that reads like a "
                        f"wrap-line from the row above. Check if this text should be moved "
                        f"up to the previous row."
                    ),
                })
                print(
                    f"[flag-wrap] {item_num} desc starts with suspicious pattern: {desc[:40]!r}",
                    flush=True,
                )
                break


async def transcribe_image(image_bytes: bytes, media_type: str, warnings_out: list = None) -> str:
    b64 = base64.standard_b64encode(image_bytes).decode("utf-8")
    data_url = f"data:{media_type};base64,{b64}"
    # v25.68: run the main transcription and the left-column-only second pass
    # in parallel, then reconcile. The second pass reads a 2x-zoomed crop of
    # just the item-number column, which the model reads much more reliably
    # (fixes 3-with-closed-top-looks-like-2 handwriting misreads that were
    # cascading through the whole sheet via the sequential-by-1 rule).
    main_task = _openai_with_retry(
        lambda: _current_client.get().chat.completions.create(
            model="gpt-4o",
            max_tokens=4000,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": data_url, "detail": "high"},
                        },
                        {
                            "type": "text",
                            "text": "Transcribe all text on this page. Output only the transcription. Pay special attention to the leftmost column of numbers - those are the item / lot numbers. On handwritten sheets: a 6 can have a loopy closed top that looks like a 2; a 3 can have a flat closed top that ALSO looks like a 2; a 0 can look like a 1 when written tightly; a 4 can look like a 9 when the top is closed. If the number is part of a sequential run (like 3062, 3063, 3064 or 1000, 1001, 1002), keep it in sequence and do NOT reset the tens/hundreds/thousands digit mid-run. When in doubt on the FIRST row of a sheet, LOOK AT ROW 2 AND WORK BACKWARDS: if row 2 is clearly 1001 then row 1 must be 1000, not 1001; if row 2 is 8532 then row 1 must be 8531, not 8521. NEVER duplicate an item number - if the second row's number is what you think the first row is, you have misread the first row and it should be one less.",
                        },
                    ],
                },
            ],
        ),
        op_name="transcribe_image",
    )
    left_task = _read_left_column_numbers(image_bytes)
    main_resp, verified_nums = await asyncio.gather(main_task, left_task)
    raw = (main_resp.choices[0].message.content or "").strip()
    sanitized = sanitize_transcript(raw)
    # v25.70: deterministic first-row duplicate fix runs BEFORE reconcile so
    # the reconcile logic sees a clean sequential run.
    fixed = _fix_first_row_duplicate(sanitized)
    reconciled = _reconcile_item_numbers(fixed, verified_nums)
    # v26.17.13: Ashley's rule — rows whose item # isn't actually written on
    # the sheet (per the verified left-column reader) can't be real rows;
    # they must be wrap lines for the row above. This runs BEFORE the
    # fact-checker so the fact-checker sees clean, real rows only.
    enforced = _enforce_verified_item_numbers(reconciled, verified_nums, warnings_out=warnings_out)
    # v26.17.4: fact-checker pass. AI compares its transcription against the
    # sheet image and auto-fixes obvious mismatches. Ashley OK'd silent
    # auto-fix because she edits at the end anyway; a wrong auto-fix here
    # is no worse than a wrong first pass.
    try:
        double_checked = await _fact_check_transcript(image_bytes, media_type, enforced)
        # v26.17.22: strip stray trailing CROSSEDOUT tags before flagging
        # and returning. The AI sometimes appends CROSSEDOUT when it sees
        # a scribble at the end of a readable row — that suffix is bogus.
        double_checked = _strip_trailing_crossedout(double_checked)
        # v26.17.21: after fact-check, run a suspicious-wrap heuristic that
        # flags rows whose description starts with a quantity + plural
        # noun pattern (e.g. "3 REELS", "2 KNIVES"). Those are almost always
        # wrap lines that got attached to the wrong parent row.
        _flag_suspicious_wrap_starts(double_checked, warnings_out=warnings_out)
        return double_checked
    except Exception as e:
        # If the fact-checker fails for any reason, fall back to the
        # enforced first-pass output. Never break the pipeline over it.
        print(f"[fact-check] fell back to enforced first pass: {e}", flush=True)
        enforced = _strip_trailing_crossedout(enforced)
        _flag_suspicious_wrap_starts(enforced, warnings_out=warnings_out)
        return enforced


async def _fact_check_transcript(image_bytes: bytes, media_type: str, transcript: str) -> str:
    """v26.17.4: second-pass sanity check.

    Sends the sheet image PLUS the first-pass transcript back to the model
    and asks it to compare row-by-row, fixing any mismatched item numbers,
    lot codes, or descriptions. Output is a full replacement transcript in
    the same format the downstream parser expects.

    Text only — no photos. Auto-fixes silently per Ashley's preference.
    """
    if not (transcript or "").strip():
        return transcript
    b64 = base64.standard_b64encode(image_bytes).decode("utf-8")
    data_url = f"data:{media_type};base64,{b64}"
    check_prompt = (
        "You just transcribed this intake sheet. Below is what you wrote. "
        "Compare it to the sheet image ROW BY ROW and fix ONLY numbers and words "
        "WITHIN the existing rows.\n\n"
        "=== ABSOLUTE HARD LIMITS — NEVER VIOLATE ===\n"
        "You MUST return EXACTLY the same number of rows as the first pass, in "
        "EXACTLY the same order, with EXACTLY the same item numbers in the "
        "far-left column.\n\n"
        "YOU MUST NOT:\n"
        "  - Delete any row (even if it looks like a wrap line or duplicate)\n"
        "  - Add any row\n"
        "  - Merge two rows into one\n"
        "  - Split one row into two\n"
        "  - Renumber any item number\n"
        "  - Reorder any rows\n"
        "  - Move text from one row to another row\n\n"
        "If the first pass produced 9 rows, you MUST return 9 rows. If row 4 "
        "in the input is item #3104, row 4 in your output MUST also be item "
        "#3104. Row structure is FINAL. You are ONLY polishing text within "
        "each row's own boundaries.\n\n"
        "=== WHAT YOU MAY FIX (INSIDE A ROW ONLY) ===\n"
        "For each row, you may fix these within that row only:\n"
        "  1. NUMBERS — wrong digits in the description (e.g. '1961' should be "
        "'1964' if the sheet clearly shows 1964, '90' should be '40%' if the "
        "sheet clearly shows 40%). Only change a number if you are 100% certain "
        "of the correct number by reading the sheet.\n"
        "  2. WORDS — wrong or misspelled words in the description (e.g. "
        "'BOTTLES' should be 'BUCKLES' if the sheet clearly shows buckles, "
        "'BACKGAMMON' should be 'SACAGAWEA' if the sheet clearly shows Sacagawea). "
        "Only change a word if you are 100% certain of the correct word by reading "
        "the sheet.\n"
        "  3. LOT CODE — short 1-4 char code in the lot column. Only change if "
        "you are 100% certain the sheet shows a different value.\n\n"
        "That is the entire list of allowed changes. If your correction would "
        "require doing anything other than swapping numbers or words INSIDE a "
        "single row's description or lot column, do not make the change.\n\n"
        "=== BE EXTREMELY CONSERVATIVE ===\n"
        "Only change a number, word, or lot code if you are 100% certain the "
        "first pass got it wrong AND you can clearly read the correct value "
        "on the sheet. If there is ANY doubt — even 1% — leave it alone.\n\n"
        "=== OUTPUT FORMAT ===\n"
        "  - EXACT same format as the input: one row per line, ITEM_NUMBER "
        "LOT_CODE DESCRIPTION separated by single spaces\n"
        "  - EXACT same row count and same item numbers in the same order\n"
        "  - ALL CAPS for descriptions\n"
        "  - Output ONLY the corrected transcript. No commentary. No explanations. "
        "No markdown fences.\n\n"
        "First-pass transcript to check (return same number of rows, same item "
        "numbers, only numbers/words polished):\n\n"
        f"{transcript}"
    )
    resp = await _openai_with_retry(
        lambda: _current_client.get().chat.completions.create(
            model="gpt-4o",
            max_tokens=4000,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": data_url, "detail": "high"},
                        },
                        {
                            "type": "text",
                            "text": check_prompt,
                        },
                    ],
                },
            ],
        ),
        op_name="fact_check_transcript",
    )
    checked = (resp.choices[0].message.content or "").strip()
    if not checked:
        return transcript
    # Strip any markdown fences the model might slip in despite instructions.
    if checked.startswith("```"):
        lines = checked.split("\n")
        # Drop the fence lines
        lines = [l for l in lines if not l.strip().startswith("```")]
        checked = "\n".join(lines).strip()
    # v26.17.12: HARD structural guard. Fact-check must NEVER change row count,
    # add rows, delete rows, or renumber items. If the fact-checked transcript
    # has a different row count OR different item numbers from the first pass,
    # we discard the fact-check entirely and return the first pass. The
    # fact-checker's only job is to fix numbers and words WITHIN existing rows.
    orig_lines = [l for l in transcript.splitlines() if l.strip()]
    checked_lines = [l for l in checked.splitlines() if l.strip()]

    def _first_token(line: str) -> str:
        parts = line.strip().split()
        return parts[0] if parts else ""

    orig_item_nums = [_first_token(l) for l in orig_lines]
    checked_item_nums = [_first_token(l) for l in checked_lines]

    if len(orig_lines) != len(checked_lines):
        print(
            f"[fact-check] REJECTED — row count changed "
            f"({len(orig_lines)} → {len(checked_lines)}). Discarding fact-check, "
            f"returning first pass unchanged.",
            flush=True,
        )
        return transcript

    if orig_item_nums != checked_item_nums:
        # Row count matches but item numbers were reordered or renumbered.
        print(
            f"[fact-check] REJECTED — item numbers changed. "
            f"Orig: {orig_item_nums} vs Checked: {checked_item_nums}. "
            f"Discarding fact-check, returning first pass unchanged.",
            flush=True,
        )
        return transcript

    print(
        f"[fact-check] OK — {len(orig_lines)} rows, item numbers match. "
        f"Only word/number polishing accepted.",
        flush=True,
    )
    return sanitize_transcript(checked)




async def is_intake_sheet(image_bytes: bytes, media_type: str) -> bool:
    """Ask the AI whether an image is a JnJ intake sheet (grid of item#/description
    rows) vs. a photo of a physical item. Returns True only for a clear yes.
    Used when no PDF was uploaded and we need to pick which image is the sheet.
    """
    b64 = base64.standard_b64encode(image_bytes).decode("utf-8")
    data_url = f"data:{media_type};base64,{b64}"
    try:
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(
            model="gpt-4o-mini",
            max_tokens=10,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": data_url, "detail": "low"},
                        },
                        {
                            "type": "text",
                            "text": (
                                "Is this a paper intake sheet with a grid of "
                                "handwritten rows (item numbers and item "
                                "descriptions)? A sheet has printed headers "
                                "like SELLERS NAME, LOT, DESCRIPTION, or "
                                "OFFICE USE ONLY and multiple rows of writing. "
                                "A photo of a single physical item is NOT a "
                                "sheet. Answer only YES or NO."
                            ),
                        },
                    ],
                },
            ],
            ),
            op_name="is_intake_sheet",
        )
        answer = (resp.choices[0].message.content or "").strip().upper()
        return answer.startswith("YES")
    except Exception:
        return False


# ---- Post-processing safety net ----
# The AI is instructed to output only [A-Z0-9 \n], but we enforce it in code
# so the auction website never sees a stray comma, dash, or apostrophe.

def sanitize_line(text: str) -> str:
    if not text:
        return ""
    s = text.upper()
    # Strip tabs (we're single-column now) - convert to spaces
    s = s.replace("\t", " ")
    # Keep only A-Z, 0-9, and space. Everything else (including $, commas,
    # dashes, apostrophes, periods, etc.) becomes a space so JnJ never sees
    # a symbol in the description.
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    # Collapse runs of spaces into a single space
    s = re.sub(r" +", " ", s)
    return s.strip()

# Item number can be pure digits (6182) or letters+digits+optional letters (G6182, 10686FV).
# We use this to detect valid item lines.
ITEM_NUMBER_RE = re.compile(r'^([A-Z]*\d{3,}[A-Z]*)\b')

# Lot codes are specifically: 1-2 digits + 1 uppercase letter (18A, 17B, 21C, 33C),
# or a single uppercase letter (F, Z, P, C). These come between the item number
# and the actual description.
LOT_CODE_STRICT_RE = re.compile(r'^(\d{1,2}[A-Z]|[A-Z])$')

# The AI often glues the item number and a small following code together with
# no space, like "G198 1969" or "G200 19611" or "G205 P16". If the item number
# is followed by another all-digit or letter+digit chunk of 2-5 chars, and then
# real English words follow, that chunk is the lot code.
def strip_lot_code(line: str) -> str:
    """
    PRESERVE the lot code between the item number and the description.
    JnJ needs the lot number kept as: ITEM_NUMBER LOT_CODE DESCRIPTION

    This function normalizes multi-token lot codes (like "Z 3" or "P 16") into
    a single joined token ("Z3", "P16") so the output has a clean 2-token prefix.

    Examples:
      G6182 18A 2 MATTRESSES...  ->  unchanged (already clean)
      G691 Z 3 COOLAROO...       ->  G691 Z3 COOLAROO...
      G205 P 16 HUNTER GOLF...   ->  G205 P16 HUNTER GOLF...
      G6182 2 MATTRESSES         ->  unchanged (no lot code present)
    """
    parts = line.split(" ")
    if len(parts) < 2:
        return line
    m = ITEM_NUMBER_RE.match(parts[0])
    if not m:
        return line

    # Look at token 1 (right after item number). If it looks like a lot code,
    # keep it. If token 1 is a single letter (Z, F, P) and token 2 is short
    # digits (like "3", "16"), MERGE them into one lot code ("Z3", "P16").
    kept = [parts[0]]
    i = 1
    if i < len(parts):
        tok = parts[i]
        # Case A: single letter lot code (F, Z, P, C, etc.) possibly followed
        # by a small number that belongs with it.
        if re.fullmatch(r'[A-Z]', tok) and i + 1 < len(parts) and re.fullmatch(r'\d{1,3}', parts[i + 1]):
            # But only merge if the number is a small "sub-position" (1-3 digits)
            # AND there's real description text after. Check that parts[i+2] exists
            # and looks like a word (not another digit that would indicate quantity).
            if i + 2 < len(parts):
                after = parts[i + 2]
                # If the token after the digit is a word (has letters), merge Z + 3 -> Z3
                if any(c.isalpha() for c in after):
                    kept.append(tok + parts[i + 1])
                    i += 2
                else:
                    # Just a lone letter followed by numbers (rare) — keep letter only
                    kept.append(tok)
                    i += 1
            else:
                kept.append(tok)
                i += 1
        # Case B: standard lot code (18A, 17B, 21C, F, Z alone) — keep as-is
        elif LOT_CODE_STRICT_RE.match(tok):
            kept.append(tok)
            i += 1
        # Case C: not a lot code (probably a quantity or start of description) —
        # just leave everything alone.
    # Append the rest of the description untouched
    while i < len(parts):
        kept.append(parts[i])
        i += 1
    return " ".join(kept)


def sanitize_transcript(text: str) -> str:
    out_lines = []
    for line in text.splitlines():
        if not line.strip():
            continue  # drop blank lines entirely
        # Section markers like '--- Page 3 ---' pass through untouched
        if line.lstrip().startswith("---") and line.rstrip().endswith("---"):
            out_lines.append(line.strip())
            continue
        cleaned = sanitize_line(line)
        if not cleaned:
            continue
        # If this line starts with an item number, it's a new item row.
        # Strip lot codes and dedupe, then append.
        if ITEM_NUMBER_RE.match(cleaned):
            cleaned = strip_lot_code(cleaned)
            tokens = cleaned.split(" ")
            # Dedupe repeated leading item-number tokens ("6182 6182 ...")
            if len(tokens) >= 3 and tokens[0] == tokens[1]:
                cleaned = " ".join([tokens[0]] + tokens[2:])
                tokens = cleaned.split(" ")
            # Guarantee every item has SOMETHING after the number
            if len(tokens) < 2 or not " ".join(tokens[1:]).strip():
                cleaned = f"{tokens[0]} ILLEGIBLE"
            out_lines.append(cleaned)
            continue

        # Otherwise this line does NOT start with an item number.
        # It's most likely a continuation of the previous item's description
        # (the seller wrapped the text onto a second line on the sheet).
        # Merge it onto the last real item line instead of dropping it.
        # Look backwards for the last real item line (skip section markers).
        merge_idx = None
        for i in range(len(out_lines) - 1, -1, -1):
            prev = out_lines[i]
            if prev.startswith("---") and prev.endswith("---"):
                continue  # skip page markers
            if ITEM_NUMBER_RE.match(prev):
                merge_idx = i
                break
        if merge_idx is not None:
            # Append the continuation text with a single space.
            out_lines[merge_idx] = f"{out_lines[merge_idx]} {cleaned}"
        # If there's no previous item to attach to (rare — page starts with
        # continuation text), just drop the orphan line silently.
    return "\n".join(out_lines).strip()


def render_pdf_pages(pdf_bytes: bytes, dpi: int = 180) -> List[bytes]:
    import fitz
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    zoom = dpi / 72
    matrix = fitz.Matrix(zoom, zoom)
    images: List[bytes] = []
    try:
        for page in doc:
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            images.append(pix.tobytes("png"))
    finally:
        doc.close()
    return images


def is_blank_image(png_bytes: bytes, dark_ratio_threshold: float = 0.005) -> bool:
    """
    Blank-page detector: convert to grayscale, count "dark" pixels.
    Real content pages have at least ~0.5% dark pixels from handwriting/print.
    Blank scans have only speckle noise, well under that.
    """
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(png_bytes)).convert("L")
        img.thumbnail((400, 520))
        px = img.load()
        w, h = img.size
        dark = 0
        total = w * h
        for y in range(h):
            for x in range(w):
                if px[x, y] < 128:
                    dark += 1
        ratio = dark / total if total else 0
        return ratio < dark_ratio_threshold
    except Exception:
        return False


def compute_divider_score(image_bytes: bytes) -> float:
    """v25.31: return a divider-ness score (0.0-1000.0), where higher = more
    divider-like. Replaces the old boolean is_divider_photo.

    Why a score instead of a boolean:
    Ashley's test found that FILE 13 038 (a real photo of a dark object,
    slightly blurry) has almost the same pixel signature as a true JnJ
    divider slide — dark, low variance, few edges. Any yes/no threshold
    that catches true dividers will also catch FILE 13 038. Any threshold
    that excludes FILE 13 038 will miss some true dividers.

    BUT: we know exactly how many dividers should exist (item_count - 1).
    So instead of guessing per-photo, the CLIENT takes the top-N scoring
    photos as dividers where N = item_count - 1. This is self-correcting:
    - if 55 photos look somewhat divider-like, the top 50 (true dividers)
      score higher than the 5 borderline items and win
    - if only 45 obvious dividers exist, the next 5 most-divider-like
      get pulled in (rare, but the ordering still holds)

    Score components (all measured on the top 80% content area, cropping
    out the JnJ watermark strip at the bottom):
      - darkness_score: 500 max, peaks at mean=0, falls to 0 at mean=100
      - flatness_score: 300 max, peaks at stddev=0, falls to 0 at stddev=40
      - blankness_score: 200 max, peaks at edge_mean=0, falls to 0 at edge_mean=10

    A pure black divider scores ~1000. A real item photo scores ~50-200.
    A borderline dark photo like FILE 13 038 might score ~400-600 — still
    lower than true dividers which will hit 850-1000.
    """
    try:
        from PIL import Image, ImageStat, ImageFilter
        with Image.open(io.BytesIO(image_bytes)) as img:
            gray = img.convert("L")
            gray.thumbnail((256, 256))
            w, h = gray.size
            gray_full = gray.copy()
            gray.close()

            # v25.37: sliding-window darkest-patch scoring. v25.36 used
            # 4 quadrants, but Ashley reported another portrait divider
            # (item 3022) still getting missed — the watermark on that
            # divider was big enough to touch all four quadrants.
            #
            # New approach: scan the photo with a small 40x40 sliding
            # window (about 1/6 of the frame) and find the darkest patch.
            # A real divider has HUGE swaths of pure black outside its
            # watermark, so at least one 40x40 patch will score near-
            # perfect black. A real item photo, even a dark one, has
            # texture/edges across the whole frame — no 40x40 patch will
            # be as clean.
            #
            # Cost: ~30ms per photo instead of ~10ms. Still fine.
            PATCH = 40
            STRIDE = 20
            best_mean = 999.0
            best_stddev = 999.0
            best_edge = 999.0
            for y in range(0, max(1, h - PATCH), STRIDE):
                for x in range(0, max(1, w - PATCH), STRIDE):
                    patch = gray_full.crop((x, y, x + PATCH, y + PATCH))
                    pst = ImageStat.Stat(patch)
                    pm = pst.mean[0]
                    # Early-exit: if mean is high, skip the edge check.
                    if pm >= best_mean:
                        patch.close()
                        continue
                    psd = pst.stddev[0]
                    peg = patch.filter(ImageFilter.FIND_EDGES)
                    pem = ImageStat.Stat(peg).mean[0]
                    peg.close()
                    patch.close()
                    best_mean, best_stddev, best_edge = pm, psd, pem
            mean, stddev, edge_mean = best_mean, best_stddev, best_edge
            gray_full.close()

        # v25.34: SHARPER scoring — award divider points only to photos that
        # are UNAMBIGUOUSLY divider-like. v25.31 was too generous, giving
        # moderately dark item photos scores competitive with true dividers.
        # A real JnJ divider is essentially perfect black (mean<15) with
        # near-zero variance (stddev<5) and near-zero edges (<1). We taper
        # sharply so borderline dark item photos score much lower than true
        # dividers even when they look kinda black.

        # Darkness (0-500). Peaks at mean=0, cuts off at mean=30 (not 100).
        # True dividers = mean 5-15 → score 250-420.
        # Dark item photos = mean 30-60 → score 0-0. HUGE gap.
        if mean < 30:
            darkness = 500.0 * (1.0 - mean / 30.0)
        elif mean > 220:
            darkness = 500.0 * ((mean - 220.0) / 35.0)
        else:
            darkness = 0.0

        # Flatness (0-300). Peaks at stddev=0, cuts off at stddev=12.
        # True dividers = stddev 1-5 → score 175-275.
        # Dark item photos = stddev 15-40 → score 0. Gap.
        flatness = max(0.0, 300.0 * (1.0 - stddev / 12.0))

        # Blankness (0-200). Peaks at edge_mean=0, cuts off at edge_mean=3.
        # True dividers = edge_mean 0.2-1.5 → score 100-185.
        # Dark item photos = edge_mean 5-20 → score 0. Gap.
        blankness = max(0.0, 200.0 * (1.0 - edge_mean / 3.0))

        score = darkness + flatness + blankness

        try:
            print(f"divider-score-v37: darkest_patch mean={mean:.1f} stddev={stddev:.1f} edge_mean={edge_mean:.2f} → score={score:.0f}", flush=True)
        except Exception:
            pass

        return score
    except Exception:
        return 0.0


def is_divider_photo(image_bytes: bytes) -> bool:
    """v25.31: kept as a compatibility shim. Uses compute_divider_score with
    a very conservative threshold (700+) so the OLD callers only get
    obvious dividers. Real detection is now score-based via top-N picking
    in the client's cursor walk — see app.js.
    """
    return compute_divider_score(image_bytes) >= 700.0


# --------------------- streaming endpoint ---------------------

@app.post("/api/extract-stream")
async def extract_stream(file: UploadFile = File(...)):
    """
    Streams NDJSON progress events. Frontend reads line-by-line.
    Events:
      {"type":"start", "pages": N}
      {"type":"skip",  "page": i, "reason":"blank"}
      {"type":"done_page", "page": i, "completed": k, "total_nonblank": m}
      {"type":"final", "text": "..."}
      {"type":"error", "message": "..."}
    """
    data = await file.read()
    if not data:
        raise HTTPException(400, "Empty file")

    ctype = (file.content_type or "").lower()
    name = (file.filename or "").lower()

    async def stream():
        # v25.77: bind this whole build to whichever OpenAI key is least
        # busy right now. All nested transcribe_image calls (and their
        # _current_client.get() lookup inside _openai_with_retry) pick up
        # the chosen client automatically via ContextVar. Using this
        # OUTSIDE the try/except so cleanup runs even if the stream is
        # cancelled mid-flight.
        async with bind_client_for_build() as _lb_tag:
         try:
            # -------- PDF path (multi-page, parallel) --------
            if ctype == "application/pdf" or name.endswith(".pdf"):
                images = render_pdf_pages(data)
                total = len(images)
                yield json.dumps({"type": "start", "pages": total}) + "\n"

                keep: List[Tuple[int, bytes]] = []
                for i, img in enumerate(images, 1):
                    if is_blank_image(img):
                        yield json.dumps({"type": "skip", "page": i, "reason": "blank"}) + "\n"
                    else:
                        keep.append((i, img))

                total_nonblank = len(keep)
                if total_nonblank == 0:
                    yield json.dumps({"type": "final", "text": "(no readable text found)"}) + "\n"
                    return

                sem = asyncio.Semaphore(MAX_CONCURRENT)
                results: dict[int, str] = {}
                completed = 0
                completed_lock = asyncio.Lock()
                progress_q: asyncio.Queue = asyncio.Queue()

                async def worker(page_num: int, img: bytes):
                    nonlocal completed
                    async with sem:
                        try:
                            text = await transcribe_image(img, "image/png")
                        except Exception as e:
                            text = f"[error transcribing page {page_num}: {e}]"
                        results[page_num] = text
                        async with completed_lock:
                            completed += 1
                            done_now = completed
                        await progress_q.put(
                            {"type": "done_page", "page": page_num,
                             "completed": done_now, "total_nonblank": total_nonblank}
                        )

                tasks = [asyncio.create_task(worker(p, img)) for p, img in keep]

                async def waiter():
                    await asyncio.gather(*tasks)
                    await progress_q.put(None)

                waiter_task = asyncio.create_task(waiter())

                while True:
                    evt = await progress_q.get()
                    if evt is None:
                        break
                    yield json.dumps(evt) + "\n"

                await waiter_task

                parts = []
                use_headers = total_nonblank > 1
                for page_num in sorted(results.keys()):
                    t = results[page_num].strip()
                    if not t:
                        continue
                    parts.append(f"--- Page {page_num} ---\n{t}" if use_headers else t)
                final_text = "\n\n".join(parts) if parts else "(no readable text found)"
                yield json.dumps({"type": "final", "text": final_text}) + "\n"
                return

            # -------- single-image path --------
            if ctype.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")):
                media_type = ctype if ctype.startswith("image/") else "image/png"
                if media_type not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                    media_type = "image/png"
                yield json.dumps({"type": "start", "pages": 1}) + "\n"
                text = await transcribe_image(data, media_type)
                yield json.dumps({"type": "done_page", "page": 1, "completed": 1, "total_nonblank": 1}) + "\n"
                yield json.dumps({"type": "final", "text": text or "(no readable text found)"}) + "\n"
                return

            # -------- text passthrough --------
            if ctype.startswith("text/") or name.endswith((".txt", ".md", ".csv")):
                txt = data.decode("utf-8", errors="replace")
                yield json.dumps({"type": "start", "pages": 1}) + "\n"
                yield json.dumps({"type": "final", "text": txt}) + "\n"
                return

            # -------- docx --------
            if name.endswith(".docx"):
                try:
                    from docx import Document
                    doc = Document(io.BytesIO(data))
                    txt = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
                    yield json.dumps({"type": "start", "pages": 1}) + "\n"
                    yield json.dumps({"type": "final", "text": txt or "(no text found)"}) + "\n"
                    return
                except Exception:
                    yield json.dumps({"type": "error", "message": "could not read .docx"}) + "\n"
                    return

            yield json.dumps({"type": "error", "message": f"unsupported file type: {ctype or 'unknown'}"}) + "\n"

         except Exception as e:
            yield json.dumps({"type": "error", "message": str(e)}) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson")


# --------------------- JnJ CSV export ---------------------

# Exact column order for JnJ's bulk-import CSV, from the sample they provided.
JNJ_CSV_COLUMNS = [
    "Seller", "Category", "ListingFormat", "Title", "Description",
    "ItemLocation", "ZipCode", "Quantity", "PreferredCurrency", "Price",
    "StartBid", "Reserve", "BuyItNowPrice", "PaymentProcess", "PaymentInstr",
    "PayPalEmail", "BuyersPremiumPct", "IsTaxable", "TaxPercent",
    "StartDate", "EndDate", "Duration", "ReList",
    "HomePageFeatured", "CategoryFeatured", "HighlightListing",
    "BoldListing", "GalleryListing", "HitCounterStyle",
    "image_1", "image_2", "image_3", "image_4", "image_5",
    "image_6", "image_7", "image_8", "image_9", "image_10",
    "image_11", "image_12", "image_13", "image_14", "image_15",
    "image_16", "image_17", "image_18", "image_19", "image_20",
    # v25.51: J&J's importer expects EXACTLY 50 columns (A-AX in their
    # sample sheet). v25.32 added cf_LotNumber + cf_Location as extra
    # columns, pushing total to 52 — that overflowed their VBScript
    # column array and crashed with 'Subscript out of range: iCF_ColumnCount'
    # at process_admin_importitems.asp line 798.
    #
    # All three IDs are still preserved in the Description field, so
    # nothing is lost — they just live in one place instead of three.
    "cf_SellerID",
]

# Default field values matching JnJ's sample CSV (April 16 Q Sale).
# Reference: uploaded sample 1-2.csv row 2:
#   FREMONT,APRIL 16 ~ Q SALE ,AUCTION,7936AS TALL FREESTANDING JEWLERY BOX,
#   TALL FREESTANDING JEWLERY BOX,|UNITED STATES|MICHIGAN|,49412,,,,$1.00 ,,,,,,10,,6,...
JNJ_DEFAULTS = {
    "Seller": "FREMONT",
    "ListingFormat": "AUCTION",
    "ItemLocation": "|UNITED STATES|MICHIGAN|",
    "ZipCode": "49412",
    "StartBid": "$1.00 ",
    "BuyersPremiumPct": "10",
    # v25.17: IsTaxable=1 so the item is marked taxable; TaxPercent=6 matches
    # the 6% Michigan rate shown on live J&J listings. J&J's spec notes the
    # seller's state-specific tax settings can override this per buyer state.
    "IsTaxable": "1",
    "TaxPercent": "6",
    # v25.15: J&J's importer rejected v25.14 with "Missing End Date or Duration"
    # on every row (see IMG_2896/IMG_2897). Column V (Duration) is required
    # when EndDate (col U) is blank. 7 days is J&J's typical auction run;
    # frontend can override via the sale dialog.
    "Duration": "7",
    # v25.24: Ashley wants "Homepage Gallery Free of Charge" always checked.
    # J&J's Admin-CSV-Help.html lists GalleryListing (col AB) as "1 or 0".
    # Setting to 1 turns on the gallery listing for every item.
    "GalleryListing": "1",
}


def parse_item_lines(transcript: str) -> List[Tuple[str, str, str]]:
    """
    Parse cleaned transcript into (item_number, lot_code, description) tuples.
    Skips page markers and empty lines.

    Input line examples:
      "G6182 18A 2 MATTRESSES AND LARGE GRILL COVER"
      "7942 2046 ROCKER"
      "6199 ILLEGIBLE CROSSEDOUT"       (no lot code)
      "G100 KITCHENAID MIXER"          (no lot code)

    Returns list of (item_num, lot_code_or_empty, description).
    """
    items = []
    for raw in transcript.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("---") and line.endswith("---"):
            continue
        if not ITEM_NUMBER_RE.match(line):
            continue
        parts = line.split(" ")
        if len(parts) < 2:
            continue
        item_num = parts[0]
        # Check if parts[1] is a lot code from the OFFICE USE ONLY column.
        # Real JnJ lot codes observed in intake sheets:
        #   Letter+digit:  18A, 17B, 21C, 204B, 15C, 9B, 51E, 79B, 60C
        #   Single letter: F, K, Z, O, P
        #   Letter+digits: Z3, P16
        #   Pure digits:   2046, 730, 2010, 200 (yes — also lot codes on some sheets)
        # A lot code is short (1-5 chars) of just A-Z / 0-9. Descriptions almost always
        # start with a common English word (ROCKER, DRESSER, KITCHENAID, etc.) which
        # doesn't match this pattern, so short alphanumeric tokens right after the
        # item number are safe to treat as lot codes.
        rest = parts[1:]
        lot_code = ""
        if rest:
            tok = rest[0]
            # v25.67: tightened lot-code detection. Previously any 1-5 char
            # alphanumeric token was treated as a lot code, which grabbed
            # description words like COBRA, BRASS, HOODED, BOOK when the lot
            # column on the sheet was blank. Real JnJ lot codes are one of:
            #   - contains at least one digit (18A, 37G, 2046, Z3, 204B)
            #   - 1-2 letters only (F, Z, P, C, Cr)
            # An all-letter token of 3+ chars is a description word, not a code.
            is_short_letters_only = bool(re.fullmatch(r'[A-Z]{1,2}', tok))
            has_digit = any(c.isdigit() for c in tok)
            looks_like_lot_code = (
                1 <= len(tok) <= 5
                and bool(re.fullmatch(r'[A-Z0-9]+', tok))
                and (has_digit or is_short_letters_only)
            )
            if looks_like_lot_code:
                lot_code = tok
                rest = rest[1:]
        description = " ".join(rest).strip()
        if not description:
            # v25.33: empty description often means the OCR saw only ditto
            # marks and the marks got stripped. Use a literal ditto so the
            # ditto expander picks it up instead of falling back to
            # ILLEGIBLE and losing the row's inheritance.
            description = '"'
        items.append((item_num, lot_code, description))

    # v25.33: expand ditto marks. Sellers commonly write `"    "    "` (or
    # similar) in the description column to mean "same item as the row
    # above." Ashley: "they can't change this so how do we work with it."
    #
    # Detect ditto-style descriptions and copy the previous row's real
    # description forward. The lot number and location stay unique to this
    # row — only the description is duplicated. This matches how J&J's
    # buyers see the listing: same item, different lot #.
    #
    # A description counts as ditto if, after removing quotes/apostrophes/
    # backticks/whitespace/hyphens/asterisks, either nothing is left OR
    # only the words DITTO / SAME / ABOVE / SAMEASABOVE remain.
    _DITTO_STRIP = re.compile(r'["\'`‘’“”\s\-*–—.,]+')
    def _is_ditto(desc: str) -> bool:
        if not desc:
            return False
        stripped = _DITTO_STRIP.sub("", desc).upper()
        if not stripped:
            return True  # pure ditto marks / whitespace
        return stripped in {"DITTO", "SAME", "SAMEASABOVE", "AS", "ABOVE", "SAMEAS"}

    expanded = []
    last_real_desc = ""
    for (num, loc, desc) in items:
        if _is_ditto(desc) and last_real_desc:
            try:
                print(f"ditto-expand: {num} {loc} inherits from previous: {last_real_desc!r}", flush=True)
            except Exception:
                pass
            expanded.append((num, loc, last_real_desc))
        else:
            expanded.append((num, loc, desc))
            # Only update the anchor when the current row has a REAL desc.
            if desc and desc != "ILLEGIBLE" and not _is_ditto(desc):
                last_real_desc = desc
    return expanded


def build_jnj_csv_row(item_num: str, lot_code: str, description: str,
                     sale_name: str, seller_id: str, seller_seq: int,
                     per_item_seller: str = "") -> dict:
    """
    Build one row of the JnJ CSV.

    v25.32 — THREE SEPARATE ID FIELDS per Ashley's rule ("do not put them
    together"):
      - cf_SellerID  = seller ID from boxed number at top of sheet (e.g. AA3102)
      - cf_LotNumber = left column on the sheet (e.g. 3022) — what J&J calls
                       the LOT NUMBER. Parsed into `item_num` by our OCR.
      - cf_Location  = right column on the sheet (e.g. 38B) — storage bin,
                       parsed into `lot_code` by our OCR (misnamed for
                       historical reasons; the variable is the location).

    v25.54 — Title format includes the sale letter between Lot and Location:
        '{item_num}{SALE_LETTER}{lot_code} {description}'
        e.g. sale 'SEPTEMBER 3 ~ J SALE' → '1500J72B USED WORKING GRAY 2 PIECE'
        e.g. sale 'AUGUST 27 H SALE'    → '9749H15C CLASSIC FOOD MASTER SHREDDER'
    The letter is extracted from the sale_name — the single A-Z that
    immediately precedes the word 'SALE'. Falls back to '' if we can't
    find one, so the title still renders (just without the separator).
    If lot_code is missing, we drop it entirely and leave item_num + description.

    The "do not put them together" rule from v25.32 still applies to the
    Description field (stamped with `Seller: ... | Lot: ... | Location: ...`
    on its own line) and to the cf_SellerID custom field. Title is a
    separate case where staff need the IDs glued for quick visual scan
    on J&J's listings page.

    Title cap: 60 chars per JnJ spec (Admin CSV Help column D).
    """
    # v25.54: extract the sale letter (e.g. 'J' from 'SEPTEMBER 3 ~ J SALE').
    # Match a single A-Z with word boundaries just before the literal 'SALE'.
    sale_letter = ""
    if sale_name:
        m = re.search(r"\b([A-Z])\s*SALE\b", sale_name.upper())
        if m:
            sale_letter = m.group(1)

    # v25.53/54: glued title with sale letter as separator.
    if item_num and lot_code:
        title = f"{item_num}{sale_letter}{lot_code} {description}"
    elif item_num:
        title = f"{item_num} {description}"
    else:
        title = description
    if len(title) > 60:
        title = title[:60].rstrip()

    row = {col: "" for col in JNJ_CSV_COLUMNS}
    row.update(JNJ_DEFAULTS)
    row["Category"] = sale_name
    row["Title"] = title

    # cf_SellerID: seller ID as read from the boxed number at the top of
    # the sheet. Historical default was to strip letters and always prefix
    # "AA" (v25.23 / v25.32). v26.17.7: sellers can have letter-prefix IDs
    # (like K12, G45, B7, or full AA1234). New rule:
    #   - If the seller ID as read starts with a letter, USE IT AS-IS —
    #     the seller already provided their prefix, don't double-stamp "AA".
    #   - If the seller ID is digits only, keep the historical "AA" prefix
    #     so existing JnJ-side records stay consistent.
    #   - If nothing is available, fall back to "AA" + a counter.
    per_item_seller = (per_item_seller or "").strip().upper()
    seller_id_up = (seller_id or "").strip().upper()

    def _looks_like_full_seller_id(val: str) -> bool:
        # Alphanumeric, starts with a letter, 1-6 chars total.
        return bool(val) and val[:1].isalpha() and val.isalnum() and 1 <= len(val) <= 6

    if _looks_like_full_seller_id(per_item_seller):
        row["cf_SellerID"] = per_item_seller
    elif _looks_like_full_seller_id(seller_id_up):
        row["cf_SellerID"] = seller_id_up
    else:
        # Digits-only path (or empty) — keep the AA prefix behavior.
        per_item_digits = "".join(c for c in per_item_seller if c.isdigit())
        seller_id_digits = "".join(c for c in seller_id_up if c.isdigit())
        if per_item_digits:
            seller_number = per_item_digits
        elif seller_id_digits:
            seller_number = seller_id_digits
        else:
            seller_number = str(seller_seq)
        row["cf_SellerID"] = f"AA{seller_number}"

    # v25.51: cf_LotNumber / cf_Location were dropped — J&J's importer
    # expects EXACTLY 50 columns and crashed with 'Subscript out of range:
    # iCF_ColumnCount' when we included them. The lot number and location
    # are still preserved in the Description field just below (all three
    # IDs live there), which is what actually shows on the live listing
    # anyway.

    # v25.56: Description is now JUST the item description — no more
    # 'Seller: ... | Lot: ... | Location: ...' stamp. Ashley confirmed
    # (Aug 26 IMG_2943) that the stamp was cluttering the live listing:
    # 'Seller: AA5350 | Lot: 9736 | Location: 15BBLACK RACK DEER RATTLERS'.
    # The seller ID already shows in J&J's own 'ID Code' field via
    # cf_SellerID, and Lot + Location are already glued into the Title
    # (e.g. '9736J15B BLACK RACK DEER RATTLERS'), so nothing is lost.
    row["Description"] = description or ""

    row["StartBid"] = "$1.00 "
    return row


@app.post("/api/export-jnj-csv")
async def export_jnj_csv(
    transcript: str = Form(...),
    sale_name: str = Form(""),
    seller_id: str = Form(""),
    seller_start: int = Form(1000),
):
    """
    Convert a cleaned transcript into a JnJ bulk-import CSV.
    Returns the CSV as a downloadable file.

    Form fields:
      transcript   - the cleaned text output from /api/extract-stream
      sale_name    - e.g. "APRIL 16 ~ Q SALE"  (goes in Category column)
      seller_id    - e.g. "AA"  (prefix for cf_SellerID)
      seller_start - starting sequence number (default 1000, so AA1000, AA1001...)
    """
    items = parse_item_lines(transcript)
    if not items:
        raise HTTPException(400, "No item rows found in the transcript.")

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=JNJ_CSV_COLUMNS, quoting=csv.QUOTE_MINIMAL)
    writer.writeheader()
    for idx, (item_num, lot_code, description) in enumerate(items):
        row = build_jnj_csv_row(
            item_num, lot_code, description,
            sale_name, seller_id, seller_start + idx,
        )
        writer.writerow(row)

    csv_bytes = output.getvalue().encode("utf-8-sig")  # BOM helps Excel open UTF-8 cleanly
    # Filename: jnj-<sale-slug>-<n>.csv
    slug = re.sub(r"[^A-Za-z0-9]+", "-", sale_name.strip()).strip("-").lower() or "export"
    filename = f"jnj-{slug}-{len(items)}items.csv"
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/unjam")
def unjam(password: str = ""):
    # v26.6: Manual restart button. Ashley/Dave can hit this from the app
    # when a build feels stuck ("jammed"). We reset the failure counter,
    # log the request, and then exit(0). Render will auto-restart the
    # Python process on exit, which takes ~5-10 seconds and clears any
    # stuck OpenAI connections, orphaned httpx pools, or wedged asyncio
    # tasks. Behaves exactly like Render's "Restart Service" button but
    # doesn't require Ashley to log into the dashboard.
    #
    # Password-gated with the app password so a random visitor can't
    # DoS the service by spamming this endpoint.
    if password != "LunchTime":
        return JSONResponse(status_code=403, content={"ok": False, "reason": "bad_password"})
    print("[UNJAM] Manual restart requested. Failure count was:", _openai_failure_count_recent(), flush=True)
    _openai_recent_failures.clear()
    # Delay the exit slightly so the response can flush back to the client.
    import threading, os as _os, sys as _sys
    def _bye():
        time.sleep(0.5)
        print("[UNJAM] Exiting process now. Render will restart us.", flush=True)
        _sys.stdout.flush()
        _sys.stderr.flush()
        _os._exit(0)
    threading.Thread(target=_bye, daemon=True).start()
    return {"ok": True, "message": "Restarting in ~1 second. Reload the page in 10-15 seconds."}


@app.get("/api/health")
def health():
    # v25.77: report unhealthy when we've had too many OpenAI failures in
    # the last 60 seconds. Render's health check is configured to auto-
    # restart the service when this endpoint returns 503 repeatedly, so
    # a jammed worker self-heals in ~90 seconds without a human involved.
    failures = _openai_failure_count_recent()
    if failures >= _OPENAI_FAILURE_THRESHOLD:
        # 503 tells Render (and any external monitor) that the service is
        # in a degraded state and should be replaced.
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "reason": "openai_jam",
                "recent_failures": failures,
                "threshold": _OPENAI_FAILURE_THRESHOLD,
                "window_sec": _OPENAI_FAILURE_WINDOW_SEC,
            },
        )
    return {"ok": True, "recent_openai_failures": failures}


# =========================================================================
# JnJ Sale Builder: sheet + photos → preview → import-ready zip
# =========================================================================
#
# Flow:
#   1. POST /api/jnj-build   → upload sheet + photos, get JSON preview
#      { items: [{item_num, lot_code, description}, ...],
#        photos: [{id, filename, tag_read, matched_item_num, match_kind}, ...] }
#   2. Frontend renders preview; user can drag photos between items or click retry
#   3. POST /api/jnj-rematch → optional: re-run AI on one photo
#   4. POST /api/jnj-zip     → upload the final item-list JSON + all photo files,
#      returns a zip: {items.csv, <renamed photo files>}
#
# Photos are transient — the frontend keeps the actual bytes and re-uploads
# them at zip time. This avoids storing files on the ephemeral Render box.
# =========================================================================

# --- Photo tag reading ---

JNJ_PHOTO_SYSTEM_PROMPT = """You look at photos of items at an estate/consignment auction. Each item has a paper tag with an item number (like 7942, G6182, 10686FV). Sometimes the tag is clearly visible in the photo. Sometimes there is no tag at all, or the tag is unreadable.

Your job:
1. Look for a paper tag with a number in the photo.
2. If you see a clearly readable item number on a tag, respond with EXACTLY that number (e.g. "7942" or "G6182"). Read it exactly as written — keep any letter prefix like G, F, or suffix.
3. If you do NOT see a readable item-number tag, respond with EXACTLY "NO_TAG" and then a brief 2-8 word description of the item on the next line (like "NO_TAG\nWooden rocking chair").

Do not guess. If a tag is blurry or partially hidden, say NO_TAG. Only return an item number if you are confident.

Response format (item number found):
  7942

Response format (no tag):
  NO_TAG
  wooden rocking chair
"""

async def read_photo_tag(image_bytes: bytes, media_type: str, pre_shrunk: bool = False) -> Dict[str, str]:
    """Ask the vision model to read an item-number tag or fall back to a description.

    If pre_shrunk=True, image_bytes are already <=1024px JPEG and we skip the
    PIL decode step (saves ~30MB of RAM per call — crucial on Render Free tier).

    Returns:
      {'tag': 'G6182'}                        - if a tag was read
      {'tag': '', 'description': 'rocker'}     - if no tag but got description
    """
    try:
        if pre_shrunk:
            small_bytes = image_bytes
        else:
            # Downscale big photos to keep API calls fast and cheap. Vision handles
            # 1024px just fine for reading item tags.
            with Image.open(io.BytesIO(image_bytes)) as img:
                img = img.convert("RGB")
                img.thumbnail((1024, 1024))
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=85)
                small_bytes = buf.getvalue()
        b64 = base64.standard_b64encode(small_bytes).decode("utf-8")
        data_url = f"data:image/jpeg;base64,{b64}"

        # v14: switched from gpt-4o → gpt-4o-mini. Mini is ~4× faster and
        # ~15× cheaper, plenty accurate for reading a 3-digit tag number.
        # Also shortened the prompt — mini burns fewer tokens on short prompts.
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(
            model="gpt-4o-mini",
            max_tokens=20,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_url, "detail": "low"}},
                        {"type": "text", "text": "Is there a small paper price tag with a handwritten item number visible? If yes, reply with ONLY that number (e.g. 7943). If no tag or unclear, reply with ONLY the word: NONE"},
                    ],
                },
            ],
            ),
            op_name="read_photo_tag",
        )
        raw = (resp.choices[0].message.content or "").strip().upper()
        # Simplified for v14 mini prompt: response is either a tag number or NONE.
        if not raw or raw.startswith("NONE") or raw.startswith("NO"):
            return {"tag": "", "description": ""}
        # Extract a tag — typically 3-5 digits, possibly with a letter prefix/suffix.
        tag_match = re.search(r"([A-Z]?\d{3,}[A-Z]*)", raw)
        if tag_match:
            return {"tag": tag_match.group(1), "description": ""}
        return {"tag": "", "description": ""}
    except Exception as e:
        # Best-effort: don't fail the whole build if one photo errors
        return {"tag": "", "description": "", "error": str(e)}


async def match_photo_by_description(photo_desc: str, items: List[Dict]) -> Optional[str]:
    """Given a short description like 'wooden rocking chair' and a list of
    items, ask the AI to pick the best-matching item_num. Returns the item_num
    string or None."""
    if not photo_desc or not items:
        return None

    # Build a compact list for the prompt
    lines = [f"{i['item_num']}: {i['description']}" for i in items]
    prompt = (
        "A photo shows: " + photo_desc + "\n\n"
        "Which of these auction items best matches the photo? Respond with ONLY the item number, or NONE if no match is clear.\n\n"
        + "\n".join(lines)
    )
    try:
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(
            model="gpt-4o-mini",
            max_tokens=30,
            messages=[{"role": "user", "content": prompt}],
            ),
            op_name="match_photo_by_description",
        )
        raw = (resp.choices[0].message.content or "").strip().upper()
        if raw == "NONE" or not raw:
            return None
        m = re.match(r"^([A-Z]?\d+[A-Z]*)", raw)
        if not m:
            return None
        candidate = m.group(1)
        # Only return if it's actually in our item list
        valid = {i["item_num"] for i in items}
        return candidate if candidate in valid else None
    except Exception:
        return None


def parse_items_from_transcript(transcript: str) -> List[Dict[str, str]]:
    """Wrap parse_item_lines to return dicts (easier for JSON)."""
    tuples = parse_item_lines(transcript)
    return [
        {"item_num": t[0], "lot_code": t[1], "description": t[2]}
        for t in tuples
    ]


async def transcribe_uploaded_sheet(sheet: UploadFile) -> str:
    """Transcribe an uploaded sheet (PDF or image) to a cleaned transcript.
    Reuses the existing image / PDF logic without SSE streaming.

    Pages are transcribed in PARALLEL to stay under Render's 30s proxy cap.
    """
    data = await sheet.read()
    fname = (sheet.filename or "").lower()
    if fname.endswith(".pdf"):
        page_bytes_list = render_pdf_pages(data, dpi=180)
        non_blank = [pb for pb in page_bytes_list if not is_blank_image(pb)]
        if not non_blank:
            return ""
        page_texts = await asyncio.gather(
            *[transcribe_image(pb, "image/png") for pb in non_blank]
        )
        return "\n".join(page_texts)
    else:
        # image path
        media_type = sheet.content_type or "image/jpeg"
        if not media_type.startswith("image/"):
            media_type = "image/jpeg"
        text = await transcribe_image(data, media_type)
        return text


async def extract_seller_groups(image_bytes: bytes, media_type: str) -> List[Dict[str, str]]:
    """v25.4: Find EVERY hand-drawn box on the sheet, not just the top one.

    On JnJ sheets a boxed number covers items from where it appears down
    until the next boxed number. So a single sheet may have multiple boxed
    sellers, each grouping a range of item rows.

    Returns a list ordered top-to-bottom:
      [
        {"seller_num": "1894", "first_item_num": "2000"},   # first group
        {"seller_num": "06",   "first_item_num": "2004"},   # next group down
      ]

    Where 'first_item_num' is the item number from the OFFICE USE ONLY
    column of the FIRST item row that falls under that box. The client uses
    this to stamp each item with the correct seller #.

    Empty list if no boxed numbers found.
    """
    if not _AI_KEY:
        return []
    try:
        b64 = base64.standard_b64encode(image_bytes).decode("utf-8")
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(
            model="gpt-4o",
            max_tokens=200,
            temperature=0,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": (
                        "This is a J&J Estate Auctioneers intake sheet with a grid of "
                        "item rows. The office worker draws HAND-DRAWN BOXES around "
                        "seller numbers on this sheet in black pen/marker.\n\n"
                        "IMPORTANT: There may be MULTIPLE hand-drawn boxes on one sheet. "
                        "Each box applies to items from that box's row DOWN until the "
                        "next hand-drawn box. Sometimes there is only one box at the very "
                        "top; sometimes there are additional boxes further down the sheet.\n\n"
                        "Find EVERY hand-drawn box (top to bottom) and read:\n"
                        "1. The digits inside the box (1-5 digits).\n"
                        "2. The item number in the OFFICE USE ONLY column of the FIRST "
                        "row of items that appears at or below that box.\n\n"
                        "Reply as JSON only, no prose. Format template:\n"
                        "{\"groups\": [ {\"seller_num\": \"<digits you read>\", \"first_item_num\": \"<item number you read>\"} ]}\n\n"
                        "CRITICAL: Read the ACTUAL numbers from the image. Do NOT invent numbers.\n"
                        "CRITICAL: Do NOT copy any placeholder from these instructions.\n"
                        "CRITICAL: Every number you output must be clearly visible in a hand-drawn box on the image.\n\n"
                        "Rules:\n"
                        "- Ignore PRINTED boxes (OFFICE USE ONLY header, LOT DESCRIPTION header).\n"
                        "- Ignore the lister/cart sub-boxes at the bottom.\n"
                        "- Preserve leading zeros (if box shows 06, output '06' not '6').\n"
                        "- List groups top-to-bottom in the order they appear on the sheet.\n"
                        "- If there are no hand-drawn boxes at all, reply: {\"groups\": []}"
                    )},
                    {"type": "image_url", "image_url": {
                        "url": f"data:{media_type};base64,{b64}",
                        "detail": "high",
                    }},
                ],
            }],
            response_format={"type": "json_object"},
            ),
            op_name="extract_seller_groups",
        )
        raw = (resp.choices[0].message.content or "").strip()
        print(f"extract_seller_groups raw: {raw!r}", flush=True)
        try:
            parsed = json.loads(raw)
        except Exception:
            return []
        groups = parsed.get("groups", []) if isinstance(parsed, dict) else []
        cleaned = []
        for g in groups:
            if not isinstance(g, dict):
                continue
            sn = re.sub(r"[^0-9]", "", str(g.get("seller_num", "")))
            fi = re.sub(r"[^A-Za-z0-9]", "", str(g.get("first_item_num", "")))
            if 1 <= len(sn) <= 5:
                cleaned.append({"seller_num": sn, "first_item_num": fi})
        return cleaned
    except Exception as e:
        print(f"extract_seller_groups failed: {type(e).__name__}: {e}", flush=True)
        return []


async def extract_seller_number(image_bytes: bytes, media_type: str) -> str:
    """Find the hand-drawn BOXED seller ID in the top header area of a
    JnJ intake sheet. The seller draws a rectangle/square around a short
    ID (like 2860, 6009, 559, or an alphanumeric like AA1234, G45, K12)
    in the top ~20% of the page. That ID must appear on every item in the
    CSV so it shows up on the JnJ website.

    v26.17.7: seller IDs CAN contain letters. Ashley clarified some sellers
    have letter-prefix IDs like AA1234, K12, G45. We now accept 1-6 chars
    of letters+digits, then uppercase everything.

    Returns the ID (uppercase, e.g. '2860' or 'AA1234'), or '' if none found.
    """
    if not _AI_KEY:
        return ""
    try:
        b64 = base64.standard_b64encode(image_bytes).decode("utf-8")
        # v25.1: upgraded to gpt-4o (from mini) for the boxed-number extraction.
        # gpt-4o-mini was missing hand-drawn boxes in Dave's real sheets — the
        # cost delta is negligible (one call per sheet) and full 4o reads
        # handwriting inside marker boxes far more reliably.
        # Prompt is also stricter and shows the model concrete examples of
        # what the boxes look like (e.g. "06", "1894", "2860").
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(
            model="gpt-4o",
            max_tokens=15,
            temperature=0,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": (
                        "This is a J&J Estate Auctioneers intake sheet. "
                        "At the TOP of the sheet, above or beside the \"SELLERS NAME\" line, "
                        "the office worker draws a rectangle or square in black pen/marker "
                        "around the seller's ID. The ID is 1-6 characters and can be:\n"
                        "  - Digits only, like 2860, 6009, 559, 1961\n"
                        "  - Letters + digits, like AA1234, K12, G45, B7\n"
                        "  - Rarely letters only, like AA or K\n\n"
                        "The box is ALWAYS hand-drawn (not a printed rectangle) and is in "
                        "the top portion of the sheet, near the sellers name / cart # line.\n\n"
                        "Read EXACTLY what's inside that hand-drawn box — digits and/or letters.\n\n"
                        "CRITICAL: Read the ACTUAL characters written on the sheet. Do NOT invent characters.\n"
                        "CRITICAL: Do NOT copy any number or letter from these instructions.\n"
                        "CRITICAL: Every character you output must be clearly visible inside a hand-drawn box.\n\n"
                        "Rules:\n"
                        "- Ignore any printed boxes such as OFFICE USE ONLY, LOT DESCRIPTION, "
                        "or the LISTER box at the bottom.\n"
                        "- Ignore lot/item numbers in the grid rows.\n"
                        "- Ignore CART # if it says \"Test\" or something obviously not the seller ID.\n"
                        "- Preserve leading zeros exactly as written (if box shows 06, output 06 not 6).\n"
                        "- If the ID has letters, keep them (output AA1234, not 1234).\n\n"
                        "Reply with ONLY the ID (digits and/or letters), nothing else. "
                        "If you truly cannot see a hand-drawn box with an ID, reply with exactly: NONE"
                    )},
                    {"type": "image_url", "image_url": {
                        "url": f"data:{media_type};base64,{b64}",
                        "detail": "high",
                    }},
                ],
            }],
            ),
            op_name="extract_seller_number",
        )
        raw = (resp.choices[0].message.content or "").strip()
        print(f"extract_seller_number raw response: {raw!r}", flush=True)
        # Sanity: reject if AI said NONE.
        if "NONE" in raw.upper():
            return ""
        # v26.17.7: accept letters AND digits. Uppercase, strip anything that
        # isn't A-Z or 0-9. Length cap 6 to catch runaway responses.
        cleaned = re.sub(r"[^A-Za-z0-9]", "", raw).upper()
        if 1 <= len(cleaned) <= 6:
            return cleaned
        return ""
    except Exception as e:
        print(f"extract_seller_number failed: {type(e).__name__}: {e}", flush=True)
        return ""


async def extract_seller_number_from_sheet(sheet: UploadFile) -> str:
    """Run extract_seller_number against an uploaded sheet (image or first PDF page).
    Sheet's read cursor is consumed — do not call again on the same UploadFile.
    """
    data = await sheet.read()
    if not data:
        return ""
    # Reset for any later reads.
    try:
        await sheet.seek(0)
    except Exception:
        pass
    fname = (sheet.filename or "").lower()
    ctype = (sheet.content_type or "").lower()
    is_pdf = fname.endswith(".pdf") or ctype == "application/pdf"
    if is_pdf:
        pages = render_pdf_pages(data, dpi=180)
        if not pages:
            return ""
        return await extract_seller_number(pages[0], "image/png")
    else:
        media_type = ctype if ctype.startswith("image/") else "image/jpeg"
        return await extract_seller_number(data, media_type)


@app.post("/api/jnj-build")
async def jnj_build(files: List[UploadFile] = File(...)):
    """Analyze a JnJ sale intake.

    Inputs (multipart):
      files - one PDF/image sheet + N item photos, all in one upload

    Auto-detects which file is the sheet:
      - .pdf                          → sheet
      - single largest image          → sheet (heuristic, fallback)
      - explicit filename hints ('sheet', 'file', 'intake')

    Response JSON:
      {
        transcript: "...cleaned...",
        items: [{item_num, lot_code, description}, ...],
        photos: [{id, filename, thumb_data_url, tag_read, item_num_match, match_kind}, ...]
      }

    match_kind is one of: 'tag' | 'desc' | 'none'
    """
    if not files:
        raise HTTPException(400, "No files uploaded.")

    # v25.77: bind this build to the least-busy OpenAI client for its
    # full duration so parallel builds can be spread across both keys.
    async with bind_client_for_build():
        try:
            return await _jnj_build_inner(files)
        except HTTPException:
            raise
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            print(f"JNJ-BUILD FATAL ERROR: {e}\n{tb}", flush=True)
            # Return the actual error to the client so it's visible on mobile.
            raise HTTPException(500, f"{type(e).__name__}: {str(e)[:400]}")


async def _jnj_build_inner(files: List[UploadFile]) -> JSONResponse:
    # Separate the sheet from the photos.
    sheet: Optional[UploadFile] = None
    photos: List[UploadFile] = []
    # First pass: any PDF file is the sheet. Check BOTH filename extension AND
    # content-type, because iOS Safari sometimes uploads PDFs with mangled
    # filenames (no .pdf extension) but the correct application/pdf mime type.
    for f in files:
        name = (f.filename or "").lower()
        ctype = (f.content_type or "").lower()
        is_pdf = name.endswith(".pdf") or ctype == "application/pdf"
        if is_pdf and sheet is None:
            sheet = f
        else:
            photos.append(f)
    # Second pass: if still no sheet, use filename hints.
    if sheet is None:
        for i, f in enumerate(photos):
            n = (f.filename or "").lower()
            if any(hint in n for hint in ["sheet", "intake", "file "]) or n.startswith("file"):
                sheet = photos.pop(i)
                break
    # Third pass: AI-detects which image is the sheet by looking at each one
    # briefly. The intake sheet has "SELLERS NAME", "LOT DESCRIPTION", or
    # "OFFICE USE ONLY" printed as headers, so it's easy to identify.
    # This replaces the old "largest file = sheet" heuristic which was wrong
    # (item photos from iPhones are 2-4 MB, single-page sheet PDFs are ~200 KB).
    if sheet is None and photos:
        for i, f in enumerate(photos):
            data = await f.read()
            await f.seek(0)
            media_type = f.content_type or "image/jpeg"
            if not media_type.startswith("image/"):
                media_type = "image/jpeg"
            try:
                is_sheet = await is_intake_sheet(data, media_type)
            except Exception:
                is_sheet = False
            if is_sheet:
                sheet = photos.pop(i)
                break

    if sheet is None:
        raise HTTPException(400, "Couldn't identify a sheet in the upload. Please include the intake sheet as a PDF or a clear photo of the whole page.")

    # 1) Transcribe the sheet
    transcript = await transcribe_uploaded_sheet(sheet)
    items = parse_items_from_transcript(transcript)
    if not items:
        raise HTTPException(400, f"Sheet transcribed but no item rows were parsed. Transcript: {transcript[:500]}")

    # 2) Process every photo in parallel: read bytes, get thumb, ask AI for tag
    async def process_photo(idx: int, photo: UploadFile) -> Dict:
        raw = await photo.read()
        # Build a small base64 thumb for the preview UI (200x200)
        try:
            img = Image.open(io.BytesIO(raw))
            img = img.convert("RGB")
            img.thumbnail((200, 200))
            tbuf = io.BytesIO()
            img.save(tbuf, format="JPEG", quality=75)
            thumb_b64 = base64.standard_b64encode(tbuf.getvalue()).decode("utf-8")
            thumb_data_url = f"data:image/jpeg;base64,{thumb_b64}"
        except Exception:
            thumb_data_url = ""

        # Ask AI for tag / description
        media_type = photo.content_type or "image/jpeg"
        if not media_type.startswith("image/"):
            media_type = "image/jpeg"
        read = await read_photo_tag(raw, media_type)

        return {
            "id": f"p{idx}",
            "filename": photo.filename or f"photo_{idx}.jpg",
            "thumb_data_url": thumb_data_url,
            "tag_read": read.get("tag", ""),
            "description_read": read.get("description", ""),
        }

    photo_infos = await asyncio.gather(*[process_photo(i, p) for i, p in enumerate(photos)])

    # 3) Match photos to items
    valid_items = {i["item_num"] for i in items}

    # First pass: tag matches (highest confidence)
    for p in photo_infos:
        tag = p.get("tag_read", "")
        if tag and tag in valid_items:
            p["item_num_match"] = tag
            p["match_kind"] = "tag"
        else:
            p["item_num_match"] = ""
            p["match_kind"] = "none"

    # Second pass: description matches for photos that didn't get a tag hit
    async def desc_match(p):
        if p["match_kind"] != "none":
            return
        desc = p.get("description_read", "")
        if not desc:
            return
        matched = await match_photo_by_description(desc, items)
        if matched:
            p["item_num_match"] = matched
            p["match_kind"] = "desc"

    await asyncio.gather(*[desc_match(p) for p in photo_infos])

    return JSONResponse({
        "transcript": transcript,
        "items": items,
        "photos": photo_infos,
    })


@app.post("/api/jnj-build-sheet")
async def jnj_build_sheet(sheet: UploadFile = File(...)):
    """Step 1 of the split flow: transcribe the sheet ONLY (fast, ~5–15s).
    Returns the parsed items so the client can immediately show them.

    v20: ALSO extracts the hand-drawn boxed seller number from the top of
    the sheet and returns it as `seller_number` — the client uses this to
    fill in the Seller ID field automatically.

    v25.13: When a multi-page PDF is uploaded, treat each non-blank page as
    its own sheet with its own boxed seller # extraction. Response now always
    includes a `pages` array (one entry per page) so the frontend can flatten
    a single multi-page PDF into N virtual sheets. For a single-image upload
    or a single-page PDF, `pages` has exactly one entry.

    v25.77: bound to a load-balanced OpenAI client for the full request.
    """
    # v25.77: pick the least-busy OpenAI client for this whole request.
    async with bind_client_for_build():
     try:
        # Read the sheet ONCE, then do transcription + seller-number extraction
        # against the same bytes. transcribe_uploaded_sheet and
        # extract_seller_number_from_sheet both call .read(), which would
        # return empty on the second call. So we buffer the bytes ourselves.
        raw = await sheet.read()
        fname = (sheet.filename or "").lower()
        ctype = (sheet.content_type or "").lower()
        is_pdf = fname.endswith(".pdf") or ctype == "application/pdf"

        # --- v25.13: build a list of (page_bytes, media_type) tuples ---
        # For an image upload, the list has one entry (the image itself).
        # For a PDF, the list has one entry per non-blank rendered page.
        page_units: List[tuple] = []
        if is_pdf:
            rendered = render_pdf_pages(raw, dpi=180)
            non_blank = [pb for pb in rendered if not is_blank_image(pb)]
            for pb in non_blank:
                page_units.append((pb, "image/png"))
        else:
            media_type = ctype if ctype.startswith("image/") else "image/jpeg"
            page_units.append((raw, media_type))

        if not page_units:
            raise HTTPException(400, "Sheet appears blank — no readable pages found.")

        # --- Run transcription + seller-group extraction on EACH page in parallel ---
        async def _do_page(pb: bytes, mt: str) -> Dict[str, Any]:
            # v26.17.19: collect enforcer warnings per page so the review
            # screen can flag uncertain rows without dropping them.
            page_warnings: list = []
            transcript_task = transcribe_image(pb, mt, warnings_out=page_warnings)
            groups_task = extract_seller_groups(pb, mt)
            transcript, seller_groups = await asyncio.gather(transcript_task, groups_task)
            items = parse_items_from_transcript(transcript)
            first_seller = seller_groups[0]["seller_num"] if seller_groups else ""
            # Attach warnings to matching items by item_num so the client
            # can render a yellow marker directly on those rows.
            warn_by_num = {}
            for w in page_warnings:
                warn_by_num.setdefault(str(w.get("item_num", "")), []).append(w.get("reason", ""))
            for it in items:
                lot = str(it.get("lot", ""))
                if lot in warn_by_num:
                    it["warning"] = "; ".join(warn_by_num[lot])
            return {
                "transcript": transcript,
                "items": items,
                "seller_number": first_seller,
                "seller_groups": seller_groups,
                "warnings": page_warnings,
            }

        page_results = await asyncio.gather(*[_do_page(pb, mt) for pb, mt in page_units])

        # Drop pages that transcribed to nothing (e.g. blank scan the blank-image
        # detector missed). If ALL pages came back empty, raise so the client
        # sees a clear error message with the first page's transcript preview.
        good_pages = [pg for pg in page_results if pg["items"]]
        if not good_pages:
            preview = (page_results[0]["transcript"] or "")[:400]
            raise HTTPException(400, f"Sheet transcribed but no item rows were parsed. Transcript: {preview}")

        # --- Legacy top-level fields for old clients that don't read `pages` ---
        # Concatenate all items across pages so pre-v25.13 clients still get a
        # usable response. New clients (v25.13+) should read `pages` and treat
        # each entry as its own sheet with its own seller_groups.
        all_items: List[Dict[str, str]] = []
        for pg in good_pages:
            all_items.extend(pg["items"])
        first_seller = good_pages[0]["seller_number"]
        first_groups = good_pages[0]["seller_groups"]
        combined_transcript = "\n".join(pg["transcript"] for pg in good_pages)

        return JSONResponse({
            # Legacy fields (kept for back-compat)
            "transcript": combined_transcript,
            "items": all_items,
            "seller_number": first_seller,
            "seller_groups": first_groups,
            # v25.13: authoritative per-page breakdown
            "pages": good_pages,
            "page_count": len(good_pages),
        })
     except HTTPException:
        raise
     except Exception as e:
        import traceback
        print(f"JNJ-BUILD-SHEET FATAL: {e}\n{traceback.format_exc()}", flush=True)
        raise HTTPException(500, f"{type(e).__name__}: {str(e)[:400]}")


@app.post("/api/jnj-match-photos")
async def jnj_match_photos(
    photos: List[UploadFile] = File(...),
    items_json: str = Form(...),
):
    """Step 2 of the split flow: process a BATCH of photos against a known
    items list. Kept small enough (<= ~8 photos) to finish under 30s on
    Render's default proxy timeout. Can be called multiple times.

    v25.77: bound to a load-balanced OpenAI client for the full request.
    """
    # v25.77: pick the least-busy OpenAI client for this whole request.
    async with bind_client_for_build():
     try:
        items = json.loads(items_json)
        if not isinstance(items, list) or not items:
            raise HTTPException(400, "items_json must be a non-empty list.")

        # Memory-safe photo processing for Render Free tier (512MB limit).
        # Strategy: shrink each photo ONCE to a small JPEG, free the original
        # bytes and PIL bitmap immediately, then use the shrunk bytes for both
        # the thumbnail and the AI tag read. Process photos sequentially (not
        # via gather) so peak RAM stays bounded by ~2 photos in flight rather
        # than all N at once.
        import gc

        def compute_dhash_from_bytes(jpeg_bytes: bytes) -> str:
            """Cheap perceptual hash: decode a small JPEG in a fresh PIL image,
            shrink to 9x8 grayscale, compare adjacent pixels. Two photos of the
            same item have similar dhash; photos of different items have very
            different dhashes. Costs ~1ms per photo and returns a 16-char hex
            string. Isolated in its own decode so a PIL failure here can't
            corrupt the shared image used by the vision API.
            """
            try:
                with Image.open(io.BytesIO(jpeg_bytes)) as src:
                    small = src.convert("L").resize((9, 8), Image.LANCZOS)
                    # Use .tobytes() — works on all Pillow versions and doesn't
                    # have the getdata() deprecation. 72 bytes for a 9x8 L image.
                    pixels = small.tobytes()
                    small.close()
                if len(pixels) < 72:
                    return ""
                bits = 0
                for row in range(8):
                    for col in range(8):
                        left = pixels[row * 9 + col]
                        right = pixels[row * 9 + col + 1]
                        bits = (bits << 1) | (1 if left > right else 0)
                return f"{bits:016x}"
            except Exception as e:
                # Never let this abort the request — dhash is a best-effort
                # signal; if it's missing the client just won't detect scene
                # changes for that one photo.
                print(f"dhash failed: {type(e).__name__}: {e}", flush=True)
                return ""

        async def process_photo(idx: int, photo: UploadFile) -> Dict:
            raw = await photo.read()
            filename = photo.filename or f"photo_{idx}.jpg"

            # v18: Ask AI whether the photo contains an auction item.
            # Dave's workflow: [item A photos] → [no-item photo] → [item B photos] → ...
            # A "no-item" photo can be anything Dave shoots between items:
            # black, white, hand, floor, wall, ceiling, sky, grass, blur, etc.
            # The only reliable way to distinguish these from real items is
            # to actually LOOK at the photo. gpt-4o-mini vision does this for
            # ~$0.001 per photo and ~250ms latency.
            thumb_data_url = ""
            is_blank = False
            ai_thumb_b64 = ""  # small thumb we send to OpenAI
            try:
                with Image.open(io.BytesIO(raw)) as img:
                    rgb = img.convert("RGB")

                    # Small thumb for the AI check (256px is plenty — the model
                    # only needs to see "is there a subject or is this a hand/floor/etc").
                    ai_buf = io.BytesIO()
                    ai_copy = rgb.copy()
                    ai_copy.thumbnail((256, 256))
                    ai_copy.save(ai_buf, format="JPEG", quality=70)
                    ai_thumb_b64 = base64.standard_b64encode(ai_buf.getvalue()).decode("utf-8")
                    ai_copy.close()
                    del ai_buf, ai_copy

                    # 160px thumb for the UI display
                    tbuf = io.BytesIO()
                    rgb.thumbnail((160, 160))
                    rgb.save(tbuf, format="JPEG", quality=70)
                    thumb_b64 = base64.standard_b64encode(tbuf.getvalue()).decode("utf-8")
                    thumb_data_url = f"data:image/jpeg;base64,{thumb_b64}"
                    rgb.close()
                    del rgb, tbuf, thumb_b64
            except Exception as e:
                print(f"process_photo shrink failed for {filename}: {e}", flush=True)

            # Ask the AI: is there an auction item in this photo?
            # THREE possible answers now:
            #   YES   = definitely an auction item (furniture, tool, etc.)
            #   NO    = definitely no item (hand, floor, wall, black, sky, etc.)
            #   MAYBE = ambiguous close-up of texture/metal/wood/fabric
            # v19: 'maybe' photos wait for pass 2 (neighbor check).
            first_pass = "yes"
            # v25.31: score-based divider detection. Compute a 0-1000 score
            # for every photo (higher = more divider-like) and return it to
            # the client. Client picks the top (item_count - 1) as dividers.
            # This is self-correcting against false positives like FILE 13 038
            # (a real dark item photo whose signature overlaps with true
            # dividers). We no longer set is_blank server-side based on
            # score — the client does that after seeing all scores together.
            # v25.45: QR-code divider card is the AUTHORITATIVE signal.
            # If Dave shot the printed DIVIDER card, we know 100% that this
            # is a divider. Skip pixel scoring AND the AI call entirely,
            # slam divider_score to 1000 so the client picks it every time.
            has_divider_qr = detect_divider_qr(raw)
            # v26.26.0: gray photo with no readable QR = "maybe a card".
            # The browser asks the AI to look at just these photos.
            qr_question = (not has_divider_qr) and _is_gray_photo(raw)
            divider_score = compute_divider_score(raw)
            if has_divider_qr:
                divider_score = 1000.0
                first_pass = "no"
                is_blank = True
                print(f"divider-QR: {filename} DIVIDER CARD DETECTED — forcing divider", flush=True)
            else:
                print(f"divider-check: {filename} score={divider_score:.0f} qr=none", flush=True)
            # Only trigger the AI "is this an item" fallback on photos that
            # scored VERY high (unambiguously divider-like). This keeps API
            # cost the same as before.
            if has_divider_qr:
                # Already decided by QR — skip everything below.
                pass
            elif QR_ONLY_MODE:
                # v26.9: QR-only mode. No QR means item photo. Period. No AI
                # second-guessing. This is the fast path Ashley wants.
                pass
            elif divider_score >= 850:
                # Skip AI call — unambiguously a divider. Score alone decides.
                pass
            elif ai_thumb_b64 and _AI_KEY:
                try:
                    resp = await _openai_with_retry(
                        lambda: _current_client.get().chat.completions.create(
                        model="gpt-4o-mini",
                        messages=[{
                            "role": "user",
                            "content": [
                                {"type": "text", "text": (
                                    "This is a photo from an estate auction. EVERY photo has a 'JNJ ONLINE AUCTION - FREMONT' watermark somewhere in the frame \u2014 IGNORE the watermark text completely.\n\n"
                                    "A DIVIDER SLIDE is a photo where the ENTIRE frame (aside from the watermark) is one uniform solid color \u2014 typically ALL BLACK, occasionally all white or all gray. There is NO subject, NO texture, NO object, NO scene. Just uniform color like a photo of a piece of black cardboard or an unlit surface.\n\n"
                                    "A REAL ITEM PHOTO has ANY visible subject or scene: furniture, tools, decor, boxes, hands, floor, wall, ceiling, blurry motion, dark object with reflections, dark corner of a room, ANYTHING that isn't a uniform color field.\n\n"
                                    "CRITICAL: hands, floors, blurry shots, dark objects on dark backgrounds \u2014 ALL of these are ITEM photos, NOT dividers. A divider looks like a black rectangle with just the JnJ watermark on it \u2014 nothing else in the frame at all.\n\n"
                                    "Reply with EXACTLY one word:\n\n"
                                    "DIVIDER - the frame is one uniform solid color, no subject at all beyond the watermark. Like a blank black slide.\n"
                                    "ITEM    - anything else, including hands, floors, blurry photos, dark scenes with any visible objects or texture."
                                )},
                                {"type": "image_url", "image_url": {
                                    "url": f"data:image/jpeg;base64,{ai_thumb_b64}",
                                    "detail": "low",
                                }},
                            ],
                        }],
                        max_tokens=5,
                        temperature=0,
                        ),
                        op_name="jnj_match_photos",
                    )
                    answer = (resp.choices[0].message.content or "").strip().lower()
                    # v25.42: prompt now asks the AI to say DIVIDER vs ITEM.
                    # We treat 'divider' as blank; anything else (including
                    # 'item', 'no', empty, error) is a real item. This is
                    # narrower than the old prompt which asked YES/NO and
                    # got too many 'no' answers for hands/floors/blurry.
                    if answer.startswith("d"):
                        first_pass = "no"
                except Exception as e:
                    print(f"has-item check failed for {filename}: {type(e).__name__}: {e}", flush=True)

            if first_pass == "no":
                is_blank = True
            # v25.31: is_blank is now only a HINT to the client. The final
            # divider set is chosen by client-side top-N picking based on
            # divider_score. is_blank stays populated for the debug log.
            print(f"photo-classify: {filename} first_pass={first_pass} is_blank={is_blank} divider_score={divider_score:.0f}", flush=True)
            # NOTE: we intentionally KEEP ai_thumb_b64 around — it goes into the
            # returned dict so pass 2 can use it for neighbor comparison.

            del raw
            gc.collect()

            return {
                "id": f"p{idx}",
                "filename": filename,
                "thumb_data_url": thumb_data_url,
                "tag_read": "",
                "description_read": "",
                "dhash": "",
                "is_blank": is_blank,
                "first_pass": first_pass,  # 'yes' / 'no' / 'maybe'
                # v25.43: the client's cursor-walk expects match_kind to be
                # 'none' for unassigned photos so it can fill them in with
                # the current cursor's item number. Without this the check
                # `if (p.match_kind === 'none')` was false (undefined != 'none')
                # and photos never got assigned to items in order — which is
                # exactly what caused FILE 13 156 and its neighbors to end up
                # in item 3022 instead of the correct items.
                "item_num_match": "",
                "match_kind": "none",
                # v25.31: raw divider-ness score (0-1000). Client sorts all
                # photos by this and picks the top (item_count - 1) as dividers.
                "divider_score": divider_score,
                # v25.45: authoritative QR signal. When true, the client
                # adds this photo to dividerSet unconditionally — no score
                # comparison, no per-sheet limit. This lets Dave shoot MORE
                # divider cards than the sheet has items and still be right.
                "has_divider_qr": has_divider_qr,
                "qr_question": qr_question,
                # ai_thumb_b64 is only sent back for 'maybe' photos to keep
                # response size down. Client uses it to do a neighbor-check
                # call to /api/jnj-resolve-maybe.
                "ai_thumb_b64": ai_thumb_b64 if first_pass == "maybe" else "",
            }

        # Process sequentially to keep peak memory low. On Render Free
        # (512MB), running 6 phone photos through asyncio.gather peaks around
        # 400MB — too close to the OOM cliff. Sequential adds ~5–10s to a batch
        # but avoids 502s from the worker being killed.
        # Each photo is wrapped in its own try/except so a single bad photo
        # can't take down the entire batch (which is what caused the SIGABRT
        # crash we saw in v9 — status 134 = native library abort).
        #
        # v12: photos in a batch run CONCURRENTLY via asyncio.gather since each
        # is waiting on network I/O (OpenAI vision call ~2-3s). Sequential
        # processing meant a batch of 8 took 8 * 3s = 24s; concurrent means the
        # slowest photo dominates (~4s). return_exceptions keeps one failure
        # from taking down the batch.
        async def safe_process(i: int, p: UploadFile) -> Dict:
            try:
                return await process_photo(i, p)
            except Exception as e:
                print(f"process_photo failed for photo {i} ({getattr(p,'filename','?')}): {type(e).__name__}: {e}", flush=True)
                return {
                    "id": f"p{i}",
                    "filename": getattr(p, "filename", f"photo_{i}.jpg") or f"photo_{i}.jpg",
                    "thumb_data_url": "",
                    "tag_read": "",
                    "description_read": "",
                    "dhash": "",
                    "error": f"{type(e).__name__}: {str(e)[:200]}",
                }

        # Fire all photos in this batch concurrently. Each is I/O bound (waiting
        # on OpenAI), so this collapses an 8-photo batch from ~24s to ~4s.
        photo_infos: List[Dict] = await asyncio.gather(
            *[safe_process(i, p) for i, p in enumerate(photos)]
        )

        valid_items = {i["item_num"] for i in items}

        for p in photo_infos:
            tag = p.get("tag_read", "")
            if tag and tag in valid_items:
                p["item_num_match"] = tag
                p["match_kind"] = "tag"
            else:
                p["item_num_match"] = ""
                p["match_kind"] = "none"

        # NOTE: description-based AI matching is DISABLED here — the client
        # runs order-based matching (proportional distribution using photo
        # position in sheet order) which is more accurate for Dave's workflow
        # and needs zero extra AI calls. Saves ~2–5s per photo and cuts
        # per-request memory in half. If we ever want to re-enable a
        # description-based fallback for photos that end up in the wrong
        # segment, add it here — but for now, less code = fewer OOMs.
        return JSONResponse({"photos": photo_infos})
     except HTTPException:
        raise
     except Exception as e:
        import traceback
        print(f"JNJ-MATCH-PHOTOS FATAL: {e}\n{traceback.format_exc()}", flush=True)
        raise HTTPException(500, f"{type(e).__name__}: {str(e)[:400]}")


@app.get("/api/jnj-diag")
async def jnj_diag():
    """Quick health check to verify the JnJ endpoint is reachable and the
    OpenAI key is loaded. Returns 200 if all is well.

    v25.77: also reports which keys are configured and the live load-
    balancer state so you can watch the two-key routing work.
    """
    import os, sys as _sys
    return JSONResponse({
        "ok": True,
        "has_openai_key": bool(os.environ.get("OPENAI_API_KEY")),
        "has_openai_key_2": bool(os.environ.get("OPENAI_API_KEY_2")),
        "key_a_active_builds": _client_a_busy,
        "key_b_active_builds": _client_b_busy,
        "load_balancer_enabled": client_b is not None,
        "recent_openai_failures": _openai_failure_count_recent(),
        "failure_threshold": _OPENAI_FAILURE_THRESHOLD,
        "python_version": _sys.version.split()[0],
        "build_id": "2026-12-07-v26.27.0-nudge-buttons",
        "ai_provider": AI_PROVIDER,
        "has_perplexity_key": bool(_PPLX_KEY),
        "pplx_model_big": _PPLX_MODEL_BIG if _PPLX_KEY else "",
        "pplx_model_small": _PPLX_MODEL_SMALL if _PPLX_KEY else "",
        "bnb_drive_configured": bnb_drive_configured(),
        "bnb_photo_store": bnb_store_info(),
    })


@app.post("/api/jnj-resolve-maybe")
async def jnj_resolve_maybe(
    subject_b64: str = Form(...),
    neighbor_b64s_json: str = Form(...),  # JSON list of base64 thumbs
):
    """v19 pass-2: given an ambiguous 'maybe' photo plus 1-3 confirmed 'yes'
    neighbor thumbs, ask the AI whether the maybe photo is (a) a close-up
    detail of the same item as the neighbors — in which case keep it, or
    (b) a divider photo of no item — in which case skip it.

    Returns {"is_item": bool}."""
    try:
        neighbors = json.loads(neighbor_b64s_json)
        if not isinstance(neighbors, list):
            neighbors = []
    except Exception:
        neighbors = []

    if not subject_b64:
        return JSONResponse({"is_item": True})  # safe default — keep the photo

    # Cap to 3 neighbors to keep the call cheap.
    neighbors = [n for n in neighbors if n][:3]

    if not _AI_KEY:
        return JSONResponse({"is_item": True})

    content: List[Dict] = [
        {"type": "text", "text": (
            "You are helping sort auction-sale photos. The FIRST image is the "
            "photo being classified. The remaining images are photos taken "
            "right before and/or after it in the same shoot — all confirmed "
            "to contain auction items.\n\n"
            "Question: is the FIRST photo a close-up detail of the SAME item "
            "shown in the neighbor photos, or is it a divider/blank photo "
            "(hand, floor, wall, texture with no item present, etc.)?\n\n"
            "Answer ONLY 'item' if it appears to be a close-up of the same "
            "item shown nearby (wagon wheel, tool blade, drawer, fabric of "
            "the same piece, etc.).\n"
            "Answer ONLY 'blank' if it's a divider photo with no item."
        )},
        {"type": "image_url", "image_url": {
            "url": f"data:image/jpeg;base64,{subject_b64}",
            "detail": "low",
        }},
    ]
    for nb in neighbors:
        content.append({"type": "image_url", "image_url": {
            "url": f"data:image/jpeg;base64,{nb}",
            "detail": "low",
        }})

    # v25.77: pick least-busy client for this OpenAI call.
    async with bind_client_for_build():
        try:
            # v25.5: back to gpt-4o-mini for speed. v25.3's full gpt-4o here was
            # causing the pipeline to hang because every close-up now went
            # through this endpoint AND took several seconds each.
            resp = await _openai_with_retry(
                lambda: _current_client.get().chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": content}],
                max_tokens=5,
                temperature=0,
                ),
                op_name="jnj_resolve_maybe",
            )
            answer = (resp.choices[0].message.content or "").strip().lower()
            is_item = not answer.startswith("b")  # blank -> not item
            return JSONResponse({"is_item": is_item})
        except Exception as e:
            print(f"resolve-maybe failed: {type(e).__name__}: {e}", flush=True)
            # Safe default — if AI fails, keep the photo.
            return JSONResponse({"is_item": True})


@app.post("/api/jnj-verify-assignment")
async def jnj_verify_assignment(
    photo_b64: str = Form(...),
    current_item_desc: str = Form(...),
    next_item_desc: str = Form(""),
):
    """v25.29: after the cursor walk assigns photos to items, verify each
    photo actually matches its item's description. If the photo looks more
    like the NEXT item's description, suggest a move.

    Ashley's use case: sometimes Dave shoots a photo of item B before
    triggering the black-divider, so it lands on item A by mistake. This
    pass catches that.

    Returns one of:
      {"verdict": "current"}  - photo matches its current item (keep)
      {"verdict": "next"}     - photo matches the next item better (move)
      {"verdict": "neither"}  - photo doesn't clearly fit either (keep on current, safe default)
    """
    if not photo_b64 or not current_item_desc:
        return JSONResponse({"verdict": "current"})

    if not _AI_KEY:
        return JSONResponse({"verdict": "current"})

    # If there's no next item to compare against, no point checking — keep it.
    if not next_item_desc.strip():
        return JSONResponse({"verdict": "current"})

    # Truncate descriptions to keep the prompt tight.
    cur = current_item_desc.strip()[:300]
    nxt = next_item_desc.strip()[:300]

    # v25.77: pick least-busy client for this OpenAI call.
    async with bind_client_for_build():
        try:
            resp = await _openai_with_retry(
                lambda: _current_client.get().chat.completions.create(
                model="gpt-4o-mini",
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": (
                            "An estate-auction photo has been tentatively assigned to Item A. Look at the photo (ignore the 'JNJ ONLINE AUCTION - FREMONT' watermark burned into the bottom) and decide which item it best matches.\n\n"
                            f"ITEM A description: {cur}\n"
                            f"ITEM B description: {nxt}\n\n"
                            "Note: an item may contain multiple objects (e.g. '3 lamps, 2 vases, box of tools') and Dave often shoots several photos per item from different angles. A photo showing ANY object mentioned in item A's description matches Item A.\n\n"
                            "Reply with EXACTLY one word:\n"
                            "  A       - photo clearly shows an object described in Item A (default when unsure)\n"
                            "  B       - photo clearly shows an object described in Item B but NOT in Item A\n"
                            "  NEITHER - photo doesn't match either description (rare)\n\n"
                            "Bias strongly toward A. Only answer B if the photo shows something specifically mentioned in Item B's description that is NOT in Item A's description."
                        )},
                        {"type": "image_url", "image_url": {
                            "url": f"data:image/jpeg;base64,{photo_b64}",
                            "detail": "low",
                        }},
                    ],
                }],
                max_tokens=5,
                temperature=0,
                ),
                op_name="jnj_verify_assignment",
            )
            answer = (resp.choices[0].message.content or "").strip().upper()
            if answer.startswith("B"):
                return JSONResponse({"verdict": "next"})
            if answer.startswith("N"):
                return JSONResponse({"verdict": "neither"})
            return JSONResponse({"verdict": "current"})
        except Exception as e:
            print(f"verify-assignment failed: {type(e).__name__}: {e}", flush=True)
            # Safe default: keep on current item.
            return JSONResponse({"verdict": "current"})


@app.post("/api/jnj-rematch")
async def jnj_rematch(
    photo_id: str = Form(...),
    description: str = Form(""),
    items_json: str = Form(...),
):
    """Retry description-based match for one photo. Client passes the photo's
    description_read and the current item list; we return a new item_num or empty.

    v25.77: bound to a load-balanced OpenAI client.
    """
    try:
        items = json.loads(items_json)
    except Exception:
        raise HTTPException(400, "Bad items_json")
    if not description:
        return JSONResponse({"item_num_match": ""})
    async with bind_client_for_build():
        matched = await match_photo_by_description(description, items)
    return JSONResponse({"item_num_match": matched or ""})


@app.post("/api/jnj-zip")
async def jnj_zip(
    request: Request,
    sale_name: str = Form(""),
    seller_id: str = Form(""),
    seller_start: int = Form(1000),
    items_json: str = Form(...),
    photo_map_json: str = Form(...),
    photos: List[UploadFile] = File(default=[]),
):
    """Build the final import-ready zip.

    Inputs (multipart):
      sale_name       - category / sale name (e.g. 'AUGUST 27~ H SALE')
      seller_id       - prefix like 'AA'
      seller_start    - starting sequence number
      items_json      - JSON array of {item_num, lot_code, description} (post-edit)
      photo_map_json  - JSON dict { photo_filename: item_num, ... }
      photos          - the original photo files (uploaded again by the frontend)

    Zip contents:
      items.csv
      <sellerid>_<itemnum>_<seq>.<ext>   for every matched photo
    """
    try:
        items = json.loads(items_json)
        photo_map = json.loads(photo_map_json)  # {filename: item_num}
    except Exception as e:
        raise HTTPException(400, f"Bad JSON: {e}")

    if not items:
        raise HTTPException(400, "No items provided.")

    # v25.18: diagnostic logging — was tripped up before by ZIPs missing all
    # photos even though the preview showed 83/83 matched. Print exactly what
    # the server received so we can tell if photos got stripped in transit or
    # if the mapping step failed. Visible in Render logs.
    print(f"[jnj-zip] items={len(items)} photo_map_entries={len(photo_map)} photos_received={len(photos)} sale='{sale_name}' seller_id='{seller_id}'", flush=True)

    # Group photos by item_num, preserving upload order.
    photos_by_item: Dict[str, List[UploadFile]] = {}
    skipped_no_target = 0
    for p in photos:
        target = photo_map.get(p.filename or "")
        if not target:
            skipped_no_target += 1
            continue
        photos_by_item.setdefault(target, []).append(p)
    print(f"[jnj-zip] photos grouped into {len(photos_by_item)} items, {skipped_no_target} skipped (no target in photo_map)", flush=True)

    # --- v25.16b: restore J&J's proven subfolder+backslash layout -----------
    # 25.16a tried bare filenames flat at ZIP root: photos still didn't attach
    # and items showed "NO PHOTO UPLOADED" on J&J's site (IMG_2899).
    #
    # J&J's own working sample (1-2.csv) uses:
    #   image_1 = ..\Pictures\2026-04-07 TEST\TEST 001.webp
    # and photos live inside Pictures/2026-04-07 TEST/ in the ZIP.
    #
    # This build restores that exact layout. The sale folder name preserves
    # the ENTIRE sale name Ashley typed (including "~", spaces, and any
    # tilde/punctuation) so the ZIP subfolder name matches the sale category
    # J&J's system knows (e.g. "SEPTEMBER 3 ~ J SALE").
    def _folder_slug(s: str) -> str:
        s = (s or "").strip()
        if not s:
            s = datetime.utcnow().strftime("%Y-%m-%d SALE")
        # v25.20: J&J's uploader flags "Missing Image" when the sale name
        # contains a tilde (~). Their working sample uses simple names like
        # "2026-04-07 TEST" — no punctuation. Strip tilde AND collapse to a
        # clean alphanumeric+space+dash slug so the folder name inside the
        # ZIP matches whatever the uploader is looking for.
        s = re.sub(r"[^A-Za-z0-9 \-]+", " ", s)
        s = re.sub(r"\s+", " ", s).strip()
        return s or "SALE"

    sale_folder = _folder_slug(sale_name)
    # v25.20: use a SHORT, SAFE filename prefix instead of the whole sale name.
    # J&J's working sample used "TEST 001.webp" — 4 chars + number. Long prefixes
    # like "SEPTEMBER 3 ~ J SALE 005.jpg" may hit path-length or character issues
    # in the uploader. Derive a 3-4 letter code from the first meaningful token.
    #
    # v25.63: EVERY upload gets a unique timestamp suffix on the prefix so two
    # sales named similarly ("September 3 Sale" and "September 5 Sale") don't
    # produce colliding filenames like SEPT 001.jpg / SEPT 002.jpg on J&J's side.
    # Cause of "old photos still show": J&J's server saves photos by filename
    # globally; when a new upload has the SAME filenames as a previous one, the
    # new file overwrites the old one, but stale listings that referenced the
    # old file now show the WRONG image. Adding a datestamp guarantees uniqueness.
    def _short_prefix(folder: str) -> str:
        toks = [t for t in folder.split() if t and not t.isdigit() and t != "-"]
        if not toks:
            return "IMG"
        first = toks[0].upper()
        return first[:4] if len(first) >= 3 else first
    # Append MMDD-HHMM stamp so each upload's photos are unique on J&J's server.
    stamp = datetime.utcnow().strftime("%m%d-%H%M")
    photo_prefix = f"{_short_prefix(sale_folder)}{stamp}"
    # ---------------------------------------------------------------------

    # ------------------------------------------------------------------
    # v25.71: Build per-item structure in ONE pass to avoid the double-
    # walk photo-drop bug that shipped in v25.70. In v25.70 we walked
    # items twice — once to build photo_files, and again to bin-pack
    # into split parts. The second walk did a fragile leaf-name lookup
    # (`next(d for (n, d) in photo_files if n == leaf_name)`) which
    # silently dropped a photo if anything about the counter or file
    # order shifted between the two walks. Symptom: an item that had
    # its photo attached in Drop N Copy's preview would land in the
    # J&J-bound zip with no image_1 cell, and their uploader would
    # reject it with "An image is required to use with a Gallery
    # Listing".
    #
    # Fix: one walk, one authoritative structure.
    #   per_item_data = [(row_dict, [(leaf_name, bytes), ...]), ...]
    # From that we build the flat CSV and photo_files for the
    # single-zip path AND the per-part packing for the split path.
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # v25.75: HYBRID RAM/DISK build. v25.74 fixed "Failed to fetch" on
    # parallel builds by streaming everything to disk, but disk I/O made
    # every build measurably slower even for tiny sales. This version
    # restores v25.73.1's fast in-memory path for typical sales and only
    # falls back to disk for sales big enough to threaten memory (>50 MB
    # of photo uploads, or Content-Length hint >65 MB with form overhead).
    #
    # Decision is silent — users see no difference. Small/medium sales
    # get yesterday's speed. Huge sales still can't OOM the worker.
    # ------------------------------------------------------------------
    RAM_PATH_MAX_BYTES = 50 * 1024 * 1024   # 50 MB photos → stay in RAM
    RAM_PATH_MAX_CONTENT_LENGTH = 65 * 1024 * 1024  # request size hint
    SPLIT_THRESHOLD_BYTES = 25 * 1024 * 1024  # 25 MB per part

    # Peek at request Content-Length as a cheap upfront hint. If the
    # whole multipart body is comfortably small, we KNOW the RAM path
    # is safe without even reading the uploads yet. If it's big or
    # unknown, we'll still measure exact photo bytes as we go and
    # decide then.
    try:
        content_length = int(request.headers.get("content-length") or 0)
    except Exception:
        content_length = 0
    force_disk_path = content_length > RAM_PATH_MAX_CONTENT_LENGTH
    print(f"[jnj-zip] content_length={content_length/1024/1024:.1f} MB, force_disk_path={force_disk_path}", flush=True)
    CHUNK = 64 * 1024
    slug = re.sub(r"[^A-Za-z0-9]+", "-", sale_name.strip()).strip("-").lower() or "jnj-sale"

    # Temp working dir is created lazily — only if we spill to the disk
    # path. Small builds finish in RAM and never touch disk at all.
    work_dir: Optional[str] = None
    photos_dir: Optional[str] = None

    def _ensure_work_dir():
        nonlocal work_dir, photos_dir
        if work_dir is None:
            work_dir = tempfile.mkdtemp(prefix="jnjzip-")
            photos_dir = os.path.join(work_dir, "photos")
            os.makedirs(photos_dir, exist_ok=True)

    def _cleanup():
        if work_dir is not None:
            try:
                shutil.rmtree(work_dir, ignore_errors=True)
            except Exception:
                pass

    try:
        # ==============================================================
        # PASS 1: read every photo into RAM, tracking total bytes. This
        # is what v25.73.1 (yesterday's fast version) did. If total stays
        # under RAM_PATH_MAX_BYTES and Content-Length didn't already
        # force us to disk, we build the ZIP in RAM — no disk I/O at all.
        # If we cross the threshold, we spill everything to disk mid-loop
        # and continue on the safe disk path.
        # ==============================================================
        sale_photo_seq = 0
        # In-RAM entry: (leaf_name, bytes_or_None, disk_path_or_None, size)
        # Exactly one of bytes/disk_path is set per entry.
        per_item_data: List[Tuple[Dict[str, str], List[Tuple[str, Optional[bytes], Optional[str], int]]]] = []
        dropped_photo_count = 0
        running_bytes = 0
        spilled_to_disk = force_disk_path
        if spilled_to_disk:
            _ensure_work_dir()

        for idx, it in enumerate(items):
            item_num = it.get("item_num", "")
            lot_code = it.get("lot_code", "")
            description = it.get("description", "")
            per_item_seller = it.get("sheet_seller_num", "") or it.get("seller_num", "")
            row = build_jnj_csv_row(
                item_num, lot_code, description,
                sale_name, seller_id, seller_start + idx,
                per_item_seller=per_item_seller,
            )

            item_photos = photos_by_item.get(item_num, [])
            photos_for_item: List[Tuple[str, Optional[bytes], Optional[str], int]] = []
            for photo_idx, p in enumerate(item_photos[:20], start=1):
                ext = (p.filename or "photo.jpg").rsplit(".", 1)[-1].lower()
                if ext not in ("jpg", "jpeg", "png", "webp", "gif", "bmp", "heic"):
                    ext = "jpg"
                sale_photo_seq += 1
                leaf_name = f"{photo_prefix} {sale_photo_seq:03d}.{ext}"

                # ---------- read the upload ----------
                data: Optional[bytes] = None
                disk_path: Optional[str] = None
                size = 0
                if spilled_to_disk:
                    # Stream directly to disk (v25.74 behavior).
                    _ensure_work_dir()
                    disk_path = os.path.join(photos_dir, leaf_name)  # type: ignore[arg-type]
                    try:
                        with open(disk_path, "wb") as fout:
                            while True:
                                chunk = await p.read(CHUNK)
                                if not chunk:
                                    break
                                fout.write(chunk)
                                size += len(chunk)
                    except Exception as e:
                        print(f"[jnj-zip] WARN: failed to read photo for item {item_num}: {e}", flush=True)
                        dropped_photo_count += 1
                        sale_photo_seq -= 1
                        try:
                            os.remove(disk_path)
                        except Exception:
                            pass
                        continue
                    if size == 0:
                        print(f"[jnj-zip] WARN: empty photo bytes for item {item_num}, filename={p.filename}", flush=True)
                        dropped_photo_count += 1
                        sale_photo_seq -= 1
                        try:
                            os.remove(disk_path)
                        except Exception:
                            pass
                        continue
                else:
                    # Read fully into RAM (v25.73.1 behavior).
                    try:
                        data = await p.read()
                    except Exception as e:
                        print(f"[jnj-zip] WARN: failed to read photo for item {item_num}: {e}", flush=True)
                        dropped_photo_count += 1
                        sale_photo_seq -= 1
                        continue
                    if not data:
                        print(f"[jnj-zip] WARN: empty photo bytes for item {item_num}, filename={p.filename}", flush=True)
                        dropped_photo_count += 1
                        sale_photo_seq -= 1
                        continue
                    size = len(data)
                try:
                    await p.seek(0)
                except Exception:
                    pass

                running_bytes += size
                photos_for_item.append((leaf_name, data, disk_path, size))
                row[f"image_{photo_idx}"] = leaf_name

                # ---------- spill to disk if RAM path is now too big ----------
                if not spilled_to_disk and running_bytes > RAM_PATH_MAX_BYTES:
                    print(f"[jnj-zip] spilling to disk mid-read at {running_bytes/1024/1024:.1f} MB", flush=True)
                    _ensure_work_dir()
                    # Persist every already-collected RAM photo to disk
                    # so the rest of the pipeline can use one uniform path.
                    new_per_item: List[Tuple[Dict[str, str], List[Tuple[str, Optional[bytes], Optional[str], int]]]] = []
                    for r2, phs2 in per_item_data:
                        migrated: List[Tuple[str, Optional[bytes], Optional[str], int]] = []
                        for ln, dbytes, dp, sz in phs2:
                            if dp is None and dbytes is not None:
                                dp2 = os.path.join(photos_dir, ln)  # type: ignore[arg-type]
                                with open(dp2, "wb") as fout:
                                    fout.write(dbytes)
                                migrated.append((ln, None, dp2, sz))
                            else:
                                migrated.append((ln, dbytes, dp, sz))
                        new_per_item.append((r2, migrated))
                    per_item_data = new_per_item
                    # Also persist the current item's photos so far.
                    migrated_cur: List[Tuple[str, Optional[bytes], Optional[str], int]] = []
                    for ln, dbytes, dp, sz in photos_for_item:
                        if dp is None and dbytes is not None:
                            dp2 = os.path.join(photos_dir, ln)  # type: ignore[arg-type]
                            with open(dp2, "wb") as fout:
                                fout.write(dbytes)
                            migrated_cur.append((ln, None, dp2, sz))
                        else:
                            migrated_cur.append((ln, dbytes, dp, sz))
                    photos_for_item = migrated_cur
                    spilled_to_disk = True

            if photos_by_item.get(item_num) and not photos_for_item:
                print(f"[jnj-zip] WARN: item {item_num} had {len(photos_by_item[item_num])} photos in preview but 0 in export", flush=True)
            per_item_data.append((row, photos_for_item))

        total_photos = sum(len(phs) for (_r, phs) in per_item_data)
        total_photo_bytes = sum(sz for (_r, phs) in per_item_data for (_ln, _b, _p, sz) in phs)
        path_label = "disk" if spilled_to_disk else "ram"
        print(f"[jnj-zip] built per_item_data: {len(per_item_data)} items, {total_photos} photos, {dropped_photo_count} dropped, {total_photo_bytes/1024/1024:.1f} MB (path={path_label})", flush=True)

        # ==============================================================
        # PASS 2: build ZIP. Two flavors depending on whether we
        # stayed in RAM or spilled to disk. Shared helper for adding a
        # photo entry so the two branches stay in lockstep.
        # ==============================================================
        def _add_photo_to_zip(zf: zipfile.ZipFile, leaf_name: str,
                              data: Optional[bytes], disk_path: Optional[str]) -> None:
            if data is not None:
                zf.writestr(leaf_name, data)
            elif disk_path is not None:
                zf.write(disk_path, arcname=leaf_name)

        # -------------------- Path A: single zip -----------------------
        if total_photo_bytes <= SPLIT_THRESHOLD_BYTES:
            csv_buf = io.StringIO()
            writer = csv.DictWriter(csv_buf, fieldnames=JNJ_CSV_COLUMNS, quoting=csv.QUOTE_MINIMAL)
            writer.writeheader()
            for row, _phs in per_item_data:
                writer.writerow(row)
            filename = f"jnj-{slug}-{len(items)}items.zip"

            if not spilled_to_disk:
                # Fast path: build ZIP in RAM, return as one blob.
                zip_buf = io.BytesIO()
                with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr("items.csv", csv_buf.getvalue().encode("utf-8-sig"))
                    for _row, phs in per_item_data:
                        for ln, data, dp, _sz in phs:
                            _add_photo_to_zip(zf, ln, data, dp)
                zip_bytes = zip_buf.getvalue()
                print(f"[jnj-zip] single zip (RAM): {len(zip_bytes)/1024/1024:.1f} MB, {len(items)} items", flush=True)
                _cleanup()  # nothing to clean, but keep the pattern
                return Response(
                    content=zip_bytes,
                    media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )

            # Disk path: write ZIP to a file, stream it back.
            _ensure_work_dir()
            zip_path = os.path.join(work_dir, filename)  # type: ignore[arg-type]
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("items.csv", csv_buf.getvalue().encode("utf-8-sig"))
                for _row, phs in per_item_data:
                    for ln, data, dp, _sz in phs:
                        _add_photo_to_zip(zf, ln, data, dp)
            final_size = os.path.getsize(zip_path)
            print(f"[jnj-zip] single zip (disk): {final_size/1024/1024:.1f} MB, {len(items)} items", flush=True)
            return _stream_zip_response(zip_path, filename, final_size, _cleanup)

        # -------------------- Path B: split parts ----------------------
        parts: List[List[Tuple[Dict[str, str], List[Tuple[str, Optional[bytes], Optional[str], int]]]]] = []
        current: List[Tuple[Dict[str, str], List[Tuple[str, Optional[bytes], Optional[str], int]]]] = []
        current_bytes = 0
        for row, phs in per_item_data:
            item_bytes = sum(sz for (_ln, _b, _p, sz) in phs)
            if current and current_bytes + item_bytes > SPLIT_THRESHOLD_BYTES:
                parts.append(current)
                current = []
                current_bytes = 0
            current.append((row, phs))
            current_bytes += item_bytes
        if current:
            parts.append(current)

        n_parts = len(parts)
        print(f"[jnj-zip] SPLIT into {n_parts} parts (total {total_photo_bytes/1024/1024:.1f} MB, {len(items)} items, path={path_label})", flush=True)

        # Always build split parts to disk — they get wrapped into one
        # final ZIP and streamed back. RAM path for splits would double
        # memory unnecessarily.
        _ensure_work_dir()
        part_zip_paths: List[Tuple[str, str, int]] = []
        for part_idx, part_items in enumerate(parts, start=1):
            part_csv = io.StringIO()
            part_writer = csv.DictWriter(part_csv, fieldnames=JNJ_CSV_COLUMNS, quoting=csv.QUOTE_MINIMAL)
            part_writer.writeheader()
            for row, _phs in part_items:
                part_writer.writerow(row)
            part_filename = f"jnj-{slug}-part{part_idx}of{n_parts}-{len(part_items)}items.zip"
            part_path = os.path.join(work_dir, part_filename)  # type: ignore[arg-type]
            with zipfile.ZipFile(part_path, "w", zipfile.ZIP_DEFLATED) as pzf:
                pzf.writestr("items.csv", part_csv.getvalue().encode("utf-8-sig"))
                for _row, phs in part_items:
                    for ln, data, dp, _sz in phs:
                        _add_photo_to_zip(pzf, ln, data, dp)
            part_size = os.path.getsize(part_path)
            part_zip_paths.append((part_filename, part_path, part_size))
            print(f"[jnj-zip]   part {part_idx}/{n_parts}: {part_size/1024/1024:.1f} MB, {len(part_items)} items → {part_filename}", flush=True)

        readme = (
            f"J&J Sale: {sale_name or '(unnamed)'}\n"
            f"Total items: {len(items)}\n"
            f"Split into {n_parts} upload parts (each under 25 MB to fit\n"
            f"jnjonlineauction.com's upload limit).\n"
            f"\n"
            f"HOW TO UPLOAD\n"
            f"=============\n"
            f"1. Extract this zip.  You will see {n_parts} smaller zip files:\n"
        )
        for pf, _pp, ps in part_zip_paths:
            readme += f"     - {pf}   ({ps/1024/1024:.1f} MB)\n"
        readme += (
            f"\n"
            f"2. Log in to jnjonlineauction.com  ->  Admin  ->  Import Items.\n"
            f"3. Upload part 1 FIRST.  Wait until it finishes.\n"
            f"4. Upload part 2, then part 3, and so on, IN ORDER.\n"
            f"5. Each part is a complete upload with its own items.csv\n"
            f"   and its own photos.  You do not need to combine them.\n"
            f"\n"
            f"WHY WAS IT SPLIT?\n"
            f"=================\n"
            f"jnjonlineauction.com only accepts uploads under ~28 MB per\n"
            f"file.  This sale's photos totaled {total_photo_bytes/1024/1024:.1f} MB, so\n"
            f"Drop N Copy split it into {n_parts} smaller uploads.  Item\n"
            f"numbers stay in order across parts.\n"
        )

        wrapper_filename = f"jnj-{slug}-SPLIT-into-{n_parts}parts.zip"
        wrapper_path = os.path.join(work_dir, wrapper_filename)  # type: ignore[arg-type]
        with zipfile.ZipFile(wrapper_path, "w", zipfile.ZIP_STORED) as wzf:
            wzf.writestr("README-upload-in-order.txt", readme.encode("utf-8"))
            for pf, pp, _ps in part_zip_paths:
                wzf.write(pp, arcname=pf)
        wrapper_size = os.path.getsize(wrapper_path)
        return _stream_zip_response(wrapper_path, wrapper_filename, wrapper_size, _cleanup)

    except Exception:
        _cleanup()
        raise


def _stream_zip_response(disk_path: str, download_name: str, size: int, cleanup):
    """Return a StreamingResponse that reads the on-disk ZIP in 64 KB
    chunks and calls `cleanup()` when the response is done — whether
    the client finishes the download or disconnects mid-transfer.

    Using StreamingResponse (rather than FileResponse) lets us keep the
    same cleanup pattern for both split and non-split paths, and gives
    us tighter control over headers.
    """
    CHUNK = 64 * 1024

    def _iter():
        try:
            with open(disk_path, "rb") as f:
                while True:
                    b = f.read(CHUNK)
                    if not b:
                        break
                    yield b
        finally:
            cleanup()

    # Cleanup runs from the iterator's `finally` above — fires whether
    # the client completes the download or disconnects mid-transfer.
    return StreamingResponse(
        _iter(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "Content-Length": str(size),
        },
    )


# =====================================================================
# v26.18.0: BNB MODE (bnbonlineauction.com, RainWorx Enterprise import)
# ---------------------------------------------------------------------
# J&J is now BNB. Same sheets, same divider cards, same review screen;
# only the export is different. Rules come from BNB's own package
# (RULES-FOR-DROPNCOPY.md + scripts/bnb_lotfile.py):
#   - exact 45-column RainWorx template (a missing column makes
#     Validate fail every line: "The given key was not present")
#   - Title = LOT + SALE LETTERS + LOCATION + DESCRIPTION, ALL CAPS,
#     no punctuation, max 80 chars ("2731BB1A 4 ASST PLANTERS ...")
#   - Description wrapped in <p>, best-by dates appended as
#     "BEST BY x. QUALITY GUARANTEED."
#   - anything in (parentheses) is a staff note, not listing text
#   - StartDTTM: 10:00 PM one week before the sale date
#   - EndDTTM: 9:00 PM on the sale date, +1 minute every 30 lots
#   - photos renamed LOT-1.jpg, LOT-2.jpg ... and linked from a public
#     view-only Google Drive folder (only when Drive is set up on Render)
# The J&J export (/api/jnj-zip) is NOT touched by any of this.
# =====================================================================
import httpx  # already installed as a dependency of the openai package
from datetime import timedelta

BNB_CSV_COLUMNS = (
    ["Seller", "Category", "ListingType", "Currency", "Title", "Subtitle", "Description",
     "Price", "Quantity", "AcceptOffers", "IsCustomTaxable1", "BuyersPremiumApplies"]
    + [f"Image_{i}" for i in range(1, 21)]
    + ["YouTubeID", "PdfAttachments", "Featured", "Bold", "Badge", "Highlight",
       "ShippingOptions", "Duration", "StartDTTM", "EndDTTM", "AutoRelist",
       "GoodTilCanceled", "ID Code"]
)
assert len(BNB_CSV_COLUMNS) == 45

# Category IDs read from BNB's public Browse page in BNB's package. Used
# only as a fallback if the live Browse page can't be read.
BNB_FALLBACK_CATEGORIES = {"AA": "311154", "BB": "833558", "CC": "1473791"}
_BNB_SALES_CACHE: Dict[str, Any] = {"at": 0.0, "sales": []}
_MONTHS = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY",
           "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"]


def bnb_norm_sale(name: str) -> str:
    """'November 12~ bb  sale' -> 'NOVEMBER 12 ~ BB SALE' so typed names
    match the names on BNB's Browse page."""
    s = re.sub(r"\s*~\s*", " ~ ", (name or "").upper())
    return re.sub(r"\s+", " ", s).strip()


def bnb_parse_sale(name: str) -> Dict[str, str]:
    """Pull the sale letters and sale date out of a sale name like
    'NOVEMBER 12 ~ BB SALE'. Year is not in the name: use this year, or
    next year if that date is more than 60 days in the past (a January
    sale built in December)."""
    s = bnb_norm_sale(name)
    out = {"name": s, "letters": "", "end": "", "start": "", "year_guessed": ""}
    m = re.search(r"~\s*([A-Z]{1,3})\s+SALE", s)
    if m:
        out["letters"] = m.group(1)
    m = re.match(r"([A-Z]+)\.?\s+(\d{1,2})", s)
    if m:
        mon = next((i + 1 for i, full in enumerate(_MONTHS)
                    if full.startswith(m.group(1)[:3]) and len(m.group(1)) >= 3), 0)
        if mon:
            today = datetime.now()
            try:
                d = datetime(today.year, mon, int(m.group(2)), 21, 0, 0)
                if (today - d).days > 60:
                    d = d.replace(year=today.year + 1)
                out["end"] = bnb_fmt_dt(d)
                out["start"] = bnb_fmt_dt((d - timedelta(days=7)).replace(hour=22, minute=0))
                out["year_guessed"] = str(d.year)
            except ValueError:
                pass
    return out


def bnb_fmt_dt(t: datetime) -> str:
    """RainWorx format: M/D/YYYY h:mm:ss PM (no leading zeros)."""
    return f"{t.month}/{t.day}/{t.year} {t.strftime('%I:%M:%S %p').lstrip('0')}"


def bnb_parse_dt(s: str) -> Optional[datetime]:
    s = re.sub(r"\s+", " ", (s or "").strip().upper())
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %I:%M %p", "%m/%d/%Y %I %p"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# v26.22.0: AI mistake check (BNB Sale Builder).
# ---------------------------------------------------------------------------
# Runs AFTER the sale is built, BEFORE the ZIP. It only REPORTS problems.
# It never changes, removes, merges or reorders rows or photos. The browser
# shows each note on the row it belongs to, and the notes are copied into
# CHECK-THIS.txt in the ZIP.
#   mode=sheet  : one sheet file (image or PDF) + the typed rows from it.
#                 The AI compares the handwriting to the typed rows.
#   mode=photos : up to 10 rows, each with its main photo. The AI says if a
#                 photo clearly shows something different from the typed
#                 description.

_BNB_CHECK_SHEET_PROMPT = (
    "You are double-checking a typed copy of a handwritten estate-auction intake sheet.\n"
    "The image(s) are the handwritten sheet. Below is the typed list, one row per line, "
    "formatted as  ROW n | LOT number | LOCATION code | DESCRIPTION.\n\n"
    "Compare every typed row against the handwriting and report ONLY real mistakes:\n"
    "- a lot number that does not match the handwriting\n"
    "- a word or number in the description that was misread, left out, or added\n"
    "- quantities, sizes, brands, model numbers or dates that differ\n"
    "- a typed row that is not on the sheet, or two sheet rows that were combined\n"
    "- a handwritten row that has NO typed row at all (put these in missing_rows)\n\n"
    "Do NOT report: capital letters, spelling fixes, punctuation, abbreviations written out, "
    "words in a different but equivalent order, crossed-out writing that was correctly left out, "
    "or the office-use columns. If you are not sure, do not report it.\n\n"
    "Answer with JSON only, in this shape:\n"
    '{"problems": [{"row": 3, "issue": "short plain explanation", "sheet_says": "what the handwriting says"}], '
    '"missing_rows": [{"sheet_says": "what the handwriting says"}]}\n'
    'Use {"problems": [], "missing_rows": []} if everything matches.\n\n'
    "TYPED ROWS:\n"
)

_BNB_CHECK_PHOTO_PROMPT = (
    "These are photos from an estate auction. Each photo is labeled PHOTO n and has the typed "
    "description of the lot it was assigned to. Photos can be close-ups, partial views, a box of "
    "mixed items, or taken from odd angles, and that is fine.\n\n"
    "Report ONLY clear problems:\n"
    "- the photo plainly shows a different kind of item than the description\n"
    "- the description states a color, count or material that the photo clearly contradicts\n"
    "If the photo could reasonably be the described item, do not report it. If you are not sure, "
    "do not report it.\n\n"
    "Answer with JSON only, in this shape:\n"
    '{"problems": [{"photo": 2, "issue": "short plain explanation of what the photo shows"}]}\n'
    'Use {"problems": []} if nothing is clearly wrong.\n\n'
)


def _bnb_check_parse(raw: str) -> Dict[str, Any]:
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw)
    try:
        out = json.loads(raw)
        return out if isinstance(out, dict) else {}
    except Exception:
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                return {}
    return {}


def _bnb_shrink_for_check(raw: bytes, max_side: int = 2000) -> tuple:
    """Return (jpeg_bytes, 'image/jpeg'), shrinking big phone photos so the
    request stays small. Falls back to the original bytes if PIL can't read it."""
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img = img.convert("RGB")
            img.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85)
            return buf.getvalue(), "image/jpeg"
    except Exception:
        return raw, "image/jpeg"


@app.post("/api/bnb-check")
async def bnb_check(
    mode: str = Form(...),
    rows_json: str = Form(...),
    sheet: Optional[UploadFile] = File(None),
    photos: List[UploadFile] = File([]),
):
    try:
        rows = json.loads(rows_json)
        if not isinstance(rows, list):
            raise ValueError("rows_json must be a list")
    except Exception as e:
        raise HTTPException(400, f"bad rows_json: {e}")
    if not _AI_KEY:
        raise HTTPException(503, "No AI key is set on the server.")

    flags: List[Dict[str, str]] = []
    missing: List[str] = []

    async with bind_client_for_build():
        if mode == "sheet":
            if sheet is None:
                raise HTTPException(400, "sheet file is required for mode=sheet")
            raw = await sheet.read()
            name = (sheet.filename or "").lower()
            ctype = (sheet.content_type or "").lower()
            pages: List[tuple] = []
            if name.endswith(".pdf") or ctype == "application/pdf":
                for pb in render_pdf_pages(raw, dpi=150):
                    if not is_blank_image(pb):
                        pages.append(_bnb_shrink_for_check(pb))
            else:
                pages.append(_bnb_shrink_for_check(raw))
            pages = pages[:8]
            if not pages:
                raise HTTPException(400, "Sheet appears blank.")
            lines = []
            for i, r in enumerate(rows, start=1):
                lines.append(f"ROW {i} | LOT {r.get('item_num','')} | LOCATION {r.get('lot_code','') or '-'} | {r.get('description','')}")
            content: List[Dict[str, Any]] = [{"type": "text", "text": _BNB_CHECK_SHEET_PROMPT + "\n".join(lines)}]
            for pb, mt in pages:
                b64 = base64.standard_b64encode(pb).decode("utf-8")
                content.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{b64}", "detail": "high"}})
            resp = await _openai_with_retry(
                lambda: _current_client.get().chat.completions.create(
                    model="gpt-4o",
                    messages=[{"role": "user", "content": content}],
                    max_tokens=3000,
                    response_format={"type": "json_object"},
                ),
                op_name="bnb_check_sheet",
            )
            out = _bnb_check_parse(resp.choices[0].message.content or "")
            for pr in out.get("problems") or []:
                try:
                    n = int(pr.get("row"))
                except Exception:
                    continue
                if 1 <= n <= len(rows):
                    note = str(pr.get("issue") or "").strip()
                    says = str(pr.get("sheet_says") or "").strip()
                    if says:
                        note = f"{note} (sheet looks like: {says})" if note else f"sheet looks like: {says}"
                    if note:
                        flags.append({"row_key": str(rows[n - 1].get("row_key", "")), "kind": "sheet", "note": note[:300]})
            for mr in out.get("missing_rows") or []:
                says = str((mr or {}).get("sheet_says") or "").strip() if isinstance(mr, dict) else str(mr)
                if says:
                    missing.append(says[:200])
        elif mode == "photos":
            if not photos:
                return JSONResponse({"flags": [], "missing_rows": [], "checked": 0})
            rows = rows[:10]
            content = [{"type": "text", "text": _BNB_CHECK_PHOTO_PROMPT}]
            used: List[Dict[str, Any]] = []
            for i, (r, ph) in enumerate(zip(rows, photos), start=1):
                pb, mt = _bnb_shrink_for_check(await ph.read(), max_side=768)
                b64 = base64.standard_b64encode(pb).decode("utf-8")
                content.append({"type": "text", "text": f"PHOTO {i} - typed description: {r.get('description','')}"})
                content.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{b64}", "detail": "low"}})
                used.append(r)
            resp = await _openai_with_retry(
                lambda: _current_client.get().chat.completions.create(
                    model="gpt-4o",
                    messages=[{"role": "user", "content": content}],
                    max_tokens=1200,
                    response_format={"type": "json_object"},
                ),
                op_name="bnb_check_photos",
            )
            out = _bnb_check_parse(resp.choices[0].message.content or "")
            for pr in out.get("problems") or []:
                try:
                    n = int(pr.get("photo"))
                except Exception:
                    continue
                if 1 <= n <= len(used):
                    note = str(pr.get("issue") or "").strip()
                    if note:
                        flags.append({"row_key": str(used[n - 1].get("row_key", "")), "kind": "photo",
                                      "note": f"photo may not match: {note}"[:300]})
            rows = used
        else:
            raise HTTPException(400, "mode must be sheet or photos")

    return JSONResponse({"flags": flags, "missing_rows": missing, "checked": len(rows)})


# ---------------- v26.24.0: AI fills in missing divider cards ----------------
# Only used when a sale has FEWER photo groups than lots (a divider card was
# forgotten or could not be read). The browser sends one QR group at a time
# (the photos between two cards, in order) plus the next few lot
# descriptions. The AI says where a different item starts. It never removes
# or reorders photos; the browser decides which breaks to use and flags them.
_BNB_CARD_PROMPT = (
    "These photos come from an auction intake. Photos are taken IN ORDER, lot by lot, following the "
    "sheet. Between lots the photographer shoots a DIVIDER CARD: a small white printed card with one "
    "black QR code on it, often inside a clear plastic sleeve, lying on a gray table or against a wall. "
    "A divider card photo shows ONLY the card and the background, with no item for sale. It may be "
    "blurry, tilted, far away or have glare. Ignore any watermark text like 'BNB ONLINE AUCTION - FREMONT'.\n"
    "A photo of an ITEM that happens to have a QR code, barcode or label on it is NOT a divider card. "
    "Boxes, papers, signs, books and electronics are NOT divider cards.\n"
    "Each CASE below has the QUESTION photo, plus the photo taken just BEFORE it and just AFTER it when "
    "there is one, and the sheet descriptions of the lot being photographed and the next lot. Use "
    "everything: a divider card usually sits where the item changes from the current lot to the next "
    "lot. But the QUESTION photo itself must look like a divider card to say yes.\n"
    "Reply with JSON only: {\"cases\": [{\"case\": <number>, \"is_card\": true or false, "
    "\"confidence\": <0-100>, \"reason\": \"<few words>\"}]}."
)


@app.post("/api/bnb-is-card")
async def bnb_is_card(
    cases_json: str = Form(...),
    photos: List[UploadFile] = File([]),
):
    """v26.26.0: the AI looks at a photo whose QR code did not scan, with the
    photos next to it and the lot descriptions, and says if it is a divider
    card. cases_json: [{"parts": ["before","question","after"], "lot_now":
    {"lot","description"}, "lot_next": {...}}]; photos are sent in the same
    order as the parts, case after case."""
    try:
        cases = json.loads(cases_json)
        if not isinstance(cases, list):
            raise ValueError("cases_json must be a list")
    except Exception as e:
        raise HTTPException(400, f"bad cases_json: {e}")
    if not _AI_KEY:
        raise HTTPException(503, "No AI key is set on the server.")
    cases = cases[:5]
    content: List[Dict[str, Any]] = [{"type": "text", "text": _BNB_CARD_PROMPT}]
    pi = 0
    used = 0
    for ci, c in enumerate(cases, start=1):
        parts = [x for x in (c.get("parts") or []) if x in ("before", "question", "after")][:3]
        if "question" not in parts or pi + len(parts) > len(photos):
            break
        now = c.get("lot_now") or {}
        nxt = c.get("lot_next") or {}
        txt = f"CASE {ci}. Lot being photographed: LOT {now.get('lot', '')}: {str(now.get('description', ''))[:200]}."
        if nxt:
            txt += f" Next lot on the sheet: LOT {nxt.get('lot', '')}: {str(nxt.get('description', ''))[:200]}."
        content.append({"type": "text", "text": txt})
        for part in parts:
            pb, mt = _bnb_shrink_for_check(await photos[pi].read(), max_side=512)
            pi += 1
            b64 = base64.standard_b64encode(pb).decode("utf-8")
            label = {"before": "photo BEFORE", "question": "QUESTION photo", "after": "photo AFTER"}[part]
            content.append({"type": "text", "text": f"CASE {ci} {label}"})
            content.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{b64}", "detail": "low"}})
        used = ci
    if not used:
        return JSONResponse({"cases": []})
    async with bind_client_for_build():
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(
                model="gpt-4o",
                messages=[{"role": "user", "content": content}],
                max_tokens=700,
                response_format={"type": "json_object"},
            ),
            op_name="bnb_is_card",
        )
    out = _bnb_check_parse(resp.choices[0].message.content or "")
    res: List[Dict[str, Any]] = []
    seen = set()
    for c in out.get("cases") or []:
        try:
            n = int(c.get("case"))
            conf = max(0, min(100, int(float(c.get("confidence", 0)))))
        except Exception:
            continue
        if 1 <= n <= used and n not in seen:
            seen.add(n)
            v = c.get("is_card")
            res.append({"case": n, "is_card": (v is True) or (str(v).strip().lower() == "true"),
                        "confidence": conf, "reason": str(c.get("reason") or "")[:120]})
    return JSONResponse({"cases": res})


_BNB_SPLIT_PROMPT = (
    "These photos were taken IN ORDER at an auction intake. A printed divider card is supposed to be "
    "photographed between lots, but some cards were forgotten, so this run of photos may show MORE THAN "
    "ONE lot back to back.\n"
    "Below are the lots that could be in these photos, in sheet order. The first photo belongs to one of "
    "the first lots on the list. Several photos of the SAME item (different angles, close-ups, labels, "
    "the bottom, the box) are ONE lot.\n"
    "Find every photo where a DIFFERENT lot starts. Only mark a break when the photo clearly shows a "
    "different item or group of items than the photo before it. Ignore any watermark text.\n"
    "Reply with JSON only: {\"breaks\": [{\"photo\": <number of the FIRST photo of the new lot, 2 or "
    "more>, \"confidence\": <0-100>, \"reason\": \"<few words>\"}]}. "
    "Use {\"breaks\": []} if every photo shows the same lot.\n\nLOTS:\n"
)


@app.post("/api/bnb-split-gaps")
async def bnb_split_gaps(
    lots_json: str = Form(...),
    photos: List[UploadFile] = File([]),
):
    try:
        lots = json.loads(lots_json)
        if not isinstance(lots, list):
            raise ValueError("lots_json must be a list")
    except Exception as e:
        raise HTTPException(400, f"bad lots_json: {e}")
    if not _AI_KEY:
        raise HTTPException(503, "No AI key is set on the server.")
    photos = photos[:30]
    if len(photos) < 2:
        return JSONResponse({"breaks": []})
    lines = [f"- LOT {l.get('lot', '')}: {str(l.get('description', ''))[:200]}" for l in lots[:8]]
    content: List[Dict[str, Any]] = [{"type": "text", "text": _BNB_SPLIT_PROMPT + "\n".join(lines)}]
    for i, ph in enumerate(photos, start=1):
        pb, mt = _bnb_shrink_for_check(await ph.read(), max_side=512)
        b64 = base64.standard_b64encode(pb).decode("utf-8")
        content.append({"type": "text", "text": f"PHOTO {i}"})
        content.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{b64}", "detail": "low"}})
    async with bind_client_for_build():
        resp = await _openai_with_retry(
            lambda: _current_client.get().chat.completions.create(
                model="gpt-4o",
                messages=[{"role": "user", "content": content}],
                max_tokens=800,
                response_format={"type": "json_object"},
            ),
            op_name="bnb_split_gaps",
        )
    out = _bnb_check_parse(resp.choices[0].message.content or "")
    breaks: List[Dict[str, Any]] = []
    seen = set()
    for b in out.get("breaks") or []:
        try:
            n = int(b.get("photo"))
            c = max(0, min(100, int(float(b.get("confidence", 0)))))
        except Exception:
            continue
        if 2 <= n <= len(photos) and n not in seen:
            seen.add(n)
            breaks.append({"photo": n, "confidence": c, "reason": str(b.get("reason") or "")[:120]})
    breaks.sort(key=lambda x: x["photo"])
    return JSONResponse({"breaks": breaks})


@app.get("/api/bnb-sales")
async def bnb_sales():
    """Read-only: list the current sales + category IDs from BNB's public
    Browse page (same regex as BNB's own `sales` command). Cached 10 min.
    Never changes anything on the BNB website."""
    now = time.time()
    if _BNB_SALES_CACHE["sales"] and now - _BNB_SALES_CACHE["at"] < 600:
        return {"ok": True, "source": "cache", "sales": _BNB_SALES_CACHE["sales"]}
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0"}) as c:
            r = await c.get("https://bnbonlineauction.com/Browse")
        html = r.text
        found = re.findall(
            r'href="/Browse/C(\d+)/[^"]*"[^>]*>(?:\s|<[^>]*>)*([A-Z]+ \d+ ~ ([A-Z]+) SALE)', html)
        sales, seen = [], set()
        for cid, name, letters in found:
            if cid in seen:
                continue
            seen.add(cid)
            p = bnb_parse_sale(name)
            sales.append({"name": bnb_norm_sale(name), "letters": letters, "category": cid,
                          "end": p["end"], "start": p["start"]})
        if sales:
            _BNB_SALES_CACHE.update(at=now, sales=sales)
            return {"ok": True, "source": "bnbonlineauction.com", "sales": sales}
        raise RuntimeError("no sales found on Browse page")
    except Exception as e:
        print(f"[bnb-sales] Browse read failed: {e}", flush=True)
        return {"ok": False, "source": "fallback", "error": str(e)[:200],
                "sales": [{"name": "", "letters": k, "category": v, "end": "", "start": ""}
                          for k, v in BNB_FALLBACK_CATEGORIES.items()]}


_BB_DATE = r"(?:0?[1-9]|1[0-2])/(?:2[4-9]|3[0-5]|20(?:2[4-9]|3[0-5]))"


def bnb_split_description(raw: str) -> Dict[str, Any]:
    """Clean one sheet description for BNB.

    Returns {desc, bestby, same_pics, notes_removed}:
      - (parentheses) are staff notes: removed, and reported.
      - 'SAME PICS' means this lot reuses the previous lot's photos.
      - A best-by date at the end ('8/26', '8/26 - 7/26', 'BB 8/26',
        'BEST BY 8/26') is pulled out so it can be written as
        'BEST BY 8/26. QUALITY GUARANTEED.' Only month/year dates with
        a year 24-35 count, so fractions like 3/4 or 5/16 are left alone.
    """
    s = (raw or "").upper()
    same_pics = bool(re.search(r"SAME\s*PICS?", s))
    notes = re.findall(r"\(([^)]*)\)", s)
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"SAME\s*PICS?", " ", s)
    s = re.sub(r"\bQUALITY\s+GUARANTEED\b\.?", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .,-")
    bestby = ""
    m = re.search(rf"(?:\b(?:BEST\s*BY|BB|EXP)\s*:?\s*)?({_BB_DATE}(?:\s*(?:-|TO|&|,)\s*{_BB_DATE})*)\s*$", s)
    if m and (m.start() > 0):
        bestby = re.sub(r"\s*-\s*", " - ", m.group(1)).strip()
        s = s[:m.start()].strip(" .,-")
    return {"desc": s, "bestby": bestby, "same_pics": same_pics,
            "notes_removed": [n.strip() for n in notes if n.strip()]}


def bnb_title(lot: str, letters: str, location: str, desc: str) -> Tuple[str, bool]:
    """ALL CAPS, no punctuation (& -> AND), max 80 chars. Returns
    (title, was_cut)."""
    clean = re.sub(r"[^A-Z0-9 &]", "", desc.upper()).replace("&", " AND ")
    clean = re.sub(r"\s+", " ", clean).strip()
    loc = re.sub(r"[^A-Z0-9]", "", (location or "").upper())
    full = f"{lot}{letters}{loc} {clean}".strip()
    return full[:80].rstrip(), len(full) > 80


# ---------------- Google Drive (only if set up on Render) ----------------
# Needs three Render environment variables (never pasted in chat):
#   GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN
# A refresh token from the Google account that owns the photos is used
# (not a service account: service accounts have no Drive storage of
# their own, so uploads into a normal Drive fail).
def bnb_drive_configured() -> bool:
    return all(os.environ.get(k) for k in
               ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN"))


async def _drive_token(c: httpx.AsyncClient) -> str:
    r = await c.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
        "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"],
        "grant_type": "refresh_token",
    })
    if r.status_code != 200:
        raise RuntimeError(f"Google sign-in failed ({r.status_code}): {r.text[:200]}")
    return r.json()["access_token"]


async def bnb_drive_upload(folder_name: str, files: List[Tuple[str, str]]) -> Dict[str, Any]:
    """Upload [(name, disk_path)] into a new Drive folder shared 'anyone
    with the link - viewer'. Returns {folder_id, ids:{name:id}, failed:[...]}."""
    out: Dict[str, Any] = {"folder_id": "", "ids": {}, "failed": []}
    async with httpx.AsyncClient(timeout=120) as c:
        tok = await _drive_token(c)
        H = {"Authorization": f"Bearer {tok}"}
        r = await c.post("https://www.googleapis.com/drive/v3/files", headers=H,
                         json={"name": folder_name, "mimeType": "application/vnd.google-apps.folder"})
        if r.status_code != 200:
            raise RuntimeError(f"Drive folder create failed ({r.status_code}): {r.text[:200]}")
        fid = r.json()["id"]
        out["folder_id"] = fid
        r = await c.post(f"https://www.googleapis.com/drive/v3/files/{fid}/permissions",
                         headers=H, json={"role": "reader", "type": "anyone"})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Drive sharing failed ({r.status_code}): {r.text[:200]}")

        sem = asyncio.Semaphore(4)

        async def _one(name: str, path: str):
            ctype = "image/png" if name.lower().endswith(".png") else "image/jpeg"
            meta = json.dumps({"name": name, "parents": [fid]})
            for attempt in range(5):
                async with sem:
                    with open(path, "rb") as fh:
                        data = fh.read()
                    files_part = {
                        "metadata": ("metadata", meta, "application/json; charset=UTF-8"),
                        "file": (name, data, ctype),
                    }
                    try:
                        rr = await c.post(
                            "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id",
                            headers=H, files=files_part)
                    except Exception as e:
                        rr = None
                        err = str(e)
                if rr is not None and rr.status_code == 200:
                    out["ids"][name] = rr.json()["id"]
                    return
                err = f"{rr.status_code if rr is not None else 'net'} {rr.text[:120] if rr is not None else err}"
                await asyncio.sleep(2 ** attempt)  # rate limit / hiccup: back off and retry
            out["failed"].append(f"{name}: {err}")
            print(f"[bnb-drive] upload failed {name}: {err}", flush=True)

        await asyncio.gather(*[_one(n, p) for n, p in files])
    return out


def bnb_drive_link(file_id: str, name: str) -> str:
    return f"https://drive.usercontent.google.com/download?id={file_id}&export=view&f={name}"


async def bnb_test_links(urls: List[str]) -> List[str]:
    """Every link must return an image before the CSV is delivered.
    Returns the list of links that did NOT."""
    bad: List[str] = []
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
        async def _t(u: str):
            async with sem:
                for attempt in range(3):
                    try:
                        r = await c.get(u)
                        if r.status_code == 200 and "image" in r.headers.get("content-type", ""):
                            return
                    except Exception:
                        pass
                    await asyncio.sleep(1 + attempt * 2)
                bad.append(u)
        await asyncio.gather(*[_t(u) for u in urls])
    return bad


# ---------------- v26.23.0: Drop N Copy holds the BNB photos itself ----------------
# RainWorx needs every Image column to be a public web link to the photo.
# Instead of Google Drive, Drop N Copy can keep each sale's photos on a
# Render storage disk and hand out links like
#     https://dropncopy.com/p/2026-12-07-m-sale-Xk3f9QpL2a/2731-1.jpg
# The random part of the folder name means nobody can guess other sales.
# Photos are deleted automatically after BNB_PHOTO_DAYS (default 90 days).
# Turn on by adding a Render disk mounted at /var/data and setting
#     BNB_PHOTO_DIR = /var/data/bnb-photos
# If BNB_PHOTO_DIR is not set, nothing changes (Drive or file names, as before).
import secrets as _secrets

BNB_PHOTO_DIR = (os.environ.get("BNB_PHOTO_DIR") or "").strip()
try:
    BNB_PHOTO_DAYS = max(1, int(os.environ.get("BNB_PHOTO_DAYS") or "90"))
except ValueError:
    BNB_PHOTO_DAYS = 90
PUBLIC_BASE_URL = (os.environ.get("PUBLIC_BASE_URL") or "https://dropncopy.com").strip().rstrip("/")
_BNB_FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{5,120}$")
_BNB_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,120}\.(jpe?g|png|webp|gif)$", re.I)
_bnb_last_cleanup = 0.0


def _bnb_on_real_disk(path: str) -> bool:
    """True when the folder sits on a mounted disk (not the temporary
    server storage that is wiped on every restart)."""
    if (os.environ.get("BNB_PHOTO_ALLOW_ANY_DIR") or "") == "1":
        return True  # local testing only
    p = os.path.abspath(path)
    while p and p != "/":
        if os.path.ismount(p):
            return True
        p = os.path.dirname(p)
    return False


def bnb_store_configured() -> bool:
    if not BNB_PHOTO_DIR or not _bnb_on_real_disk(BNB_PHOTO_DIR):
        return False
    try:
        os.makedirs(BNB_PHOTO_DIR, exist_ok=True)
        return os.access(BNB_PHOTO_DIR, os.W_OK)
    except Exception:
        return False


def bnb_store_cleanup(force: bool = False) -> int:
    """Delete sale photo folders older than BNB_PHOTO_DAYS. Returns how many."""
    global _bnb_last_cleanup
    if not bnb_store_configured():
        return 0
    now = time.time()
    if not force and now - _bnb_last_cleanup < 3600:
        return 0
    _bnb_last_cleanup = now
    cutoff = now - BNB_PHOTO_DAYS * 86400
    removed = 0
    try:
        for name in os.listdir(BNB_PHOTO_DIR):
            path = os.path.join(BNB_PHOTO_DIR, name)
            if not os.path.isdir(path):
                continue
            created = None
            try:
                with open(os.path.join(path, ".created")) as fh:
                    created = float(fh.read().strip())
            except Exception:
                created = os.path.getmtime(path)
            if created < cutoff:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
                print(f"[bnb-store] deleted old photos: {name}", flush=True)
    except Exception as e:
        print(f"[bnb-store] cleanup error: {e}", flush=True)
    return removed


def bnb_store_info() -> Dict[str, Any]:
    if BNB_PHOTO_DIR and not _bnb_on_real_disk(BNB_PHOTO_DIR):
        return {"configured": False, "problem": "BNB_PHOTO_DIR is not on a Render disk"}
    if not bnb_store_configured():
        return {"configured": False}
    try:
        du = shutil.disk_usage(BNB_PHOTO_DIR)
        sales = [n for n in os.listdir(BNB_PHOTO_DIR) if os.path.isdir(os.path.join(BNB_PHOTO_DIR, n))]
        return {"configured": True, "days": BNB_PHOTO_DAYS, "sales": len(sales),
                "free_gb": round(du.free / 1e9, 2), "total_gb": round(du.total / 1e9, 2)}
    except Exception as e:
        return {"configured": True, "error": str(e)[:120]}


def bnb_store_save(sale_slug: str, pdir: str, files: List[str]) -> Tuple[str, Dict[str, str]]:
    """Copy the renamed photos into a new random folder. Returns (folder, {file: link})."""
    need = sum(os.path.getsize(os.path.join(pdir, fn)) for fn in files)
    free = shutil.disk_usage(BNB_PHOTO_DIR).free
    if free < need * 1.5 + 200 * 1024 * 1024:
        raise RuntimeError(f"photo disk is almost full ({free / 1e9:.1f} GB free)")
    stamp = datetime.now().strftime("%Y-%m-%d")
    folder = f"{stamp}-{sale_slug[:60]}-{_secrets.token_urlsafe(9).replace('_', 'x').replace('-', 'y')}"
    dest = os.path.join(BNB_PHOTO_DIR, folder)
    os.makedirs(dest)
    with open(os.path.join(dest, ".created"), "w") as fh:
        fh.write(str(time.time()))
    links: Dict[str, str] = {}
    for fn in files:
        if not _BNB_FILE_RE.match(fn):
            continue
        shutil.copyfile(os.path.join(pdir, fn), os.path.join(dest, fn))
        links[fn] = f"{PUBLIC_BASE_URL}/p/{folder}/{fn}"
    return folder, links


@app.get("/p/{folder}/{name}")
def bnb_public_photo(folder: str, name: str):
    """Public photo link for RainWorx. Only serves real photo files from the
    photo disk; anything else is a plain 404."""
    if not bnb_store_configured() or not _BNB_FOLDER_RE.match(folder) or not _BNB_FILE_RE.match(name):
        raise HTTPException(404, "Not found")
    path = os.path.join(BNB_PHOTO_DIR, folder, name)
    if not os.path.isfile(path):
        raise HTTPException(404, "Not found")
    ext = name.rsplit(".", 1)[-1].lower()
    mt = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}[ext]
    return FileResponse(path, media_type=mt, headers={"Cache-Control": "public, max-age=86400"})


@app.post("/api/bnb-zip")
async def bnb_zip(
    sale_name: str = Form(""),
    category: str = Form(""),
    start_dt: str = Form(""),
    end_dt: str = Form(""),
    stagger_every: int = Form(30),
    id_code: str = Form(""),
    items_json: str = Form(...),
    photo_map_json: str = Form(...),
    photos: List[UploadFile] = File(default=[]),
):
    """Build a RainWorx import ZIP for BNB:
       RainWorx-Import.csv   - exact 45-column template
       CHECK-THIS.txt        - what to double-check before Validate
       photos/LOT-N.jpg      - renamed photos (included when Drive links
                               are not set up or any link failed)
    """
    try:
        items = json.loads(items_json)
        photo_map = json.loads(photo_map_json)  # {filename: row_key or item_num}
    except Exception as e:
        raise HTTPException(400, f"Bad JSON: {e}")
    if not items:
        raise HTTPException(400, "No items provided.")

    sale = bnb_parse_sale(sale_name)
    letters = sale["letters"]
    if not letters:
        raise HTTPException(400, "Sale name needs the sale letters, like 'NOVEMBER 12 ~ BB SALE'.")
    category = re.sub(r"\D", "", category or "") or BNB_FALLBACK_CATEGORIES.get(letters, "")
    if not category:
        raise HTTPException(400, "Missing the Category ID for this sale.")
    end0 = bnb_parse_dt(end_dt) or bnb_parse_dt(sale["end"])
    if not end0:
        raise HTTPException(400, "Missing or unreadable closing time (example: 11/19/2026 9:00:00 PM).")
    start0 = bnb_parse_dt(start_dt) or bnb_parse_dt(sale["start"])
    start_str = bnb_fmt_dt(start0) if start0 else ""

    # Duplicate lot numbers: BNB's rule is STOP, never guess.
    nums = [str(it.get("item_num", "")).strip() for it in items]
    dups = sorted({n for n in nums if n and nums.count(n) > 1})
    if dups:
        raise HTTPException(400, f"Duplicate lot numbers: {', '.join(dups)}. Fix them on the review screen first.")

    print(f"[bnb-zip] items={len(items)} photos={len(photos)} sale='{sale['name']}' cat={category} end={bnb_fmt_dt(end0)}", flush=True)

    # Photos keyed by row (same keying the J&J export uses).
    by_key: Dict[str, List[UploadFile]] = {}
    for p in photos:
        k = photo_map.get(p.filename or "")
        if k:
            by_key.setdefault(str(k), []).append(p)

    work = tempfile.mkdtemp(prefix="bnbzip-")
    try:
        pdir = os.path.join(work, "photos")
        os.makedirs(pdir)
        rows: List[Dict[str, str]] = []
        lot_files: List[List[str]] = []  # per row: [LOT-1.jpg, ...]
        check: List[str] = []
        prev_saved: List[str] = []
        bestby_count = 0
        for idx, it in enumerate(items):
            lot = str(it.get("item_num", "")).strip()
            key = str(it.get("_row_key") or lot)
            info = bnb_split_description(str(it.get("description", "")))
            desc = info["desc"]
            if not desc or desc == "[ADD DESCRIPTION HERE]":
                check.append(f"{lot}: NO DESCRIPTION. Type one in before importing.")
                desc = ""
            if info["notes_removed"]:
                check.append(f"{lot}: removed staff note(s) in parentheses: {'; '.join(info['notes_removed'])}")
            if info["bestby"]:
                bestby_count += 1
            title, cut = bnb_title(lot, letters, str(it.get("lot_code", "")), desc)
            if cut:
                check.append(f"{lot}: title was longer than 80 characters and got cut to: {title}")
            body = desc.rstrip(".") + "." if desc else ""
            if info["bestby"]:
                body += f" BEST BY {info['bestby']}. QUALITY GUARANTEED."
            ups = by_key.get(key) or by_key.get(lot) or []
            saved: List[str] = []
            for j, p in enumerate(ups[:20], start=1):
                ext = (p.filename or "x.jpg").rsplit(".", 1)[-1].lower()
                ext = "png" if ext == "png" else "jpg"
                fn = f"{lot}-{j}.{ext}"
                with open(os.path.join(pdir, fn), "wb") as fh:
                    while True:
                        b = await p.read(64 * 1024)
                        if not b:
                            break
                        fh.write(b)
                saved.append(fn)
            if len(ups) > 20:
                check.append(f"{lot}: has {len(ups)} photos, only the first 20 were used (RainWorx limit).")
            if not saved and info["same_pics"] and prev_saved:
                # SAME PICS: reuse the previous lot's photos under this lot's names.
                for j, src in enumerate(prev_saved, start=1):
                    fn = f"{lot}-{j}.{src.rsplit('.', 1)[-1]}"
                    shutil.copy(os.path.join(pdir, src), os.path.join(pdir, fn))
                    saved.append(fn)
                check.append(f"{lot}: SAME PICS, used the previous lot's photos.")
            if not saved:
                check.append(f"{lot}: NO PHOTOS.")
            else:
                prev_saved = saved
            row = {c: "" for c in BNB_CSV_COLUMNS}
            row.update({
                "Seller": "FREMONT", "Category": category, "ListingType": "Auction", "Currency": "USD",
                "Title": title, "Description": f"<p>{body}</p>" if body else "",
                "Price": "1.00", "Quantity": "1", "AcceptOffers": "False",
                "IsCustomTaxable1": "True", "BuyersPremiumApplies": "True",
                "Featured": "False", "Bold": "False", "Badge": "False", "Highlight": "False",
                "StartDTTM": start_str,
                "EndDTTM": bnb_fmt_dt(end0 + timedelta(minutes=(idx // stagger_every) if stagger_every > 0 else 0)),
                "AutoRelist": "0", "GoodTilCanceled": "False",
                "ID Code": re.sub(r"\D", "", str(it.get("sheet_seller_num") or "")) or re.sub(r"\D", "", id_code or ""),
            })
            if not row["ID Code"]:
                check.append(f"{lot}: no ID Code (the highlighted number at the top of the sheet).")
            # v26.22.0: notes from the AI mistake check (flag only, nothing changed).
            for note in ((it.get("_ai_split") or []) + (it.get("_ai_check") or []))[:6]:
                check.append(f"{lot}: AI check - {str(note)[:240]}")
            rows.append(row)
            lot_files.append(saved)

        # ---- photo links ----
        all_files = [fn for fs in lot_files for fn in fs]
        link_note = ""
        include_photos = True
        store_err = ""
        if bnb_store_configured() and all_files:
            try:
                await asyncio.to_thread(bnb_store_cleanup)
                slug0 = re.sub(r"[^A-Za-z0-9]+", "-", sale["name"]).strip("-").lower() or "bnb-sale"
                folder, links = await asyncio.to_thread(bnb_store_save, slug0, pdir, all_files)
                bad = await bnb_test_links(list(links.values()))
                for fs, row in zip(lot_files, rows):
                    for i, fn in enumerate(fs, start=1):
                        row[f"Image_{i}"] = links.get(fn, fn)
                missing = [f for f in all_files if f not in links]
                gone = (datetime.now() + timedelta(days=BNB_PHOTO_DAYS)).strftime("%m/%d/%Y")
                if missing or bad:
                    link_note = (f"PHOTO LINKS: {len(links)} photos saved on Drop N Copy. "
                                 f"{len(missing)} could not be saved, {len(bad)} links did not open as images. "
                                 f"Those rows still show a file name instead of a link. Photos are included in this ZIP.")
                    for f in missing[:50]:
                        check.append(f"photo could not be saved: {f}")
                    for u in bad[:50]:
                        check.append(f"photo link did not open: {u.rsplit('/', 1)[-1]}")
                else:
                    include_photos = False
                    link_note = (f"PHOTO LINKS: all {len(links)} photos saved on Drop N Copy and every link "
                                 f"was tested. They are deleted automatically on {gone} ({BNB_PHOTO_DAYS} days).")
                print(f"[bnb-store] saved {len(links)} photos to {folder}; bad links {len(bad)}", flush=True)
            except Exception as e:
                store_err = str(e)[:160]
                print(f"[bnb-store] failed: {e}", flush=True)
                for fs, row in zip(lot_files, rows):
                    for i, fn in enumerate(fs, start=1):
                        row[f"Image_{i}"] = fn
                link_note = (f"PHOTO LINKS NOT MADE: saving photos on Drop N Copy failed ({store_err}). "
                             f"Photos are in this ZIP. Do not import this file until the links are added.")
        elif bnb_drive_configured() and all_files:
            first, last = nums[0], nums[-1]
            folder = f"{sale['name']} {first}-{last} Lot Photos - BNB Import"
            try:
                up = await bnb_drive_upload(folder, [(fn, os.path.join(pdir, fn)) for fn in all_files])
                links = {fn: bnb_drive_link(fid, fn) for fn, fid in up["ids"].items()}
                bad = await bnb_test_links(list(links.values()))
                for fs, row in zip(lot_files, rows):
                    for i, fn in enumerate(fs, start=1):
                        row[f"Image_{i}"] = links.get(fn, fn)
                missing = [f for f in all_files if f not in links]
                if missing or bad:
                    link_note = (f"PHOTO LINKS: {len(links)} uploaded to Google Drive folder '{folder}'. "
                                 f"{len(missing)} failed to upload, {len(bad)} links did not open as images. "
                                 f"Those rows still show a file name instead of a link. Photos are included in this ZIP.")
                    for f in missing[:50]:
                        check.append(f"photo failed to upload: {f}")
                    for u in bad[:50]:
                        check.append(f"photo link did not open: {u.split('&f=')[-1]}")
                else:
                    include_photos = False
                    link_note = (f"PHOTO LINKS: all {len(links)} photos uploaded to Google Drive folder "
                                 f"'{folder}' (anyone with the link can view) and every link was tested.")
            except Exception as e:
                print(f"[bnb-zip] Drive step failed: {e}", flush=True)
                for fs, row in zip(lot_files, rows):
                    for i, fn in enumerate(fs, start=1):
                        row[f"Image_{i}"] = fn
                link_note = f"PHOTO LINKS NOT MADE: Google Drive step failed ({str(e)[:160]}). Photos are in this ZIP."
        else:
            for fs, row in zip(lot_files, rows):
                for i, fn in enumerate(fs, start=1):
                    row[f"Image_{i}"] = fn
            link_note = ("PHOTO LINKS NOT MADE: Google Drive is not set up on Drop N Copy yet. "
                         "The Image columns hold photo file names (like 2731-1.jpg) and the photos "
                         "are in the photos folder of this ZIP. RainWorx needs links, so do not import "
                         "this file until the links are added.")

        csv_buf = io.StringIO()
        w = csv.DictWriter(csv_buf, fieldnames=BNB_CSV_COLUMNS, lineterminator="\r\n")
        w.writeheader()
        w.writerows(rows)

        n_end = sorted({r["EndDTTM"] for r in rows}, key=lambda s: bnb_parse_dt(s) or end0)
        readme = [
            f"BNB SALE: {sale['name']}",
            f"Category ID: {category}",
            f"Lots: {len(rows)}  ({nums[0]} to {nums[-1]})",
            f"Opens (StartDTTM): {start_str or '(blank)'}",
            f"Closes (EndDTTM): {n_end[0]} to {n_end[-1]} (+1 minute every {stagger_every} lots)",
            f"Year used: {end0.year}" + ("  <- check this" if sale['year_guessed'] and not end_dt else ""),
            f"Best-by dates found on {bestby_count} of {len(rows)} lots (added as 'BEST BY ... QUALITY GUARANTEED.')",
            "",
            link_note,
            "",
            "THINGS TO CHECK",
            "===============",
        ] + ([f"- {c}" for c in check] or ["- Nothing flagged."]) + [
            "",
            "Run Validate in RainWorx before importing.",
        ]

        slug = re.sub(r"[^A-Za-z0-9]+", "-", sale["name"]).strip("-").lower() or "bnb-sale"
        filename = f"bnb-{slug}-{len(rows)}lots.zip"
        zpath = os.path.join(work, filename)
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("RainWorx-Import.csv", csv_buf.getvalue().encode("utf-8-sig"))
            zf.writestr("CHECK-THIS.txt", "\r\n".join(readme).encode("utf-8"))
            if include_photos:
                for fn in sorted(os.listdir(pdir)):
                    zf.write(os.path.join(pdir, fn), arcname=f"photos/{fn}")
        size = os.path.getsize(zpath)
        print(f"[bnb-zip] done: {len(rows)} lots, {len(all_files)} photos, {len(check)} flags, {size/1024/1024:.1f} MB", flush=True)
        return _stream_zip_response(zpath, filename, size, lambda: shutil.rmtree(work, ignore_errors=True))
    except HTTPException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
