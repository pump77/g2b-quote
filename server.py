# -*- coding: utf-8 -*-
"""나라장터 견적서 작성 (웹사이트용).
누구나 인터넷 주소로 들어와 식별번호만 넣으면 견적서(엑셀·PDF)를 받을 수 있다.
공급자 정보는 서버에 저장하지 않고, 각자의 브라우저에만 기억된다.
실행:  python server.py   (PORT 환경변수가 있으면 그 번호, 없으면 8000)"""
import base64
import hashlib
import re
import urllib.request
import json
import mimetypes
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bom_match  # noqa: E402
import g2b_lookup  # noqa: E402
import quote_excel  # noqa: E402

PORT = int(os.environ.get("PORT") or "8000")
IMG_DIR = os.environ.get("IMG_DIR") or os.path.join(tempfile.gettempdir(), "g2b_images")
PAGE = os.path.join(HERE, "quote_page.html")
LAYOUT_PAGE = os.path.join(HERE, "layout.html")
OCR_DIR = os.path.join(HERE, "ocr")   # 무료 글자인식(Tesseract.js) 파일: 브라우저가 내려받아 직접 실행
OCR_TYPES = {".js": "application/javascript", ".wasm": "application/wasm", ".gz": "application/octet-stream"}
MAX_UPLOAD = 10 * 1024 * 1024   # 불러오기 파일은 10MB까지
MAX_BODY = 2 * 1024 * 1024      # 견적 내용(JSON)은 2MB까지
MAX_ITEMS = 300

PRINT_JOBS = {}
SEARCH_CACHE = {}   # 나라장터 가구 검색 결과 (같은 검색을 다시 하면 바로)
PDF_LOCK = threading.Semaphore(1)  # 무료 서버는 메모리가 작으므로 PDF는 한 번에 하나씩 만든다
PDF_MARK = b"\n%G2BQUOTE:"         # PDF 끝에 견적 내용을 붙여 두어, 나중에 다시 불러와 고칠 수 있게 한다


def find_browser():
    for exe in (os.environ.get("CHROME_PATH"), "chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        if exe and (os.path.exists(exe) or shutil.which(exe)):
            return shutil.which(exe) or exe
    return None


def make_pdf(data):
    """화면의 인쇄 모양 그대로 PDF를 만들고, 끝에 견적 내용을 붙여 돌려준다."""
    exe = find_browser()
    if not exe:
        raise RuntimeError("지금은 PDF를 만들 수 없습니다. '인쇄' 버튼을 눌러 'PDF로 저장'을 골라 주세요.")
    token = secrets.token_hex(12)
    tmp = tempfile.mkdtemp(prefix="g2bquote_")
    out = os.path.join(tmp, "quote.pdf")
    with PDF_LOCK:
        PRINT_JOBS[token] = data
        try:
            subprocess.run(
                [exe, "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                 "--no-first-run", "--no-pdf-header-footer", "--hide-scrollbars", "--mute-audio",
                 "--disable-extensions", "--disable-background-networking",
                 "--user-data-dir=" + os.path.join(tmp, "profile"), "--virtual-time-budget=10000",
                 "--print-to-pdf=" + out, "http://127.0.0.1:%d/?print=%s" % (PORT, token)],
                timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with open(out, "rb") as f:
                pdf = f.read()
        except Exception:
            raise RuntimeError("PDF를 만들지 못했습니다. 잠시 뒤 다시 눌러 주세요.")
        finally:
            PRINT_JOBS.pop(token, None)
            shutil.rmtree(tmp, ignore_errors=True)
    payload = json.dumps({"info": data["info"], "items": data["items"]}, ensure_ascii=False).encode("utf-8")
    return pdf + PDF_MARK + base64.b64encode(payload) + b"\n"


def read_pdf(raw):
    i = raw.rfind(PDF_MARK)
    if i < 0:
        raise ValueError("이 사이트에서 'PDF로 저장'한 파일만 불러올 수 있습니다.")
    data = json.loads(base64.b64decode(raw[i + len(PDF_MARK):].strip()).decode("utf-8"))
    return {"info": data.get("info") or {}, "items": data.get("items") or []}


def _int(v):
    try:
        return int(float(str(v or 0).replace(",", "")))
    except ValueError:
        return 0


def clean_items(raw_items):
    items = []
    for it in (raw_items or [])[:MAX_ITEMS]:
        number = "".join(ch for ch in str(it.get("number") or "") if ch.isdigit())[:20]
        items.append({
            "name": str(it.get("name") or "")[:200], "model": str(it.get("model") or "")[:200],
            "spec": str(it.get("spec") or "")[:200], "qty": _int(it.get("qty")),
            "unit": str(it.get("unit") or "EA")[:20], "price": _int(it.get("price")), "number": number,
            "note": str(it.get("note") or "")[:200], "img": img_key(it.get("img")) or number,
        })
    return items


def clean_info(raw):
    return {str(k)[:30]: str(v or "")[:300] for k, v in (raw or {}).items()}


def img_key(v):
    """사진 이름: 나라장터는 식별번호, 제조사 사진은 'f-ch4300' 같은 글자."""
    return "".join(ch for ch in str(v or "").lower() if ch.isascii() and (ch.isalnum() or ch == "-"))[:48]


def find_image(number):
    number = img_key(number)
    if not number:
        return None
    for ext in (".jpg", ".jpeg", ".png", ".gif"):
        p = os.path.join(IMG_DIR, number + ext)
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return p
    return None


def ensure_image(number):
    """사진이 서버에 없으면 나라장터에서 다시 받아 둔다 (무료 서버는 잠들면 사진이 지워지므로)."""
    number = img_key(number)
    if not number or find_image(number):
        return find_image(number) if number else None
    if not number.isdigit():
        try:
            for site in bom_match.MAKERS:
                for it in site.catalog():
                    if "f-" + img_key(it["slug"]) == number:
                        bom_match.download_maker_image({"image_key": number, "image_url": it["image_url"]}, IMG_DIR)
        except Exception:
            pass
        return find_image(number)
    try:
        found = g2b_lookup.lookup(number)
        if found:
            g2b_lookup.download_image(found, IMG_DIR)
    except Exception:
        pass
    return find_image(number)


def save_upload(raw, key=None):
    """직접 올린 사진을 JPG로 바꿔 저장하고 이름('u-…')을 돌려준다."""
    import hashlib
    import io
    from PIL import Image
    im = Image.open(io.BytesIO(raw))
    im.load()
    if im.mode not in ("RGB", "L"):
        bg = Image.new("RGB", im.size, "white")
        bg.paste(im, mask=im.convert("RGBA").split()[-1])
        im = bg
    im.thumbnail((600, 600))
    key = key or "u-" + hashlib.sha1(raw).hexdigest()[:16]
    os.makedirs(IMG_DIR, exist_ok=True)
    im.convert("RGB").save(os.path.join(IMG_DIR, key + ".jpg"), "JPEG", quality=85)
    return key


def match_bom_line(line):
    """내역서 한 줄을 찾아 견적서 한 줄로 돌려준다. 확실히 찾지 못하면 found=False."""
    try:
        res = bom_match.match_line(line)
    except Exception:
        return {"ok": True, "found": False, "reason": "찾는 중 연결이 끊겼습니다"}
    if not res:
        return {"ok": True, "found": False, "reason": "품목 줄이 아닙니다"}
    p, it = res["line"], res["item"]
    if res.get("custom"):
        if not p["spec"] and not p["rest"]:
            return {"ok": True, "found": False, "line": p, "reason": "치수나 사양이 없어 품목으로 보지 않음"}
        row = {"name": p["head"], "model": p["rest"], "spec": p["spec"], "unit": "EA", "qty": p["qty"], "price": 0,
               "number": "", "full_name": p["raw"], "source": "custom", "img": "", "has_image": False,
               "group": p["group"], "note": p["code"], "flag": "제작품: 사진·단가 직접 입력"}
        return {"ok": True, "found": True, "line": p, "row": row}
    if not it:
        return {"ok": True, "found": False, "line": p, "reason": "나라장터·제조사 홈페이지에서 찾지 못함"}
    row = {"name": it["name"], "model": it.get("model") or "", "spec": it.get("spec") or p["spec"],
           "unit": it.get("unit") or "EA", "qty": p["qty"], "price": it.get("price") or 0,
           "number": it.get("number") or "", "full_name": it.get("full_name") or "", "source": it["source"]}
    flag = ""
    if it["source"] == "g2b":
        has = bool(g2b_lookup.download_image(it, IMG_DIR))
        row["img"] = it["number"]
        if not it.get("exact_spec"):
            # 같은 모델인데 치수만 다름: 사진만 대표로 쓰고 번호·단가는 비워 둔다
            row.update(number="", price=0, spec=p["spec"] or it["spec"])
            flag = "치수 다름·단가 확인"
        note = " ".join(x for x in (p["code"], it.get("company") or "") if x)
    else:
        has = bool(bom_match.download_maker_image(it, IMG_DIR))
        row["img"] = it["image_key"]
        flag = it["maker_site"] + " 홈페이지 사진·단가 직접 입력"
        note = " ".join(x for x in (p["code"], it["maker_site"]) if x)
    row.update(note=note, has_image=has, flag=flag)
    return {"ok": True, "found": True, "line": p, "row": row}


class Handler(BaseHTTPRequestHandler):
    server_version = "g2b-quote"

    def log_message(self, fmt, *args):
        pass

    def send_bytes(self, data, ctype, status=200, extra=None, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, obj, status=200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def read_body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("파일이 너무 큽니다.")
        return self.rfile.read(n)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/healthz":
            return self.send_json({"ok": True})
        if url.path == "/api/printdata":
            # PDF를 만드는 서버 안의 브라우저만 쓰는 주소
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self.send_bytes(b"not found", "text/plain", 404)
            job = PRINT_JOBS.get((parse_qs(url.query).get("id") or [""])[0])
            if not job:
                return self.send_json({"info": {}, "items": []})
            items = [dict(it, has_image=bool(find_image(it.get("img") or it["number"]))) for it in job["items"]]
            return self.send_json({"info": job["info"], "items": items})
        if url.path in ("/", "/index.html"):
            with open(PAGE, "rb") as f:
                return self.send_bytes(f.read(), "text/html; charset=utf-8")
        if url.path in ("/layout", "/layout/", "/배치도"):
            with open(LAYOUT_PAGE, "rb") as f:
                return self.send_bytes(f.read(), "text/html; charset=utf-8")
        if url.path == "/api/g2b_cats":
            return self.send_json({"ok": True, "cats": g2b_lookup.FURNITURE})
        if url.path == "/api/g2b_search":
            qs = parse_qs(url.query)
            q = (qs.get("q") or [""])[0][:60]
            code = "".join(ch for ch in (qs.get("cat") or [""])[0] if ch.isdigit())[:10]
            sort = {"asc": "SRCH_UPRC_ASC", "desc": "SRCH_UPRC_DESC"}.get((qs.get("sort") or [""])[0], "")
            try:
                page = max(1, min(200, int((qs.get("page") or ["1"])[0])))
            except ValueError:
                page = 1
            if not q.strip() and not code:
                return self.send_json({"ok": False, "error": "가구 품명을 고르거나 검색어를 넣어 주세요."})
            key = (q, code, sort, page)
            res = SEARCH_CACHE.get(key)
            if res is None:
                try:
                    res = g2b_lookup.furniture_search(q, code, page, sort)
                except Exception:
                    return self.send_json({"ok": False, "error": "나라장터에 연결하지 못했습니다. 잠시 뒤 다시 해 주세요."})
                if len(SEARCH_CACHE) > 500:
                    SEARCH_CACHE.clear()
                SEARCH_CACHE[key] = res
            return self.send_json(dict(res, ok=True))
        if url.path == "/api/g2b_item":
            number = "".join(ch for ch in (parse_qs(url.query).get("no") or [""])[0] if ch.isdigit())[:12]
            try:
                it = g2b_lookup.furniture_item(number) if number else None
            except Exception:
                return self.send_json({"ok": False, "error": "나라장터에 연결하지 못했습니다."})
            if not it:
                return self.send_json({"ok": False, "error": "나라장터 쇼핑몰에 없는 식별번호입니다."})
            return self.send_json({"ok": True, "item": it})
        if url.path == "/api/gimg":
            p = (parse_qs(url.query).get("p") or [""])[0]
            if not re.fullmatch(r"/static/[A-Za-z0-9_./-]+\.(?:jpg|jpeg|png|gif|JPG|JPEG|PNG|GIF)", p) or ".." in p:
                return self.send_bytes(b"", "text/plain", 404)
            fn = os.path.join(IMG_DIR, "g_" + hashlib.sha1(p.encode()).hexdigest() + os.path.splitext(p)[1].lower())
            if not os.path.exists(fn):
                try:
                    req = urllib.request.Request(g2b_lookup.BASE + p, headers={"User-Agent": g2b_lookup.UA, "Referer": g2b_lookup.BASE + "/"})
                    with urllib.request.urlopen(req, timeout=20) as r:
                        data = r.read(3 * 1024 * 1024)
                    with open(fn, "wb") as f:
                        f.write(data)
                except Exception:
                    return self.send_bytes(b"", "text/plain", 404)
            with open(fn, "rb") as f:
                return self.send_bytes(f.read(), mimetypes.guess_type(fn)[0] or "image/jpeg", cache="public, max-age=604800")
        if url.path.startswith("/ocr/"):
            rel = os.path.normpath(url.path[5:]).lstrip("/\\")
            p = os.path.join(OCR_DIR, rel)
            ext = os.path.splitext(p)[1]
            if rel.startswith("..") or ext not in OCR_TYPES or not os.path.isfile(p):
                return self.send_bytes(b"not found", "text/plain", 404)
            with open(p, "rb") as f:
                return self.send_bytes(f.read(), OCR_TYPES[ext], cache="public, max-age=604800")
        if url.path == "/api/lookup":
            number = "".join(ch for ch in (parse_qs(url.query).get("no") or [""])[0] if ch.isdigit())[:20]
            if not number:
                return self.send_json({"ok": False, "error": "식별번호를 입력하세요."})
            try:
                item = g2b_lookup.lookup(number)
            except Exception:
                return self.send_json({"ok": False, "error": "나라장터에 연결하지 못했습니다. 잠시 뒤 다시 넣어 주세요."})
            if not item:
                return self.send_json({"ok": False, "error": "나라장터 쇼핑몰에 없는 식별번호입니다."})
            item["has_image"] = bool(g2b_lookup.download_image(item, IMG_DIR))
            return self.send_json({"ok": True, "item": item})
        if url.path.startswith("/img/"):
            p = ensure_image(img_key(url.path[5:]))
            if not p:
                return self.send_bytes(b"", "text/plain", 404)
            with open(p, "rb") as f:
                return self.send_bytes(f.read(), mimetypes.guess_type(p)[0] or "image/jpeg", cache="public, max-age=86400")
        self.send_bytes(b"not found", "text/plain", 404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/import":
            try:
                raw = self.read_body(MAX_UPLOAD)
                result = read_pdf(raw) if raw[:4] == b"%PDF" else quote_excel.read_quote(raw)
                result["items"] = result["items"][:MAX_ITEMS]
            except ValueError as e:
                return self.send_json({"ok": False, "error": str(e)})
            except Exception:
                return self.send_json({"ok": False, "error": "파일을 읽지 못했습니다. 이 사이트에서 저장한 엑셀(.xlsx)이나 PDF만 됩니다."})
            for it in result["items"]:
                it["img"] = img_key(it.get("img")) or it.get("number") or ""
                it["has_image"] = bool(ensure_image(it["img"]))
            result["ok"] = True
            return self.send_json(result)
        if path == "/api/upload_img":
            try:
                key = save_upload(self.read_body(MAX_UPLOAD))
            except Exception:
                return self.send_json({"ok": False, "error": "사진을 읽지 못했습니다. JPG·PNG 사진을 넣어 주세요."})
            return self.send_json({"ok": True, "img": key})
        if path == "/api/bomline":
            try:
                line = json.loads(self.read_body(20000).decode("utf-8")).get("line", "")[:500]
            except Exception:
                return self.send_json({"ok": False, "error": "내용을 읽지 못했습니다."})
            return self.send_json(match_bom_line(line))
        if path not in ("/api/pdf", "/api/excel"):
            return self.send_bytes(b"not found", "text/plain", 404)
        try:
            body = json.loads(self.read_body(MAX_BODY).decode("utf-8"))
            info, items = clean_info(body.get("info")), clean_items(body.get("items"))
            # 직접 넣은 사진: 서버가 잠들었다 깨어나 지워졌을 수 있으므로 화면이 함께 보내 준다
            for k, v in list((body.get("images") or {}).items())[:60]:
                if img_key(k).startswith("u-") and not find_image(k):
                    try:
                        save_upload(base64.b64decode(str(v).split(",", 1)[-1]), img_key(k))
                    except Exception:
                        pass
            for it in items:
                ensure_image(it["img"])
        except Exception:
            return self.send_json({"ok": False, "error": "견적 내용을 읽지 못했습니다."}, 400)
        if path == "/api/pdf":
            try:
                data = make_pdf({"info": info, "items": items})
            except RuntimeError as e:
                return self.send_json({"ok": False, "error": str(e)}, 500)
            return self.send_bytes(data, "application/pdf")
        try:
            for it in items:
                it["image"] = find_image(it["img"])
            data = quote_excel.build_quote(items, info)
        except Exception:
            return self.send_json({"ok": False, "error": "엑셀 파일을 만들지 못했습니다."}, 500)
        to = "".join(ch for ch in info.get("to", "") if ch not in '\\/:*?"<>|').strip()
        name = "견적서_%s.xlsx" % to if to else "견적서.xlsx"
        self.send_bytes(data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        extra={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def warm_up():
    """서버가 켜지자마자 PDF용 브라우저를 한 번 미리 띄워 둔다. 첫 'PDF로 저장'이 훨씬 빨라진다."""
    try:
        make_pdf({"info": {}, "items": []})
    except Exception:
        pass


def main():
    os.makedirs(IMG_DIR, exist_ok=True)
    server = Server(("0.0.0.0", PORT), Handler)
    threading.Thread(target=warm_up, daemon=True).start()
    print("나라장터 견적서 사이트 실행 중: http://127.0.0.1:%d/" % PORT, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
