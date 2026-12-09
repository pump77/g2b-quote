# -*- coding: utf-8 -*-
"""메모 사진(손으로 그린 배치 스케치) 읽기.
사각형마다 적힌 광일체어 물품식별번호와 위치를 Claude에게 읽게 한다.
ANTHROPIC_API_KEY 환경변수가 있어야 동작한다."""
import base64
import io
import json
import math
import os
import threading
import time

from PIL import Image, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = "claude-opus-5-5"
MAX_EDGE, MAX_TOKENS = 2576, 4784          # Claude 4.7 이후 모델의 사진 크기 한도
PER_IP_HOUR = int(os.environ.get("SKETCH_PER_IP_HOUR") or "20")
DAILY_MAX = int(os.environ.get("SKETCH_DAILY_MAX") or "200")

_lock = threading.Lock()
_hits = {}       # ip -> [시각들]
_day = {"d": "", "n": 0}

with open(os.path.join(HERE, "kw_items.json"), encoding="utf-8") as f:
    _CAT = json.load(f)["items"]
IDS = {r[0] for r in _CAT}
CATALOG_TEXT = "\n".join("%s %s %s %dx%dx%d" % tuple(r) for r in _CAT)

SYSTEM = (
    "You read photos of hand-drawn office furniture layout sketches made by Korean customers. "
    "Each piece of furniture is drawn roughly as a rectangle (sometimes a circle or an L shape) and a "
    "product identification number (물품식별번호, usually 8 digits) is handwritten inside it or right next to it. "
    "The room walls may be drawn as a larger outer rectangle; room width/depth in mm may be written along the walls.\n\n"
    "Every valid number is one of the products in the catalog below (format: id category model WxDxH mm). "
    "Handwriting is messy, so when a written number is close to a catalog id (one or two digits misread, "
    "e.g. 1/7, 0/6, 5/6, 3/8), return the catalog id and set matched=true. Use the catalog's size to break ties: "
    "a long thin rectangle is more likely a desk or table than a chair. If you cannot read it or nothing in the "
    "catalog is plausible, return the digits you see and matched=false.\n"
    "If one rectangle has a quantity like 'x3' or '3개', still return one box (quantity is ignored).\n"
    "Return pixel coordinates in the image as given to you (origin top-left). The furniture box is the drawn "
    "rectangle itself, not just the written number. Do not return the outer room wall as furniture.\n\n"
    "CATALOG:\n" + CATALOG_TEXT
)

SCHEMA = {
    "type": "object",
    "properties": {
        "room": {
            "type": "object",
            "properties": {
                "found": {"type": "boolean"},
                "x0": {"type": "number"}, "y0": {"type": "number"},
                "x1": {"type": "number"}, "y1": {"type": "number"},
                "width_mm": {"type": "integer", "description": "written horizontal room size in mm, 0 if none"},
                "depth_mm": {"type": "integer", "description": "written vertical room size in mm, 0 if none"},
            },
            "required": ["found", "x0", "y0", "x1", "y1", "width_mm", "depth_mm"],
            "additionalProperties": False,
        },
        "boxes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "matched": {"type": "boolean"},
                    "x0": {"type": "number"}, "y0": {"type": "number"},
                    "x1": {"type": "number"}, "y1": {"type": "number"},
                },
                "required": ["id", "matched", "x0", "y0", "x1", "y1"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["room", "boxes"],
    "additionalProperties": False,
}


def enabled():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def allow(ip):
    """무료 공개 사이트이므로 한 사람이 너무 많이 쓰지 않게 막는다."""
    now = time.time()
    with _lock:
        d = time.strftime("%Y-%m-%d")
        if _day["d"] != d:
            _day["d"], _day["n"] = d, 0
        if _day["n"] >= DAILY_MAX:
            return "오늘 사진 읽기 횟수를 모두 썼습니다. 내일 다시 쓰거나 직접 사각형을 그려 주세요."
        lst = [t for t in _hits.get(ip, []) if now - t < 3600]
        if len(lst) >= PER_IP_HOUR:
            return "사진 읽기를 너무 자주 했습니다. 잠시 뒤 다시 해 주세요."
        lst.append(now)
        _hits[ip] = lst
        _day["n"] += 1
    return None


def _resized_size(width, height):
    def fits(w, h):
        return (math.ceil(w / 28) * 28 <= MAX_EDGE and math.ceil(h / 28) * 28 <= MAX_EDGE
                and math.ceil(w / 28) * math.ceil(h / 28) <= MAX_TOKENS)
    if fits(width, height):
        return width, height
    if height > width:
        h, w = _resized_size(height, width)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


def prepare(raw):
    """사진 방향을 바로잡고 Claude가 줄이지 않는 크기로 미리 줄인다. (jpeg 바이트, 가로, 세로)"""
    im = Image.open(io.BytesIO(raw))
    im = ImageOps.exif_transpose(im).convert("RGB")
    w, h = _resized_size(*im.size)
    if (w, h) != im.size:
        im = im.resize((w, h), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return b.getvalue(), w, h


def read_sketch(raw):
    import anthropic

    data, w, h = prepare(raw)
    client = anthropic.Anthropic(timeout=180, max_retries=2)
    resp = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.standard_b64encode(data).decode()}},
                {"type": "text", "text": "This image is %d x %d pixels. Find every furniture rectangle and its number." % (w, h)},
            ],
        }],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("사진을 읽지 못했습니다.")
    text = next(b.text for b in resp.content if b.type == "text")
    out = json.loads(text)

    def nx(v):
        return max(0.0, min(1.0, float(v) / w))

    def ny(v):
        return max(0.0, min(1.0, float(v) / h))

    boxes = []
    for b in out.get("boxes", [])[:200]:
        bid = "".join(ch for ch in str(b.get("id", "")) if ch.isdigit())[:12]
        x0, x1 = sorted((nx(b["x0"]), nx(b["x1"])))
        y0, y1 = sorted((ny(b["y0"]), ny(b["y1"])))
        if x1 - x0 < 0.003 or y1 - y0 < 0.003:
            continue
        boxes.append({"id": bid, "known": bid in IDS, "x0": x0, "y0": y0, "x1": x1, "y1": y1})
    room = out.get("room") or {}
    res = {"boxes": boxes}
    if room.get("found"):
        rx0, rx1 = sorted((nx(room["x0"]), nx(room["x1"])))
        ry0, ry1 = sorted((ny(room["y0"]), ny(room["y1"])))
        if rx1 - rx0 > 0.05 and ry1 - ry0 > 0.05:
            res["room"] = {"x0": rx0, "y0": ry0, "x1": rx1, "y1": ry1}
    if 1000 <= int(room.get("width_mm") or 0) <= 100000:
        res["W"] = int(room["width_mm"])
    if 1000 <= int(room.get("depth_mm") or 0) <= 100000:
        res["D"] = int(room["depth_mm"])
    return res
