# -*- coding: utf-8 -*-
"""내역서 줄(예: "LF-12/[퍼시스]CHA4300A,680(W)X560(D)X990(H)")을 읽어
나라장터 쇼핑몰(없으면 제조사 홈페이지)에서 같은 제품을 찾는다.
확실히 같은 제품이라고 볼 수 있을 때만 결과를 돌려주고, 아니면 None."""
import html
import io
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import g2b_lookup

UA = g2b_lookup.UA

# ───────────────────────── 내역서 한 줄 읽기 ─────────────────────────

_LB = r"(?<![0-9A-Za-z\-.])"
_DIM = r"(\d+(?:\.\d+)?)\s*(?:mm)?\s*(?:\(\s*([WDHLTØΦφ])\s*\)|([WDHL])(?![A-Za-z]))?"
_SEP = r"\s*[xX×*＊]\s*"
DIMS_RE = re.compile(_LB + _DIM + _SEP + _DIM + r"(?:" + _SEP + _DIM + r")?")
# W1000×D800×H1800 처럼 글자가 앞에 오는 모양
DIMS_PRE_RE = re.compile(r"(?<![A-Za-z])[WL]\s*(\d+)" + _SEP + r"[DW]\s*(\d+)(?:" + _SEP + r"H\s*(\d+))?")
THOUSANDS_RE = re.compile(r"(?:(?<![0-9A-Za-z\-])|(?<=(?<![A-Za-z])[WDHLwdhl]))(\d{1,2}),(\d{3})(?![\d])")
CODE_RE = re.compile(r"^\s*([A-Za-z]{1,4}\s*-\s*\d{1,4}(?:-\d+)?)\s*[/.)\]:]\s*")
MODEL_RE = re.compile(r"(?<![A-Za-z0-9\-])((?:[A-Za-z0-9]+-)*[A-Za-z]{1,6}[-_]?\d{2,}[A-Za-z0-9\-_]*|\d{2,}[A-Za-z]{1,4}\d*[A-Za-z0-9\-_]*)")


def _n(s):
    return str(int(float(s.replace(",", "")))) if "." not in s else s.replace(",", "")


def parse_dims(text):
    """'1000(W)*800(D)*1,800(H)' → '1000×800×1800' (없으면 '')."""
    m = DIMS_PRE_RE.search(text)
    if m:
        nums = [g for g in m.groups() if g]
        return "×".join(_n(x) for x in nums), m.span()
    m = DIMS_RE.search(text)
    if m:
        g = m.groups()
        nums = [g[0], g[3]] + ([g[6]] if g[6] else [])
        return "×".join(_n(x) for x in nums), m.span()
    return "", None


def norm(s):
    return re.sub(r"[^0-9A-Z가-힣]", "", str(s or "").upper())


def parse_line(line):
    """내역서 한 줄 → {code, brand, name, models, spec, qty, raw}. 품목이 아니면 None."""
    raw = line.strip()
    if not raw:
        return None
    cells = [c.strip() for c in re.split(r"\t", raw) if c.strip()]
    # 엑셀에서 붙여넣으면 칸이 탭으로 나뉜다: 품번 칸, 글자 칸(품명·규격), 단위 칸, 숫자 칸(수량·금액)을 나눠 본다
    code, qty = "", 0
    if len(cells) > 1:
        texts, seen_text = [], False
        for c in cells:
            if re.fullmatch(r"[A-Za-z]{1,4}\s*-\s*\d{1,4}(?:-\d+)?", c) and not seen_text:
                code = re.sub(r"\s", "", c).upper()
            elif re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", c):
                if seen_text and not qty:
                    qty = int(c.replace(",", ""))
            elif re.fullmatch(r"(?i)EA|개|대|조|SET|세트|식|M|M2|㎡|본|매|장", c):
                pass
            elif re.search(r"[A-Za-z가-힣]", c) or DIMS_RE.search(c) or DIMS_PRE_RE.search(c):
                if not qty:
                    texts.append(c)
                    seen_text = True
        text = ", ".join(texts)
    else:
        text = cells[0] if cells else raw
        m = re.search(r"\s(\d{1,4})\s*(?:EA|개|대|조|SET|세트|식)?\s*$", text, re.I)
        if m and not DIMS_RE.search(text[m.start():]):
            qty = int(m.group(1))
            text = text[:m.start()].rstrip()
    m = CODE_RE.match(text)
    if m:
        code = re.sub(r"\s", "", m.group(1)).upper()
        text = text[m.end():]
    brand = ""
    m = re.match(r"\s*[\[【(]\s*([^\]】)]{1,30})\s*[\]】)]\s*", text)
    if m:
        brand = m.group(1).strip()
        text = text[m.end():]
    text = THOUSANDS_RE.sub(r"\1\2", text)  # 1,800 → 1800 (단, CH09,570 처럼 모델명 끝 숫자는 그대로)
    spec, span = parse_dims(text)
    body = (text[:span[0]] + " " + text[span[1]:]) if span else text
    body = re.sub(r"(\s*,\s*)+", ", ", body).strip(" ,")
    name = body
    head, _, rest = body.partition(", ")
    if span and not rest and span[0] > 0:
        # '책장#1 L1760*W330*H2400 PT-01..' 처럼 쉼표 없이 이어진 경우: 치수 앞은 품명, 뒤는 마감
        head, rest = text[:span[0]].strip(" ,"), text[span[1]:].strip(" ,")
    models, models_raw = [], []
    plain = re.sub(r"\([^)]*\)", lambda m: " " * len(m.group(0)), body)  # 괄호 안(색상·옵션)은 모델명으로 보지 않음
    for mm in MODEL_RE.finditer(plain):
        tok = mm.group(1).upper().strip("-_")
        if re.fullmatch(r"\d+(MM|CM|M|EA|인|인용|단|칸)?", tok):
            continue
        models.append(tok)
        rm = re.match(r"\s*\([^)]{1,12}\)", body[mm.end():])
        models_raw.append(body[mm.start():mm.end() + (rm.end() if rm else 0)].strip())
    if not (models or re.search(r"[가-힣A-Za-z]{2,}", name)):
        return None
    group = re.sub(r"\s*#[\d\-]+", "", head).strip() + "|" + re.sub(r"\s", "", rest)
    return {"code": code, "brand": brand, "name": name, "head": head, "rest": rest, "group": group,
            "models": models, "models_raw": models_raw, "spec": spec,
            "qty": qty or 1, "raw": raw}


# ───────────────────────── 나라장터에서 찾기 ─────────────────────────

def _base_model(code):
    """CRN114N(WW) → CRN114N, CH0029MF(451A) → CH0029MF (색상·옵션 괄호 떼기)"""
    return re.sub(r"\(.*?\)", "", code).strip()


def _model_match(want, have):
    w, h = norm(_base_model(want)), norm(_base_model(have))
    if not w or not h or len(w) < 4:
        return False
    return w == h or (h.startswith(w) and len(h) - len(w) <= 2) or (w.startswith(h) and len(h) >= 5 and len(w) - len(h) <= 2)


def _same_spec(a, b):
    if not a or not b:
        return False
    na = [int(float(x)) for x in a.split("×")]
    nb = [int(float(x)) for x in b.split("×")]
    return len(na) == len(nb) and all(abs(x - y) <= 10 for x, y in zip(na, nb))


def _brand_match(brand, item):
    b = norm(brand)
    if not b:
        return True
    hay = norm(item.get("maker")) + "|" + norm(item.get("company"))
    return b in hay or any(len(p) >= 2 and p in hay for p in re.split(r"[^0-9A-Z가-힣]+", brand.upper()) if len(norm(p)) >= 3)


def find_g2b(p):
    """모델명이 정확히 같은 나라장터 제품을 찾는다. 치수까지 같으면 그 제품을, 아니면 가장 가까운 것을."""
    for model in p["models"]:
        try:
            rows = g2b_lookup.search(_base_model(model), per_page=50)
        except Exception:
            continue
        hits = [r for r in rows if _model_match(model, r["model"]) and _brand_match(p["brand"], r)]
        if not hits:
            continue
        same = [r for r in hits if _same_spec(p["spec"], r["spec"])]
        best = (same or hits)[0]
        return dict(best, source="g2b", exact_spec=bool(same) or not p["spec"])
    # 모델명이 없으면: 이름+치수가 모두 같고 업체도 같은 것만
    if not p["models"] and p["spec"] and p["brand"]:
        words = re.findall(r"[가-힣A-Za-z]{2,}", p["name"])
        if words:
            try:
                rows = g2b_lookup.search(" ".join(words[:2]), per_page=50)
            except Exception:
                rows = []
            hits = [r for r in rows if _same_spec(p["spec"], r["spec"]) and _brand_match(p["brand"], r)]
            if hits:
                return dict(hits[0], source="g2b", exact_spec=True)
    return None


# ───────────────────────── 제조사 홈페이지에서 찾기 ─────────────────────────

def _get(url, timeout=20, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"})
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return res.read()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1 + i)


def _meta(page, name):
    for pat in (r'<meta[^>]+(?:property|name)="%s"[^>]+content="([^"]*)"' % re.escape(name),
                r'<meta[^>]+content="([^"]*)"[^>]+(?:property|name)="%s"' % re.escape(name)):
        m = re.search(pat, page)
        if m:
            return html.unescape(m.group(1))
    return ""


class MakerSite:
    """제품 목록(sitemap)과 각 제품 페이지의 대표사진·이름을 하루 동안 기억해 두는 제조사 사이트."""
    name = ""
    aliases = ()
    base = ""
    TTL = 24 * 3600

    def __init__(self):
        self._lock = threading.Lock()
        self._items = None
        self._at = 0

    def handles(self, brand):
        b = norm(brand)
        return bool(b) and any(norm(a) in b or b in norm(a) for a in self.aliases)

    def product_urls(self):
        xml = _get(self.base + "/sitemap.xml").decode("utf-8", "replace")
        return [u for u in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml) if "/products/" in u]

    def _load_one(self, url):
        try:
            page = _get(url).decode("utf-8", "replace")
        except Exception:
            return None
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S)
        title = html.unescape(m.group(1)).strip() if m else ""
        return {"slug": slug, "url": url, "title": title, "desc": _meta(page, "description") or _meta(page, "og:description"),
                "image_url": _meta(page, "og:image")}

    def catalog(self):
        with self._lock:
            if self._items is not None and time.time() - self._at < self.TTL:
                return self._items
            urls = self.product_urls()
            with ThreadPoolExecutor(8) as ex:
                items = [x for x in ex.map(self._load_one, urls) if x]
            if items:
                self._items, self._at = items, time.time()
            return self._items or []


def _split_code(s):
    """'CH4300' → ('CH', '4300'), 'CRN1' → ('CRN', '1'), 'BECONN' → ('BECONN', '')"""
    m = re.match(r"([A-Z]*)(\d*)", norm(s))
    return m.group(1), m.group(2)


class Fursys(MakerSite):
    name = "퍼시스"
    aliases = ("퍼시스", "FURSYS")
    base = "https://www.fursys.com"

    @staticmethod
    def product_name(it):
        """'퍼시스 CH4300 태스크체어 | Products ...' → 'CH4300 태스크체어', 'Tierra | Executive | ...' → 'Tierra'"""
        t = it["title"].split("|")[0].replace("퍼시스", "").strip()
        return t or it["slug"]

    @staticmethod
    def korean_names(it):
        txt = it["title"] + " " + it["desc"]
        names = set(re.findall(r"\(\s*([가-힣]{2,})\s*\)", txt))
        names |= set(re.findall(r"([가-힣]{2,})\s*\(\s*" + re.escape(it["slug"].split("-")[0]), txt, re.I))
        return names

    def find(self, p):
        cat = self.catalog()
        hits = []
        # 1) 모델명: CHA4300A ↔ ch4300, CRN114N ↔ crn1-training
        for model in p["models"]:
            ml, md = _split_code(_base_model(model))
            for it in cat:
                key = it["slug"].split("-")[0]
                sl, sd = _split_code(key)
                if not sl:
                    continue
                if norm(key) == norm(_base_model(model)):
                    hits.append((3, it))
                elif sd and md and ml.startswith(sl) and md.startswith(sd) and (len(sd) >= 3 or len(sl) >= 3) and len(ml) - len(sl) <= 1:
                    hits.append((2, it))
            if hits:
                break
        # 2) 이름: '비콘 기본형 4~6인용 회의테이블' ↔ Beconn+ (비콘플러스)
        if not hits:
            first = re.findall(r"[가-힣A-Za-z]{2,}", p["name"])
            if first:
                w = first[0]
                for it in cat:
                    ko = self.korean_names(it)
                    en = norm(self.product_name(it).split(" ")[0])
                    if any(k.startswith(w) for k in ko) or (re.fullmatch(r"[A-Za-z]{3,}", w) and en.startswith(norm(w))):
                        hits.append((1, it))
        if not hits:
            return None
        hits.sort(key=lambda h: -h[0])
        it = hits[0][1]
        pname = self.product_name(it)
        model = p["models_raw"][0] if p["models"] else ""
        name = p["name"].replace(model, " ") if model else p["name"]
        name = re.sub(r"\s+", " ", name).strip(" ,")
        if not re.search(r"[가-힣A-Za-z]{2,}", re.sub(r"\([^)]*\)", "", name)):
            name = pname
        return {
            "source": "maker", "maker_site": self.name, "number": "", "company": self.name,
            "name": name,
            "model": model or pname.split(" ")[0], "spec": p["spec"], "unit": "EA", "price": 0,
            "image_url": it["image_url"], "image_key": "f-" + re.sub(r"[^a-z0-9-]", "", it["slug"].lower())[:40],
            "full_name": "%s %s (%s)" % (self.name, pname, it["url"]), "page_url": it["url"],
        }


MAKERS = [Fursys()]


def find_maker(p):
    for site in MAKERS:
        if site.handles(p["brand"]):
            try:
                return site.find(p)
            except Exception:
                return None
    return None


# ───────────────────────── 한 줄 처리 ─────────────────────────

def match_line(line):
    p = parse_line(line)
    if not p:
        return None
    if not p["brand"]:
        # [브랜드]가 없는 줄은 제작품(책장·신발장 등)으로 보고 내역서 내용 그대로 넣는다
        return {"line": p, "item": None, "custom": True}
    found = find_g2b(p) or find_maker(p)
    return {"line": p, "item": found}


def download_maker_image(item, folder):
    """제조사 사진을 받아 JPG로 바꿔 저장한다 (엑셀에 넣을 수 있게)."""
    key, url = item.get("image_key"), item.get("image_url")
    if not key or not url:
        return None
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, key + ".jpg")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    try:
        data = _get(url)
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if im.mode not in ("RGB", "L"):
            bg = Image.new("RGB", im.size, "white")
            bg.paste(im, mask=im.convert("RGBA").split()[-1])
            im = bg
        im.thumbnail((600, 600))
        im.convert("RGB").save(path, "JPEG", quality=85)
        return path
    except Exception:
        return None
