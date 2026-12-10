# -*- coding: utf-8 -*-
"""나라장터 종합쇼핑몰에서 물품식별번호로 품목 정보를 조회한다."""
import html
import json
import os
import re
import urllib.request

BASE = "https://shop.g2b.go.kr"
SEARCH_URL = BASE + "/gm/gms/gmsd/newShopUntySrchApi.do"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

_EMPTY_KEYS = (
    "tabDiv apmlNo itemCfnm reSelectValue researchKeyword andKeyword orKeyword notKeyword lCate mCate "
    "etpsNm ctrtClass selectCert hdofcLctn hdofcLctnOrg hdofcSgnguCd hdofcLctnNm allItemCert itemCert "
    "dtlsPrnm shopCtrtTyCd dtlsPrnmNo ctent asctEtpsUntyGrp entFormSeCd spplRgn plor asnt "
    "ftalPrchsTrgtCert devyCndt startPrce endPrce asctCommItmltYn dtlsMrkeDtrctCd ndfmRgstTrgtYn "
    "pdctAtrbCd pdctAtrbCdDtl etpsFctyInfo itmltSeCd spplEtpsHdofcLctn dscplnEvntDmndNo exbtNo usrTyCd "
    "shopGdsCnt srchAtrbBool srchAtrbCode dtlsPrnmNoOff dtlsPrnmNoSrchYn nmmbrNtslYn"
).split()


def _body(number, select="itemIdnfNo", per_page=10):
    vo = {k: "" for k in _EMPTY_KEYS}
    vo.update({
        "target": "계300001,계300002,계309999",
        "selectValue": select,
        "searchKeyword": number,
        "prchsMthdSeCd": "본010001",
        "sortCndt": "SRCH_UPRC_ASC",
        "recordCountPerPage": str(per_page),
        "currentPage": 1,
        "srchSeCd": "검030006",
        "rdoIndex": 1,
        "dgtlSrvcMallYn": "N",
        "dscplnEvntYn": "N",
    })
    return json.dumps({"searchVO": vo}, ensure_ascii=False).encode("utf-8")


def _post(number, timeout=20, tries=3, select="itemIdnfNo", per_page=10):
    """나라장터가 가끔 연결을 끊으므로 몇 번 다시 시도한다."""
    import time
    for i in range(tries):
        try:
            return _post_once(number, timeout, select, per_page)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1 + i)


def _post_once(number, timeout=20, select="itemIdnfNo", per_page=10):
    req = urllib.request.Request(SEARCH_URL, data=_body(number, select, per_page), method="POST", headers={
        "Content-Type": "application/json; charset=UTF-8",
        "Accept": "application/json",
        "User-Agent": UA,
        "Origin": BASE,
        "Referer": BASE + "/",
    })
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8"))


def lookup(number):
    """식별번호 하나를 조회해 dict를 돌려준다. 없으면 None."""
    number = re.sub(r"\D", "", str(number))
    if not number:
        return None
    data = _post(number)
    rows = [r for r in (data.get("rsltList") or []) if str(r.get("itemIdnfNo")) == number]
    if not rows:
        return None
    return _parse(rows[0])


def search(keyword, per_page=30, tries=5):
    """낱말(모델명·이름 등)로 나라장터 쇼핑몰을 검색해 품목 dict 목록을 돌려준다."""
    data = _post(keyword, tries=tries, select="", per_page=per_page)
    return [_parse(r) for r in (data.get("rsltList") or []) if r.get("itemIdnfNo")]


def _parse(r):
    number = str(r.get("itemIdnfNo"))
    full = html.unescape(r.get("itemIdnfNm") or "")
    parts = [p.strip() for p in full.split(",")]
    spec = ""
    m = re.search(r"\d+(?:\.\d+)?(?:\s*[×xX*]\s*\d+(?:\.\d+)?){1,2}", full)
    if m:
        spec = re.sub(r"\s*[xX*×]\s*", "×", m.group(0))
    unit = html.unescape(r.get("ctrtUntVal") or "")
    company = html.unescape(r.get("rprsCtentUntyGrpNm") or r.get("mnftrEtpsNm") or "")
    company = re.sub(r"주식회사|유한회사|\(주\)|㈜|\([^)]*\)", "", company).strip()
    return {
        "company": company or (parts[1] if len(parts) > 1 else ""),
        "number": number,
        "name": (parts[0] if parts and parts[0] else html.unescape(r.get("itemCfnm") or "")),
        "maker": parts[1] if len(parts) > 1 else "",
        "model": parts[2] if len(parts) > 2 else "",
        "spec": spec,
        "full_name": full,
        "unit": "EA" if unit in ("개", "") else unit,
        "price": int(float(r.get("ctrtUprc") or r.get("srchUprc") or 0)),
        "image_url": (BASE + r["imgSrc"]) if r.get("imgSrc") else "",
    }


def download_image(item, folder):
    """품목 사진을 folder에 받아 경로를 돌려준다. 실패하면 None."""
    if not item.get("image_url"):
        return None
    os.makedirs(folder, exist_ok=True)
    ext = os.path.splitext(item["image_url"].split("?")[0])[1].lower() or ".jpg"
    path = os.path.join(folder, item["number"] + ext)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    for _ in range(2):
        try:
            req = urllib.request.Request(item["image_url"], headers={"User-Agent": UA, "Referer": BASE + "/"})
            with urllib.request.urlopen(req, timeout=20) as res:
                data = res.read()
            with open(path, "wb") as f:
                f.write(data)
            return path
        except Exception:
            pass
    return None


# ---------- 가구 배치도용: 가구 품명별 검색 ----------
FURNITURE = [  # (세부품명번호, 품명)
    ("5611210201", "작업용의자"), ("5610154201", "접이식의자"), ("5611210501", "라운지용의자"), ("5611210601", "스툴의자"),
    ("5611210101", "고정식연결의자"), ("5611210901", "벤치"), ("5610150201", "소파"), ("5611210801", "책걸상"),
    ("5612150201", "교실용걸상"), ("5610170301", "책상"), ("5610171901", "보조책상"), ("5612150801", "컴퓨터책상"),
    ("5612150601", "학생용책상"), ("5610170601", "회의용탁자"), ("5612150501", "수강용탁자"), ("5610151901", "응접탁자"),
    ("5610154301", "식탁"), ("5612169901", "유아용탁자"), ("5612140201", "이동식스툴테이블"), ("5612150701", "칸막이형열람대"),
    ("5612200101", "실험대"), ("5612150101", "실습대"), ("5612100201", "카운터"), ("5612180401", "강연대"),
    ("5612159801", "교탁"), ("5610152001", "사물함"), ("5610152003", "군용사물함"), ("5610153001", "캐비닛"),
    ("5610170201", "파일링캐비닛"), ("5610150701", "책장"), ("5612101501", "이동식서가"), ("5610153101", "신발장"),
    ("5610151601", "장롱"), ("5610170101", "크레덴자"), ("5610170801", "이동형파일서랍"), ("5610152901", "잡지꽂이"),
    ("5612179801", "칠판보조장"), ("5612170301", "유아용교구장"), ("5610159201", "청소도구함"), ("5610151501", "침대"),
    ("5610150801", "매트리스"), ("5611160101", "사무실칸막이"), ("5611160201", "OA칸막이용보관함"), ("5610158802", "텔레비전받침대"),
    ("5610158901", "컴퓨터본체보관장"), ("5610158902", "컴퓨터본체받침대"), ("5612100101", "책운반기"), ("5612200202", "약품장"),
    ("5612200201", "실험기구진열장"), ("5612200401", "실험실용싱크대"), ("2410200401", "보관용선반"), ("2411240102", "도구보관캐비닛"),
    ("5610152301", "우산꽂이"), ("5610160501", "옥외용벤치"),
]
FURNITURE_CODES = {c for c, _ in FURNITURE}


def _dims(full):
    """'1800×750×725mm', 'Φ900×720mm', '650×620×970~1010mm' → (가로, 깊이, 높이)"""
    m = re.search(r"[ΦØø]\s*(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)", full)
    if m:
        d = float(m.group(1))
        return round(d), round(d), round(float(m.group(2)))
    m = re.search(r"(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)(?:\s*[×xX*]\s*(\d+(?:\.\d+)?))?", full)
    if not m:
        return 0, 0, 0
    w, d = round(float(m.group(1))), round(float(m.group(2)))
    h = round(float(m.group(3))) if m.group(3) else 0
    return w, d, h


def compact(r):
    """배치도 화면용 짧은 품목 정보"""
    full = html.unescape(r.get("itemIdnfNm") or "")
    parts = [p.strip() for p in full.split(",")]
    w, d, h = _dims(full)
    extra = ", ".join(p for p in parts[4:] if p)
    return {
        "id": str(r.get("itemIdnfNo")),
        "cat": html.unescape(r.get("dtlsPrnm") or r.get("itemCfnm") or (parts[0] if parts else "")),
        "code": str(r.get("dtlsPrnmNo") or ""),
        "maker": parts[1] if len(parts) > 1 else "",
        "model": parts[2] if len(parts) > 2 else "",
        "w": w, "d": d, "h": h,
        "pr": int(float(r.get("ctrtUprc") or r.get("srchUprc") or 0)),
        "ex": extra,
        "img": r.get("sImgSrc") or r.get("imgSrc") or "",
    }


def _furniture_body(keyword, code="", page=1, per_page=40, sort=""):
    vo = {k: "" for k in _EMPTY_KEYS}
    vo.update({
        "target": "계300001,계300002,계309999",
        "selectValue": "",
        "searchKeyword": keyword,
        "notKeyword": "부품",
        "dtlsPrnmNo": code,
        "prchsMthdSeCd": "본010001",
        "sortCndt": sort,
        "recordCountPerPage": str(per_page),
        "currentPage": page,
        "srchSeCd": "검030006",
        "rdoIndex": 1,
        "dgtlSrvcMallYn": "N",
        "dscplnEvntYn": "N",
    })
    return json.dumps({"searchVO": vo}, ensure_ascii=False).encode("utf-8")


def furniture_search(keyword, code="", page=1, sort="", tries=4):
    """가구 품명(code)과 낱말로 검색. 낱말이 없으면 품명 이름으로 찾는다."""
    import time
    label = dict(FURNITURE).get(code, "")
    kw = (keyword or "").strip() or label
    body = _furniture_body(kw, code if code in FURNITURE_CODES else "", page, 40, sort)
    for i in range(tries):
        try:
            req = urllib.request.Request(SEARCH_URL, data=body, method="POST", headers={
                "Content-Type": "application/json; charset=UTF-8", "Accept": "application/json",
                "User-Agent": UA, "Origin": BASE, "Referer": BASE + "/"})
            with urllib.request.urlopen(req, timeout=20) as res:
                data = json.loads(res.read().decode("utf-8"))
            break
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1 + i)
    rows = [r for r in (data.get("rsltList") or []) if r.get("itemIdnfNo")]
    if not code:   # 품명을 안 고르면 가구만 남긴다
        rows = [r for r in rows if str(r.get("dtlsPrnmNo")) in FURNITURE_CODES]
    return {"total": int(data.get("totalSize") or 0), "items": [compact(r) for r in rows]}


def furniture_item(number):
    """식별번호 하나를 배치도용 정보로. 없으면 None."""
    number = re.sub(r"\D", "", str(number))
    if not number:
        return None
    data = _post(number)
    rows = [r for r in (data.get("rsltList") or []) if str(r.get("itemIdnfNo")) == number]
    return compact(rows[0]) if rows else None


if __name__ == "__main__":
    import sys
    for n in sys.argv[1:]:
        print(n, lookup(n))
