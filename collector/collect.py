"""쭈로그 수집기 — 내 네이버 블로그 현황.

네이버 공개 데이터(RSS, 글 목록, 모바일 블로그 정보·글 목록(공감·댓글), 글 본문, 방문자 그래프, 검색)를 모아
data/latest.json, data/history.json, data/visitors.json 을 만든다. 표준 라이브러리만 쓴다.

환경변수 (모두 선택)
  BLOG_ID                       다른 블로그 아이디 — 결과는 data/blogs/<아이디>/ 에 따로 저장
  NAVER_CLIENT_ID / SECRET      NAVER API HUB 검색 API — 블로그탭 순위 100위까지, 문서 수
  NAVER_AD_CUSTOMER_ID / API_KEY / SECRET
                                네이버 검색광고 API — 키워드 월간 검색량·경쟁도
"""

import base64
import hashlib
import hmac
import html
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
KST = timezone(timedelta(hours=9))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")

GRADES = ["일반", "준최1", "준최2", "준최3", "준최4", "준최5", "준최6", "준최7",
          "최적1", "최적2", "최적3", "최적1+", "최적2+", "최적3+", "최적4+"]

NET_ERRORS = (urllib.error.URLError, ValueError, TimeoutError, ConnectionError)


def now_kst():
    return datetime.now(KST)


def http_get(url, headers=None, timeout=20):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.status, res.read().decode("utf-8", errors="replace")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def to_int(s):
    digits = re.sub(r"[^\d]", "", str(s or ""))
    return int(digits) if digits else 0


# ---------------------------------------------------------------- 블로그 데이터

def fetch_rss(blog_id):
    """프로필과 최근 글(태그·카테고리)."""
    _, body = http_get(f"https://rss.blog.naver.com/{blog_id}.xml")
    ch = ET.fromstring(body).find("channel")
    profile = {
        "title": (ch.findtext("title") or "").strip(),
        "description": (ch.findtext("description") or "").strip(),
        "image": (ch.findtext("image/url") or "").strip(),
        "link": f"https://blog.naver.com/{blog_id}",
    }
    posts = {}
    for it in ch.findall("item"):
        m = re.search(r"/(\d{9,})", it.findtext("guid") or it.findtext("link") or "")
        if m:
            posts[m.group(1)] = {
                "category": (it.findtext("category") or "").strip(),
                "tags": [t.strip() for t in (it.findtext("tag") or "").split(",") if t.strip()],
            }
    return profile, posts


def fetch_blog_info(blog_id):
    """모바일 블로그 정보: 구독자·누적 방문·주제·네이버 메이트."""
    try:
        _, body = http_get(f"https://m.blog.naver.com/api/blogs/{blog_id}",
                           {"Referer": f"https://m.blog.naver.com/{blog_id}"})
        r = json.loads(body).get("result") or {}
    except NET_ERRORS:
        return {}
    return {
        "name": r.get("blogName"),
        "nickname": r.get("nickName"),
        "subscribers": r.get("subscriberCount"),
        "total_visitors": r.get("totalVisitorCount"),
        "today_visitors": r.get("dayVisitorCount"),
        "topic": r.get("blogDirectoryName"),
        "power_blog": bool(r.get("powerBlog")),
        "naver_mate": bool(r.get("isNaverMateBlog")),
        "mate_citations": r.get("mateCitations"),
        "official": bool(r.get("officialBlog")),
    }


def parse_list_date(s):
    s = (s or "").strip()
    m = re.match(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})", s)
    if m:
        return datetime(int(m[1]), int(m[2]), int(m[3]), 12, tzinfo=KST)
    m = re.match(r"(\d+)\s*(분|시간)\s*전", s)  # 하루 안에 쓴 글은 "3시간 전" 형태
    if m:
        delta = timedelta(minutes=int(m[1])) if m[2] == "분" else timedelta(hours=int(m[1]))
        return now_kst() - delta
    return now_kst()


def fetch_post_list(blog_id, weeks=12, max_pages=6):
    """글 목록: 총 글 수 + 최근 N주 글(날짜·댓글 수·검색 허용)."""
    since = now_kst() - timedelta(weeks=weeks)
    out, total = [], None
    for page in range(1, max_pages + 1):
        url = ("https://blog.naver.com/PostTitleListAsync.naver?"
               + urllib.parse.urlencode({"blogId": blog_id, "viewdate": "", "currentPage": page,
                                         "categoryNo": 0, "parentCategoryNo": "", "countPerPage": 30}))
        _, body = http_get(url, {"Referer": f"https://blog.naver.com/{blog_id}"})
        data = json.loads(body.replace("\\'", "'"))  # 비표준 이스케이프 정리
        if data.get("resultCode") != "S":
            break
        total = to_int(data.get("totalCount"))
        rows = data.get("postList") or []
        for p in rows:
            out.append({
                "logNo": p["logNo"],
                "title": html.unescape(urllib.parse.unquote_plus(p.get("title", ""))),
                "date": parse_list_date(p.get("addDate")).isoformat(),
                "comments": to_int(p.get("commentCount")),
                "searchable": p.get("searchYn") == "true",
            })
        if not rows or parse_list_date(rows[-1].get("addDate")) < since:
            break
        time.sleep(0.5)
    return total, out


def fetch_post_stats(blog_id, max_pages=6):
    """모바일 글 목록: 글마다 공감·댓글·조회수(공개한 경우만)·썸네일. 인기 글 순위용."""
    out, seen = [], set()
    for page in range(1, max_pages + 1):
        try:
            _, body = http_get(f"https://m.blog.naver.com/api/blogs/{blog_id}/post-list?"
                               + urllib.parse.urlencode({"categoryNo": 0, "itemCount": 30, "page": page}),
                               {"Referer": f"https://m.blog.naver.com/{blog_id}"})
            items = (json.loads(body).get("result") or {}).get("items") or []
        except NET_ERRORS:
            break
        new = [it for it in items if str(it.get("logNo")) not in seen]
        for it in new:
            log_no = str(it["logNo"])
            seen.add(log_no)
            if it.get("notOpen"):
                continue
            thumbs = it.get("thumbnailList") or []
            read = it.get("readCount")
            out.append({
                "logNo": log_no,
                "title": html.unescape(it.get("titleWithInspectMessage") or ""),
                "url": f"https://blog.naver.com/{blog_id}/{log_no}",
                "date": datetime.fromtimestamp(it["addDate"] / 1000, KST).isoformat() if it.get("addDate") else None,
                "category": it.get("categoryName") or "",
                "likes": to_int(it.get("sympathyCnt")),
                "comments": to_int(it.get("commentCnt")),
                "views": to_int(read) if read not in (None, "") else None,  # 조회수 비공개면 None
                "thumb": thumbs[0].get("encodedThumbnailUrl") if thumbs else None,
            })
        if len(items) < 30 or not new:
            break
        time.sleep(0.4)
    return out


def fetch_visitors(blog_id):
    """최근 5일 방문자 수. 카운터가 비공개면 None."""
    try:
        status, body = http_get(f"https://blog.naver.com/NVisitorgp4Ajax.naver?blogId={blog_id}",
                                {"Referer": f"https://blog.naver.com/{blog_id}"})
    except NET_ERRORS:
        return None
    rows = re.findall(r'id="(\d{8})"\s+cnt="(\d+)"', body) if status == 200 else []
    return [{"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "count": int(c)} for d, c in rows] or None


# ---------------------------------------------------------------- 글 본문 분석

# ---------------------------------------------------------------- 원고 점검 (블라이 통합분석 참고)

# 형태소 분석기 없이 어절에서 흔한 조사·어미만 떼어 낸다 (근사치)
JOSA = sorted("은 는 이 가 을 를 에 의 도 로 으로 에서 와 과 까지 부터 에게 한테 이나 나 랑 이랑 만 께서 에는 에도 "
              "에서도 으로는 로는 이라 라서 이라서 이에요 예요 입니다 이고 하고 처럼 보다 마다 인데 이죠 이다".split(),
              key=len, reverse=True)
STOP = set("그리고 그래서 하지만 그런데 정말 진짜 너무 아주 많이 조금 이렇게 저렇게 그렇게 있어요 했어요 합니다 "
           "있습니다 했습니다 하는 있는 없는 같은 이번 저희 제가 우리 여기 거기 이런 그런 저런 하나 가지".split())
# 블라이가 나누는 유형을 따라 직접 만든 목록 (블라이 목록 자체는 비공개)
FLAG_WORDS = {
    "비속어": "존나 졸라 씨발 시발 개새 병신 지랄 미친놈 꺼져 닥쳐 ㅅㅂ ㅂㅅ".split(),
    "상업어": "최저가 특가 할인 무료 공짜 쿠폰 이벤트 구매 판매 주문 가격 결제 협찬 광고 체험단 공구 사은품 적립".split(),
    "금융광고": "보험 대출 투자 수익 금리 주식 코인 재테크 적금 예금 펀드 신용 카드론 대부".split(),
    "강조어": "진짜 정말 아주 가장 최고 제일 특별 완전 무조건 대박 최강 역대급 강추 레전드 미쳤".split(),
}


def words(text):
    """한글·영문 어절 → 조사 뗀 낱말 (두 글자 이상)."""
    out = []
    for w in re.findall(r"[가-힣A-Za-z]+", text):
        for j in JOSA:
            if len(w) > len(j) + 1 and w.endswith(j):
                w = w[:-len(j)]
                break
        if len(w) >= 2:
            out.append(w)
    return out


def post_links(main, blog_id):
    """본문 링크: 글감 링크(oglink)는 같은 링크가 썸네일·제목으로 두 번 나와 id로 한 번만 센다."""
    seen, links = set(), []
    for a in re.finditer(r"<a\b[^>]*__se_link[^>]*>", main):
        tag = a.group(0)
        kind = re.search(r'data-linktype="(\w+)"', tag)
        href = re.search(r'href="(https?://[^"]+)"', tag)
        if not href or not kind or kind.group(1) in ("img", "sticker"):
            continue
        lid = re.search(r'"id"\s*:\s*"([^"]+)"', html.unescape(tag))
        key = lid.group(1) if lid else (href.group(1), a.start())
        if key in seen:
            continue
        seen.add(key)
        links.append(html.unescape(href.group(1)))
    mine = re.compile(rf"^https?://(m\.)?blog\.naver\.com/{re.escape(blog_id)}\b", re.I)
    internal = [u for u in links if mine.match(u)]
    external = [u for u in links if not mine.match(u)]
    dup = len(internal) - len(set(internal))
    return internal, external, dup


def analyze_post(blog_id, log_no, title, keyword):
    """글 본문을 읽어 원고 지표와 최적화 점수(0~100)를 낸다."""
    try:
        _, body = http_get(f"https://blog.naver.com/PostView.naver?blogId={blog_id}&logNo={log_no}",
                           {"Referer": f"https://blog.naver.com/{blog_id}"})
    except NET_ERRORS:
        return None
    start = body.find("se-main-container")
    main = body[start:] if start >= 0 else body
    end = main.find('class="comment_area')
    main = main[:end] if end > 0 else main
    paragraphs = re.findall(r'<p class="se-text-paragraph[^"]*"[^>]*>(.*?)</p>', main, re.S)
    text = html.unescape(re.sub(r"<[^>]+>", "", " ".join(paragraphs)))
    text = re.sub(r"[​\s]+", " ", text).strip()
    chars = len(text.replace(" ", ""))
    m = {
        "chars": chars,
        "images": main.count("se-image-resource"),
        "videos": main.count("se-video"),
        "quotes": main.count("se-quotation-container"),
        "headings": main.count("se-section-sectionTitle"),
        "links": 0,
        "maps": min(main.count("se-placesMap"), 1),
        "title_len": len(title),
        # 띄어쓰기를 무시하고 센다 (태그는 붙여 쓰고 본문은 띄어 쓰는 경우가 많음)
        "kw_count": text.replace(" ", "").count(keyword.replace(" ", "")) if keyword else None,
    }

    # 블라이 통합분석 항목: 제목 형태소 수, 제목·본문 연관성, 형태소 과다 반복, 비속어·상업어, 링크
    internal, external, dup = post_links(main, blog_id)
    m["links"] = len(internal) + len(external)
    m["links_internal"], m["links_external"], m["links_dup"] = len(internal), len(external), dup
    m["short_links"] = sum(1 for u in external if SHORT_LINK.match(u))
    tw = [w for w in dict.fromkeys(words(title)) if w not in STOP]
    body_words = words(text)
    counts = {}
    for w in body_words:
        counts[w] = counts.get(w, 0) + 1
    joined = text.replace(" ", "")
    m["title_words"] = len(tw)
    m["title_in_body"] = round(sum(1 for w in tw if w in joined) / len(tw), 2) if tw else None
    top = sorted(((c, w) for w, c in counts.items() if w not in STOP), reverse=True)[:5]
    m["top_words"] = [[w, c] for c, w in top]
    vocab = set(words(title)) | set(body_words)  # 낱말 단위로 비교 ('대부분'이 '대부'로 잡히지 않게)
    m["flags"] = {kind: sorted(w for w in lst if w in vocab) for kind, lst in FLAG_WORDS.items()}
    m["_sig"] = {hash(joined[i:i + 6]) for i in range(0, max(0, len(joined) - 5), 2)}  # 누락 원인: 내 글끼리 중복

    checks = []  # (점수, 만점, 통과 여부, 팁)

    def add(ok_ratio, weight, tip):
        checks.append((weight * ok_ratio, weight, ok_ratio >= 0.99, tip))

    add(min(1, chars / 1500), 20, f"본문 {chars:,}자 — 1,500자 이상 권장")
    add(min(1, m["images"] / 8), 15, f"사진 {m['images']}장 — 8장 이상 권장")
    title_ok = (0.5 if 15 <= m["title_len"] <= 40 else 0.25) + (0.5 if 3 <= len(tw) <= 12 else 0.25)
    add(title_ok, 10, f"제목 {m['title_len']}자·낱말 {len(tw)}개 — 15~40자, 낱말 3~12개 권장")
    if keyword:
        k = m["kw_count"] or 0
        add(1 if 3 <= k <= 10 else (0.6 if k else 0), 15, f"대표 키워드 '{keyword}' 본문 {k}회 — 3~10회 권장")
    else:
        add(0, 15, "태그가 없어요 — 대표 키워드를 태그 첫 번째에 넣어보세요")
    rel = m["title_in_body"]
    if rel is not None:
        add(1 if rel >= 0.7 else rel / 0.7, 10,
            f"제목 낱말 중 본문에 나오는 건 {round(rel * 100)}% — 70% 이상이면 제목과 본문이 어울려요")
    over = [w for c, w in top if c > 20]
    add(0 if over else 1, 5, f"'{', '.join(over)}' 본문 {top[0][0] if top else 0}회 — 한 낱말 20회 넘으면 반복 과다로 보일 수 있어요")
    add(1 if (m["headings"] + m["quotes"]) >= 2 else 0.5, 10, "소제목·인용구로 문단 나누기")
    add(1 if (m["videos"] or m["maps"]) else 0.5, 5, "동영상이나 지도 1개 이상")
    ext = len(external)
    add(1 if not ext and not dup else 0.7 if ext <= 2 and not dup else 0.3, 5,
        f"외부 링크 {ext}개{f' · 같은 내부 링크 {dup}번 중복' if dup else ''} — 외부(특히 단축·제휴) 링크는 적을수록 안전")
    f = m["flags"]
    risky = f["비속어"] + f["금융광고"] + f["상업어"]
    add(0 if f["비속어"] else 1 if len(risky) <= 3 else 0.5, 5,
        "주의 단어: " + ", ".join(f"{k} {', '.join(v)}" for k, v in f.items() if v and k != "강조어"))
    score = round(sum(c[0] for c in checks))
    m["score"] = score
    m["tips"] = [c[3] for c in checks if not c[2]]
    return m


# ---------------------------------------------------------------- 검색

def link_keys(text):
    """HTML/JSON 안의 블로그 글 링크 (blogId, logNo) 를 등장 순서대로."""
    seen, out = set(), []
    for bid, log in re.findall(r"blog\.naver\.com(?:\\?/|%2F)([A-Za-z0-9_\-]+)(?:\\?/|%2F)(\d{9,})", text):
        key = (bid.lower(), log)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


class Search:
    """검색 결과에서 '내 블로그 글'의 위치를 찾는다."""

    def __init__(self, blog_id):
        self.blog_id = blog_id.lower()
        self.cid = os.environ.get("NAVER_CLIENT_ID", "").strip()
        self.secret = os.environ.get("NAVER_CLIENT_SECRET", "").strip()
        self.mode = "api" if self.cid and self.secret else "web"
        self.calls = 0
        self.blocked = False  # 차단이 이어지면 남은 검색은 건너뛰고 지난 결과를 쓴다
        self.deadline = time.time() + 11 * 60  # 워크플로 20분 제한 안에 저장까지 끝내도록
        self.doc_counts = {}
        self.seen = {}  # 다른 블로그 id → {키워드: 최고 순위} (키워드 순위 검색에서 본 것)

    def _web(self, params):
        """네이버 검색 페이지. 너무 자주 부르면 403/429로 막히니 한 번 쉬었다 다시 시도."""
        if self.blocked or time.time() > self.deadline:
            if not self.blocked:
                print("  검색 시간 초과 — 남은 검색은 건너뜀")
            self.blocked = True
            raise urllib.error.URLError("검색 건너뜀")
        url = "https://search.naver.com/search.naver?" + urllib.parse.urlencode(params)
        for attempt in range(2):
            self.calls += 1
            time.sleep(1.5 if not attempt else 45)
            try:
                _, text = http_get(url, {"Referer": "https://www.naver.com"})
                return text
            except urllib.error.HTTPError as e:
                if e.code not in (403, 429):
                    raise
                if attempt:
                    self.blocked = True
                    print(f"  검색 계속 차단({e.code}) — 남은 검색은 건너뛰고 지난 결과 사용")
                    raise
                print(f"  검색 차단({e.code}) — 45초 쉬고 다시 시도")

    def blog_tab(self, query, sort="sim"):
        """블로그탭 결과 순서 = 순위."""
        if self.mode == "api":
            self.calls += 1
            time.sleep(0.3)
            # 2026-07부터 검색 API는 네이버클라우드 NAVER API HUB 에서 발급·호출
            url = ("https://naverapihub.apigw.ntruss.com/search/v1/blog?"
                   + urllib.parse.urlencode({"query": query, "display": 100, "sort": sort, "format": "json"}))
            _, body = http_get(url, {"X-NCP-APIGW-API-KEY-ID": self.cid, "X-NCP-APIGW-API-KEY": self.secret})
            data = json.loads(body)
            self.doc_counts[query] = data.get("total")
            return link_keys("\n".join(i.get("link", "") for i in data.get("items", [])))
        params = {"ssc": "tab.blog.all", "query": query}
        if sort == "date":
            params["nso"] = "so:dd,p:all"
        return link_keys(self._web(params))

    def exposure(self, title, log_no, blog_tab=True, total=True):
        """제목 그대로 검색: 블로그탭(정확도·최신) 노출 여부 + 통합검색 노출 여부.
        건너뛴 항목은 None (지난 결과를 쓰라는 뜻)."""
        me = (self.blog_id, log_no)
        blog = tot = None
        if blog_tab:
            try:
                blog = "누락"
                # 인기 제목은 1페이지(30개) 밖으로 밀릴 수 있어서 마지막엔 제목을 따옴표로 정확히 검색한다
                for q, sort in ((title, "sim"), (title, "date"), (f'"{title}"', "sim")):
                    if me in self.blog_tab(q, sort):
                        blog = "노출"
                        break
            except NET_ERRORS:
                blog = "에러"
        if total:  # 통합검색은 공식 API가 없어 항상 검색 페이지를 읽는다
            try:
                tot = "노출" if me in link_keys(self._web({"query": title})) else "미노출"
            except NET_ERRORS:
                tot = "에러"
        if blog == "누락" and tot == "노출":
            blog = "노출"  # 통합검색에 떴으면 검색에 들어가 있는 글이라 누락이 아니다
        return blog, tot

    def rank(self, keyword, log_no=None):
        """키워드 블로그탭 순위 (log_no 지정 시 그 글, 아니면 내 블로그 아무 글)."""
        try:
            res = self.blog_tab(keyword)
        except NET_ERRORS:
            return {"rank": None, "error": True}
        for i, (bid, _) in enumerate(res[:30], 1):
            if bid != self.blog_id:
                kws = self.seen.setdefault(bid, {})
                kws[keyword] = min(kws.get(keyword, i), i)
        for i, (bid, log) in enumerate(res, 1):
            if bid == self.blog_id and (log_no is None or log == log_no):
                return {"rank": i, "of": len(res)}
        return {"rank": None, "of": len(res)}


class KeywordTool:
    """네이버 검색광고 API 키워드 도구 — 월간 검색량·경쟁도. 키가 없으면 비활성."""

    def __init__(self):
        self.cust = os.environ.get("NAVER_AD_CUSTOMER_ID", "").strip()
        self.key = os.environ.get("NAVER_AD_API_KEY", "").strip()
        self.secret = os.environ.get("NAVER_AD_SECRET", "").strip()
        self.enabled = bool(self.cust and self.key and self.secret)

    def volumes(self, keywords, cache, max_age_days=7):
        """월간 검색량. cache(키워드→값+날짜)를 먼저 쓰고 오래된 것만 새로 묻는다.
        API가 자주 불리면 큰 키워드도 "< 10" 으로 가려서 주는 경우가 있어,
        그런 응답이 알려진 큰 값을 덮어쓰지 않게 한다."""
        today = now_kst().strftime("%Y-%m-%d")
        fresh_after = (now_kst() - timedelta(days=max_age_days)).strftime("%Y-%m-%d")
        wanted = list(dict.fromkeys(k.replace(" ", "") for k in keywords if k.strip()))
        todo = [k for k in wanted if not (k in cache and cache[k].get("date", "") >= fresh_after)]
        if self.enabled and todo:
            for kw, v in self._query(todo).items():
                old = cache.get(kw)
                masked = v["pc"] <= 5 and v["mobile"] <= 5
                if masked and old and old["total"] > 20:
                    old["date"] = today  # 가려진 응답 — 알던 값 유지
                    continue
                cache[kw] = {**v, "date": today}
        return {k: cache[k] for k in wanted if k in cache}

    def _query(self, keywords):
        out = {}
        # 여러 개를 한 번에 물으면 일부가 "< 10" 으로 잘못 오는 경우가 있어 하나씩 묻는다
        for kw in keywords:
            ts = str(int(time.time() * 1000))
            sig = base64.b64encode(hmac.new(self.secret.encode(), f"{ts}.GET./keywordstool".encode(),
                                            hashlib.sha256).digest()).decode()
            url = "https://api.searchad.naver.com/keywordstool?" + urllib.parse.urlencode(
                {"hintKeywords": kw, "showDetail": 1})
            try:
                _, body = http_get(url, {"X-Timestamp": ts, "X-API-KEY": self.key,
                                         "X-Customer": self.cust, "X-Signature": sig})
            except NET_ERRORS as e:
                print(f"  검색광고 API 실패 ({kw}): {e}")
                continue
            rows = json.loads(body).get("keywordList", [])
            row = next((r for r in rows if r.get("relKeyword", "").upper() == kw.upper()), None)
            if row:
                pc, mo = self._count(row.get("monthlyPcQcCnt")), self._count(row.get("monthlyMobileQcCnt"))
                out[kw] = {"pc": pc, "mobile": mo, "total": pc + mo, "competition": row.get("compIdx")}
            time.sleep(0.25)
        return out

    @staticmethod
    def _count(v):
        """검색광고 API는 10 미만을 "< 10" 문자열로 준다 → 5로 본다."""
        return 5 if isinstance(v, str) and "<" in v else to_int(v)


# ---------------------------------------------------------------- 지수·진단

def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def rank_score(r):
    if not r:
        return 0.0
    for limit, s in ((3, 1.0), (10, 0.8), (30, 0.5), (100, 0.2)):
        if r <= limit:
            return s
    return 0.0


def keyword_power(k):
    """키워드 하나의 경쟁력 0~1: 순위 점수 × 검색량 크기(월 10만 = 1).
    검색량을 모르면 중간값(0.5)으로 본다."""
    vol = (k.get("volume") or {}).get("total")
    size = clamp(math.log10(vol + 1) / 5) if vol is not None else 0.5
    return rank_score(k.get("rank")) * size


# 등급 경계: 위로 갈수록 촘촘히 어려워지게 score = 100 × (i/15)^(1/2.2)
# → 준최1 29점, 준최4 55점, 최적1 75점, 최적4+ 98점
GRADE_CURVE = 2.2
GRADE_AT = [round(100 * (i / len(GRADES)) ** (1 / GRADE_CURVE), 1) for i in range(len(GRADES))]


def estimate_index(posts_12w, checked, visitors, info):
    """쭈로그 지수: 각 요소 0~1 × 가중치, 값이 없는 요소는 빼고 정규화.
    방문자 규모와 '얼마나 큰 키워드에서 상위에 뜨는지'가 등급을 좌우한다."""
    weekly = len(posts_12w) / 12
    weeks_active = len({datetime.fromisoformat(p["date"]).isocalendar()[:2] for p in posts_12w})
    judged = [c for c in checked if c["status"] in ("노출", "누락")]
    exposure = (sum(c["status"] == "노출" for c in judged) / len(judged)) if judged else None
    tj = [c for c in checked if c.get("total_search") in ("노출", "미노출")]
    total_exp = (sum(c["total_search"] == "노출" for c in tj) / len(tj)) if tj else None
    all_kws = [k for c in checked for k in c.get("keywords", [])]
    kws = [k for k in all_kws if not k.get("error")]
    ranks = [k.get("rank") for k in kws]
    # 태그 절반은 원래 큰 키워드라 평균의 2배를 만점으로. 검색이 절반 넘게 실패하면 판단 보류
    kw = clamp(2 * sum(keyword_power(k) for k in kws) / len(kws)) if kws and len(kws) * 2 >= len(all_kws) else None
    opt = [c["content"]["score"] for c in checked if c.get("content")]
    content = (sum(opt) / len(opt) / 100) if opt else None
    comments = (sum(p["comments"] for p in posts_12w) / len(posts_12w)) if posts_12w else 0
    subs = info.get("subscribers")
    engagement = clamp(0.5 * math.log1p(comments) / math.log1p(30)
                       + 0.5 * (math.log10(subs + 1) / 4 if subs else 0))
    # 오늘은 집계 중이라 빼고 평균
    full_days = visitors[:-1] if visitors and len(visitors) > 1 else visitors
    vis_avg = (sum(v["count"] for v in full_days) / len(full_days)) if full_days else None

    factors = [
        ("visitors", "방문자 규모", 30, None if vis_avg is None else clamp(math.log10(vis_avg + 1) / 4)),
        ("keyword", "키워드 경쟁력", 30, kw),
        ("exposure", "블로그탭 노출", 10, exposure),
        ("total", "통합검색 노출", 10, total_exp),
        ("pace", "발행 페이스", 10, clamp(weekly / 7)),
        ("consistency", "꾸준함", 5, clamp(weeks_active / 12)),
        ("engagement", "소통·구독", 5, engagement),
    ]
    usable = [f for f in factors if f[3] is not None]
    wsum = sum(f[2] for f in usable) or 1
    score = round(sum(f[2] * f[3] for f in usable) / wsum * 100, 1)
    gi = max(i for i, at in enumerate(GRADE_AT) if score >= at)
    return {
        "score": score,
        "grade": GRADES[gi],
        "grade_index": gi,
        "grades": GRADES,
        "grade_at": GRADE_AT,
        "factors": [{"key": k, "label": lbl, "weight": w, "value": None if v is None else round(v, 3)}
                    for k, lbl, w, v in factors],
        "stats": {
            "weekly_posts": round(weekly, 1),
            "weeks_active": weeks_active,
            "exposure_rate": None if exposure is None else round(exposure, 3),
            "total_exposure_rate": None if total_exp is None else round(total_exp, 3),
            "avg_comments": round(comments, 1),
            "avg_content_score": round(sum(opt) / len(opt)) if opt else None,
            "visitors_avg": None if vis_avg is None else round(vis_avg, 1),
            "top10_keywords": sum(1 for r in ranks if r and r <= 10),
            "best_top10_volume": max([(k.get("volume") or {}).get("total") or 0
                                      for k in kws if k.get("rank") and k["rank"] <= 10] or [0]),
        },
    }


# 단축·제휴 링크로 자주 쓰이는 주소 (네이버가 스팸 신호로 볼 수 있다고 알려진 유형)
SHORT_LINK = re.compile(r"https?://(www\.)?(3ha\.in|bit\.ly|han\.gl|me2\.do|url\.kr|vo\.la|tinyurl\.com|"
                        r"link\.coupang\.com|coupa\.ng|myrealt\.rip|abit\.ly|t\.ly|cutt\.ly|is\.gd)/", re.I)


def miss_reasons(item, checked, plist, titles, stamp, exposure_rate):
    """블로그탭 누락 글의 가능성 높은 원인 (네이버는 사유를 알려주지 않아 정황으로 추정).
    level: high 유력 · mid 가능 · info 참고"""
    out = []
    add = lambda level, title, detail: out.append({"level": level, "title": title, "detail": detail})
    c = item.get("content") or {}
    age_h = (stamp - datetime.fromisoformat(item["date"])).total_seconds() / 3600

    ranked = [k for k in item.get("keywords", []) if k.get("rank")]
    if ranked:
        k = min(ranked, key=lambda k: k["rank"])
        add("info", "검색엔 들어가 있어요 — 제목 검색에서만 밀린 것",
            f"태그 '{k['keyword']}' 검색에서 {k['rank']}위로 나와요. 진짜 누락(색인 제외)이 아니라 "
            "같은 제목·비슷한 제목 글이 많아 제목 그대로 검색했을 때 안 보이는 경우예요.")
    if age_h < 72:
        add("mid", f"발행 {round(age_h)}시간 — 아직 반영 중일 수 있어요", "보통 하루 안에, 늦으면 2~3일 뒤 반영돼요. 그 전에 지우거나 다시 올리지 마세요.")

    sig = c.get("_sig") or set()
    if sig:
        best, sim = None, 0
        for o in checked:
            os_ = (o.get("content") or {}).get("_sig")
            if o is item or not os_:
                continue
            v = len(sig & os_) / min(len(sig), len(os_))
            if v > sim:
                best, sim = o, v
        if sim >= 0.3:
            add("high", f"내 다른 글과 본문이 {round(sim * 100)}% 겹쳐요 (유사 문서)",
                f"'{best['title'][:40]}'와 문장이 많이 같아요. 네이버는 비슷한 글 중 하나만 보여줘요 — 겹치는 문단을 새로 쓰세요.")

    tw = set(words(item["title"])) - STOP
    for no, t in titles.items():
        if no == item["logNo"] or not tw:
            continue
        ow = set(words(t)) - STOP
        if ow and len(tw & ow) / len(tw | ow) >= 0.7:
            add("high", "내 예전 글과 제목이 거의 같아요", f"'{t[:40]}' — 제목이 겹치면 한쪽만 노출되기 쉬워요.")
            break

    day = item["date"][:10]
    same = sum(1 for p in plist if p["date"][:10] == day)
    if same >= 3:
        add("mid", f"같은 날 글 {same}개 발행", "짧은 시간에 몰아 올리면 일부가 늦게 반영되거나 빠질 수 있어요. 하루 1~2개 간격을 두세요.")

    links = c.get("links_external") or 0
    if c and links:
        short = c.get("short_links") or 0
        if short:
            add("mid", f"단축·제휴 링크 {short}개", "단축 주소·제휴 링크는 스팸 신호로 볼 수 있어요. 원래 주소로 바꾸거나 개수를 줄여 보세요.")
        elif links >= 3:
            add("mid", f"외부 링크 {links}개", "외부 링크가 많으면 광고성 글로 볼 수 있어요.")
    f = c.get("flags") or {}
    if f.get("비속어"):
        add("high", "비속어", ", ".join(f["비속어"]) + " — 제목·본문에서 빼세요.")
    risky = (f.get("금융광고") or []) + (f.get("상업어") or [])
    if len(risky) >= 3:
        add("mid", "광고성 단어", ", ".join(risky) + " — 많으면 상업성 글로 분류될 수 있어요.")
    over = [w for w, n in (c.get("top_words") or []) if n > 20]
    if over or (c.get("kw_count") or 0) > 15:
        add("mid", "같은 낱말 반복 과다", f"{', '.join(over) or '대표 키워드'} — 20회 넘게 반복하면 어뷰징으로 볼 수 있어요.")
    if c and (c.get("chars", 0) < 800 or c.get("images", 0) == 0):
        add("mid", "본문이 얇아요", f"글자 {c.get('chars', 0):,}자 · 사진 {c.get('images', 0)}장 — 정보가 적은 글은 뒤로 밀려요.")
    if exposure_rate is not None and exposure_rate < 0.5:
        add("high", f"다른 글도 많이 누락돼요 (노출률 {round(exposure_rate * 100)}%)",
            "글 하나가 아니라 블로그 전체 문제(저품질)일 수 있어요. 진단의 '저품질 의심'을 같이 보세요.")
    if not [o for o in out if o["level"] != "info"]:
        add("info", "쭈로그가 확인할 수 있는 원인은 없어요",
            "쭈로그가 못 보는 원인: 발행 뒤 잦은 수정, 다른 사이트·카페에 같은 글·사진, 네이버 일시 지연. "
            "2~3일 지켜보고, 그래도 누락이면 그때 본문 일부를 새로 쓰세요.")
    order = {"high": 0, "mid": 1, "info": 2}
    return sorted(out, key=lambda o: order[o["level"]])


def diagnose(idx, checked, plist, visitor_series):
    """블로그 진단 체크리스트. level: good / warn / bad."""
    st, out = idx["stats"], []

    def add(level, title, detail):
        out.append({"level": level, "title": title, "detail": detail})

    er = st["exposure_rate"]
    if er is not None:
        add("good" if er >= 0.8 else "warn" if er >= 0.5 else "bad", "블로그탭 노출",
            f"최근 글 {round(er * 100)}%가 블로그 검색에 보여요."
            + ("" if er >= 0.8 else " 누락된 글은 제목·본문 중복이나 금칙어를 점검해 보세요."))
    te = st["total_exposure_rate"]
    if te is not None:
        add("good" if te >= 0.5 else "warn" if te >= 0.2 else "bad", "통합검색 진입",
            f"최근 글 {round(te * 100)}%가 통합검색(통검)에도 떠요.")
    recent7 = sum(1 for p in plist if datetime.fromisoformat(p["date"]) >= now_kst() - timedelta(days=7))
    add("good" if recent7 >= 3 else "warn" if recent7 else "bad", "최근 7일 발행",
        f"최근 7일 동안 {recent7}개 발행. 주 3개 이상이 지수에 유리해요.")
    if len(plist) >= 2:
        dates = sorted(datetime.fromisoformat(p["date"]) for p in plist)
        gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
        mx = max(gaps)
        add("good" if mx <= 7 else "warn" if mx <= 14 else "bad", "발행 공백",
            f"최근 12주 중 가장 긴 공백 {mx}일.")
    cs = st["avg_content_score"]
    if cs is not None:
        add("good" if cs >= 80 else "warn" if cs >= 60 else "bad", "글 최적화",
            f"최근 글 평균 {cs}점. 글자 수·사진·키워드 반복을 맞추면 올라가요.")
    if len(visitor_series) >= 10:
        recent = sum(v["count"] for v in visitor_series[-5:]) / 5
        before = sum(v["count"] for v in visitor_series[-10:-5]) / 5
        if before:
            ch = (recent - before) / before
            add("good" if ch >= -0.1 else "warn" if ch >= -0.4 else "bad", "방문자 추세",
                f"최근 5일 평균 {recent:.0f}명, 그 전 5일 대비 {ch * 100:+.0f}%.")
    risk = bool(er is not None and len([c for c in checked if c['status'] in ('노출', '누락')]) >= 5 and er < 0.3)
    if risk:
        add("bad", "저품질 의심", "최근 글 대부분이 검색에 안 보여요. 블로그 전체가 밀려났을 수 있어요.")
    return out, risk


# ---------------------------------------------------------------- 다음 등급 로드맵

def reflect_estimate(plist, history, idx, stamp):
    """네이버 쪽 반영 예상. 네이버는 반영 주기를 공개하지 않아서, 쭈로그가 아는 것만 쓴다:
    지금 등급을 며칠째 유지 중인지, 마지막 긴 공백이 12주 평균에서 빠지는 날이 언제인지."""
    today = stamp.date()
    grade = idx["grade"]
    gi = GRADES.index(grade)
    days, since = 1, today.isoformat()
    for h in sorted((h for h in history if h["date"] != since), key=lambda h: h["date"], reverse=True):
        if h.get("grade") in GRADES and GRADES.index(h["grade"]) >= gi:
            days += 1
            since = h["date"]
        else:
            break
    dates = sorted({datetime.fromisoformat(p["date"]).date() for p in plist})
    gap = None
    for a, b in zip(dates, dates[1:]):
        if (b - a).days >= 14:
            gap = {"from": a.isoformat(), "to": b.isoformat(), "days": (b - a).days}
    clean_on = weeks_left = then = None
    if gap:
        end = datetime.fromisoformat(gap["to"]).date() + timedelta(weeks=12)
        if end > today:
            clean_on = end.isoformat()
            weeks_left = -(-(end - today).days // 7)
            daily = (idx.get("plan") or {}).get("goal", {}).get("daily") or []
            pick = [d for d in daily if d["weeks"] <= weeks_left] or daily[:1]
            if pick:
                sc = pick[-1]["score"]
                then = {"weeks": pick[-1]["weeks"], "score": sc,
                        "grade": GRADES[max(i for i, at in enumerate(GRADE_AT) if sc >= at)]}
    return {"grade": grade, "since": since, "days": days, "gap": gap,
            "clean_on": clean_on, "weeks_left": weeks_left, "daily_then": then}


def level_plan(idx, checked, posts_12w, vis_avg, goal_grade="최적1"):
    """다음 등급까지 몇 점이 필요한지, 무엇을 하면 몇 주 걸리는지 시뮬레이션.
    방문자·노출률·소통은 지금 그대로 둔다(보수적) — 발행과 키워드만 바꿔 본다."""
    gi = idx["grade_index"]
    if gi + 1 >= len(GRADES):
        return None
    weights = {f["key"]: f["weight"] for f in idx["factors"]}
    base = {f["key"]: f["value"] for f in idx["factors"]}
    wsum = sum(weights[k] for k, v in base.items() if v is not None) or 1

    def score(values):
        return sum(weights[k] * v for k, v in values.items() if v is not None) / wsum * 100

    target = GRADE_AT[gi + 1]
    old_kp = [[keyword_power(k) for k in c.get("keywords", [])] for c in checked]
    weeks_active = idx["stats"]["weeks_active"]

    flat_old = [kp for p in old_kp for kp in p]
    kp_now = sum(flat_old) / len(flat_old) if flat_old else 0

    def kp_of(vol, rank):
        return rank_score(rank) * clamp(math.log10(vol + 1) / 5)

    def keyword_with(n_new, new_kp):
        """새 글 n_new 개가 최근 글 목록 앞에 들어왔을 때 키워드 경쟁력.
        현실적으로 대표 태그만 제 순위에 뜨고, 두 번째는 절반, 세 번째는 못 뜬다고 본다."""
        posts = [[new_kp, new_kp * 0.5, 0.0] for _ in range(n_new)] + old_kp
        kws = [kp for i, p in enumerate(posts[:15]) for kp in (p[:3] if i < 10 else p[:1])]
        return clamp(2 * sum(kws) / len(kws)) if kws else base.get("keyword")

    def simulate(rate, new_kp, weeks):
        """주 rate 개씩, 대표 키워드 경쟁력 new_kp 인 글을 weeks 주 동안 쓰면."""
        w = min(weeks, 12)
        v = dict(base)
        v["pace"] = clamp((len(posts_12w) * (12 - w) / 12 + rate * w) / 12 / 7)
        v["consistency"] = clamp((weeks_active * (12 - w) / 12 + min(1, rate) * w) / 12)
        if v.get("keyword") is not None:
            # 이미 상위를 잘 잡는 블로그는 가정한 새 글 키워드가 오히려 평균을 깎으니 지금 실력 아래로는 안 내린다
            v["keyword"] = max(base["keyword"], keyword_with(int(rate * weeks), new_kp))
        return score(v)

    def weeks_to(rate, new_kp):
        for wk in range(1, 27):
            if simulate(rate, new_kp, wk) >= target:
                return wk
        return None

    scenarios = []
    for label, rate, new_kp in [
        ("최근 12주 평균 속도 그대로", max(0.1, idx["stats"]["weekly_posts"]), kp_now),
        ("주 3개 · 대표 키워드 월 검색 1~3천, 10위 안", 3, kp_of(2000, 7)),
        ("주 5개 · 대표 키워드 월 검색 1~3천, 10위 안", 5, kp_of(2000, 7)),
        ("매일 1개 · 대표 키워드 월 검색 3~5천, 5위 안", 7, kp_of(4000, 4)),
    ]:
        scenarios.append({"label": label, "per_week": rate, "weeks": weeks_to(rate, new_kp),
                          "after_4w": round(simulate(rate, new_kp, 4), 1),
                          "after_12w": round(simulate(rate, new_kp, 12), 1)})

    # 항목 하나만 바꿨을 때 오르는 점수
    levers = []
    for label, key, value, how in [
        ("발행 페이스", "pace", 3 / 7, "12주 동안 주 3개씩 쓰면"),
        ("꾸준함", "consistency", 1.0, "12주 동안 매주 1개 이상 쓰면"),
        ("통합검색 노출", "total", 0.8, "최근 글 80%가 통검에 뜨면"),
        ("방문자 규모", "visitors", None, None),
    ]:
        v = dict(base)
        if key == "visitors":
            if base.get("visitors") is None or not vis_avg:
                continue
            goal = round(vis_avg * 2)
            value, how = clamp(math.log10(goal + 1) / 4), f"하루 방문이 {round(vis_avg)}명 → {goal}명이 되면"
        if base.get(key) is None or base[key] >= value:
            continue
        v[key] = value
        levers.append({"label": label, "how": how, "gain": round(score(v) - idx["score"], 1)})
    if base.get("keyword") is not None:
        gain = round(score({**base, "keyword": keyword_with(5, kp_of(2000, 7))}) - idx["score"], 1)
        if gain > 0:  # 지금 키워드가 더 강하면 이 조언은 빼기
            levers.append({"label": "키워드 경쟁력", "how": "새 글 5개를 월 검색 2천 키워드 10위 안에 띄우면",
                           "gain": gain})
    levers.sort(key=lambda x: -x["gain"])

    # 장기 목표 등급(기본 최적1): 항목별 달성도 + 지금 키워드 실력을 유지한다고 볼 때의 길.
    # 다음 등급 시나리오와 달리 새 글 키워드를 따로 가정하지 않는다 — 이미 상위를 잘 잡는 블로그를 깎지 않도록.
    goal = None
    if goal_grade in GRADES and GRADES.index(goal_grade) > gi:
        goal_at = GRADE_AT[GRADES.index(goal_grade)]

        def steady(rate, weeks, **extra):
            w = min(weeks, 12)
            v = dict(base)
            v["pace"] = clamp((len(posts_12w) * (12 - w) / 12 + rate * w) / 12 / 7)
            v["consistency"] = clamp((weeks_active * (12 - w) / 12 + min(1, rate) * w) / 12)
            v.update({k: x for k, x in extra.items() if base.get(k) is not None})
            return score(v)

        def need_value(key, s_without):
            """이 항목 하나로 나머지를 채우려면 0~1 값이 얼마여야 하는지 (못 채우면 None)."""
            if base.get(key) is None:
                return None
            x = (goal_at - (s_without - weights[key] / wsum * 100 * base[key])) / (weights[key] / wsum * 100)
            return max(x, base[key]) if x <= 1 else None

        def visitors_for(x):
            return None if x is None else round(10 ** (4 * x) - 1)

        factors = [{"key": f["key"], "label": f["label"],
                    "points": round(weights[f["key"]] / wsum * 100 * f["value"], 1),
                    "max": round(weights[f["key"]] / wsum * 100, 1)}
                   for f in idx["factors"] if f["value"] is not None]

        rows = []
        for label, rate in [("주 3개", 3), ("주 5개", 5), ("매일 1개", 7)]:
            weeks = next((wk for wk in range(1, 13) if steady(rate, wk) >= goal_at), None)
            rows.append({"label": label, "weeks": weeks, "score_12w": round(steady(rate, 12), 1)})

        daily = [{"weeks": wk, "score": round(steady(7, wk), 1)} for wk in (2, 4, 6, 8, 10, 12)]
        s12 = steady(7, 12)
        finish = []
        if s12 < goal_at:
            v_need = visitors_for(need_value("visitors", s12))
            if v_need:
                finish.append({"how": f"하루 방문 {round(vis_avg or 0)}명 → 약 {v_need}명"})
            t_need = need_value("total", s12)
            if t_need is not None:
                finish.append({"how": f"통합검색 노출 {round(base['total'] * 100)}% → {math.ceil(t_need * 100)}%"})
            if base.get("total") is not None and base["total"] < 0.5:
                v_mix = visitors_for(need_value("visitors", steady(7, 12, total=0.5)))
                if v_mix:
                    finish.append({"how": f"하루 방문 약 {v_mix}명 + 통합검색 노출 50%", "best": True})
        goal = {"grade": goal_grade, "at": goal_at, "score": idx["score"], "need": round(goal_at - idx["score"], 1),
                "progress": round(idx["score"] / goal_at * 100), "visitors_now": round(vis_avg) if vis_avg else None,
                "factors": factors, "scenarios": rows, "daily": daily, "after_daily": round(s12, 1),
                "remain_after_daily": round(max(0, goal_at - s12), 1), "finish": finish}

    return {
        "next_grade": GRADES[gi + 1],
        "next_at": target,
        "need": round(max(0, target - idx["score"]), 1),
        "this_at": GRADE_AT[gi],
        "scenarios": scenarios,
        "levers": levers,
        "goal": goal,
    }


# ---------------------------------------------------------------- 경쟁 블로그

def avg_visitors(visitors):
    """5일 방문자 중 집계 중인 오늘을 뺀 평균."""
    days = visitors[:-1] if visitors and len(visitors) > 1 else visitors
    return round(sum(v["count"] for v in days) / len(days), 1) if days else None


def recent_posts(blog_id, days=30):
    """총 글 수와 최근 N일 글 수 (글 목록 첫 페이지만)."""
    url = ("https://blog.naver.com/PostTitleListAsync.naver?"
           + urllib.parse.urlencode({"blogId": blog_id, "viewdate": "", "currentPage": 1,
                                     "categoryNo": 0, "parentCategoryNo": "", "countPerPage": 30}))
    try:
        _, body = http_get(url, {"Referer": f"https://blog.naver.com/{blog_id}"})
        data = json.loads(body.replace("\\'", "'"))
    except NET_ERRORS:
        return None, None
    if data.get("resultCode") != "S":
        return None, None
    since = now_kst() - timedelta(days=days)
    rows = data.get("postList") or []
    return to_int(data.get("totalCount")), sum(1 for p in rows if parse_list_date(p.get("addDate")) >= since)


def weight_score(b):
    """블로그 체급 0~100: 방문자 50 · 구독자 20 · 최근 30일 발행 20 · 누적 글 10.
    경쟁 블로그도 똑같이 잴 수 있는 공개 지표만 쓴다."""
    vis, subs = b.get("visitors_avg"), b.get("subscribers") or 0
    if vis is None:  # 방문자 비공개면 오늘 방문자로 대신
        vis = b.get("today_visitors") or 0
    parts = [
        (50, clamp(math.log10(vis + 1) / 4)),
        (20, clamp(math.log10(subs + 1) / 4)),
        (20, clamp((b.get("posts_30d") or 0) / 30)),
        (10, clamp(math.log10((b.get("total_posts") or 0) + 1) / 3.5)),
    ]
    return round(sum(w * v for w, v in parts), 1)


def pick_competitors(seen, limit):
    """여러 키워드에서 겹칠수록, 순위가 높을수록 가까운 경쟁자."""
    ranked = sorted(seen.items(), key=lambda kv: (-len(kv[1]), sum(kv[1].values()) / len(kv[1])))
    return ranked[:limit]


def build_competitors(me, seen, limit=20):
    rows = []
    for bid, kws in pick_competitors(seen, limit):
        info = fetch_blog_info(bid)
        if not info:
            continue
        total, p30 = recent_posts(bid)
        vis = fetch_visitors(bid)
        b = {
            "blog_id": bid, "name": info.get("name"), "nickname": info.get("nickname"),
            "topic": info.get("topic"), "subscribers": info.get("subscribers"),
            "today_visitors": info.get("today_visitors"), "visitors_avg": avg_visitors(vis),
            "total_posts": total, "posts_30d": p30,
            "shared": [{"keyword": k, "rank": r} for k, r in sorted(kws.items(), key=lambda x: x[1])],
            "influencer": info.get("power_blog") or info.get("naver_mate"),
        }
        b["score"] = weight_score(b)
        rows.append(b)
        time.sleep(0.4)
    me = {**me, "score": weight_score(me), "me": True}
    everyone = sorted(rows + [me], key=lambda b: -b["score"])
    for i, b in enumerate(everyone, 1):
        b["rank"] = i

    def place(key):
        vals = sorted([b.get(key) or 0 for b in everyone], reverse=True)
        return vals.index(me.get(key) or 0) + 1

    n = len(everyone)
    return {
        "count": n,
        "my_rank": me["rank"],
        "top_percent": round(me["rank"] / n * 100) if n else None,
        "same_topic": sum(1 for b in rows if b.get("topic") and b["topic"] == me.get("topic")),
        "my_place": {"visitors_avg": place("visitors_avg"), "subscribers": place("subscribers"),
                     "posts_30d": place("posts_30d"), "total_posts": place("total_posts")},
        "averages": {k: round(sum(b.get(k) or 0 for b in rows) / len(rows), 1) if rows else None
                     for k in ("visitors_avg", "subscribers", "posts_30d", "total_posts", "score")},
        "blogs": everyone,
    }


# ---------------------------------------------------------------- 실행

def main():
    cfg = load_json(os.path.join(ROOT, "config.json"), {})
    main_id = (cfg.get("blog_id") or "").strip().lower()
    blog_id = (os.environ.get("BLOG_ID") or main_id).strip().lower()
    stamp = now_kst()
    if not blog_id:
        save_json(os.path.join(DATA_DIR, "latest.json"), {"configured": False, "updated_at": stamp.isoformat()})
        print("config.json 의 blog_id 가 비어 있습니다. 아이디를 넣고 다시 실행하세요.")
        return 0
    if blog_id == main_id:
        return collect_blog(blog_id, DATA_DIR, cfg, stamp)

    # 다른 블로그 요청 분석: data/blogs/<아이디>/ 에 따로 저장 (내 블로그 기록은 건드리지 않음)
    if not re.fullmatch(r"[a-z0-9_-]{1,40}", blog_id):
        print(f"잘못된 블로그 아이디: {blog_id!r}")
        return 1
    out = os.path.join(DATA_DIR, "blogs", blog_id)
    os.makedirs(out, exist_ok=True)
    try:
        collect_blog(blog_id, out, cfg, stamp)
        d = load_json(os.path.join(out, "latest.json"), {})
        entry = {"blog_id": blog_id, "name": (d.get("info") or {}).get("name") or d["profile"]["title"],
                 "grade": d["index"]["grade"], "score": d["index"]["score"], "updated_at": d["updated_at"]}
    except Exception as e:  # 없는 아이디 등 — 사이트가 기다리다 멈추도록 실패도 기록
        print(f"분석 실패: {e}")
        save_json(os.path.join(out, "latest.json"), {"configured": False, "blog_id": blog_id,
                                                     "error": "블로그를 찾을 수 없거나 비공개예요",
                                                     "updated_at": stamp.isoformat()})
        entry = None
    ipath = os.path.join(DATA_DIR, "blogs", "index.json")
    blogs = [b for b in load_json(ipath, []) if b["blog_id"] != blog_id]
    save_json(ipath, ([entry] if entry else []) + blogs)
    return 0


def collect_blog(blog_id, out, cfg, stamp):
    max_check = int(cfg.get("max_check_posts", 15))
    kw_posts = int(cfg.get("keyword_check_posts", 10))
    print(f"[{blog_id}] 수집 시작")
    profile, rss = fetch_rss(blog_id)
    info = fetch_blog_info(blog_id)
    total, plist = fetch_post_list(blog_id)
    visitors = fetch_visitors(blog_id)
    post_stats = fetch_post_stats(blog_id)
    stats_by_no = {p["logNo"]: p for p in post_stats}
    print(f"공감·댓글 수집 {len(post_stats)}개 글")
    posts_12w = [p for p in plist if datetime.fromisoformat(p["date"]) >= stamp - timedelta(weeks=12)]

    search = Search(blog_id)
    print(f"검색 모드: {search.mode}")
    prev = load_json(os.path.join(out, "latest.json"), {})
    prev_posts = {p["logNo"]: p for p in prev.get("posts", [])} if prev.get("blog_id") == blog_id else {}
    checked = []
    for n, p in enumerate(plist[:max_check]):
        tags = rss.get(p["logNo"], {}).get("tags", [])
        item = {
            "logNo": p["logNo"], "title": p["title"],
            "url": f"https://blog.naver.com/{blog_id}/{p['logNo']}",
            "date": p["date"], "comments": p["comments"],
            "likes": stats_by_no.get(p["logNo"], {}).get("likes"),
            "category": rss.get(p["logNo"], {}).get("category", ""), "tags": tags,
        }
        if p["searchable"]:
            # 차단을 줄이려고 검색 페이지 호출은 최근 14일 글만 매일, 나머지는 요일을 나눠 주 1회.
            # 블로그탭은 API 모드면 매일 본다.
            old = prev_posts.get(p["logNo"], {})
            daily = (stamp - datetime.fromisoformat(p["date"]) <= timedelta(days=14)
                     or int(p["logNo"]) % 7 == stamp.weekday())
            web_tab = daily or old.get("status") not in ("노출", "누락")
            web_tot = daily or old.get("total_search") not in ("노출", "미노출")
            blog, tot = search.exposure(p["title"], p["logNo"],
                                        blog_tab=search.mode == "api" or web_tab, total=web_tot)
            item["status"] = blog or old["status"]
            item["total_search"] = tot or old["total_search"]
            if item["status"] == "누락" and item["total_search"] == "노출":
                item["status"] = "노출"
            # 발행 하루 안 된 글은 아직 검색 색인 전이라 누락으로 치지 않는다 (노출률 계산에서도 빠짐)
            if item["status"] == "누락" and stamp - datetime.fromisoformat(p["date"]) < timedelta(hours=24):
                item["status"] = "반영 대기"
        else:
            item["status"], item["total_search"] = "검색 비허용", None
        item["keywords"] = [{"keyword": t, **search.rank(t, p["logNo"])}
                            for t in tags[:3 if n < kw_posts else 1]]
        item["content"] = analyze_post(blog_id, p["logNo"], p["title"], tags[0] if tags else "")
        checked.append(item)
        print(f"  {item['status']}/{item['total_search']} {item['content'] and item['content']['score']}점 {p['title'][:30]}")

    # 검색이 막혀 실패한 글은 지난 수집 결과를 그대로 쓴다 (0점 처리 방지)
    reused = 0
    for item in checked:
        old = prev_posts.get(item["logNo"])
        if not old:
            continue
        if item["status"] == "에러" and old.get("status") in ("노출", "누락"):
            item["status"], item["total_search"], reused = old["status"], old.get("total_search"), reused + 1
        elif item["total_search"] == "에러" and old.get("total_search") in ("노출", "미노출"):
            item["total_search"] = old["total_search"]
        old_kw = {k["keyword"]: k for k in old.get("keywords", []) if not k.get("error")}
        item["keywords"] = [old_kw.get(k["keyword"], k) if k.get("error") else k for k in item["keywords"]]
    if reused:
        print(f"검색 실패 {reused}개 글은 지난 결과 사용")

    watch = [{"keyword": kw, **search.rank(kw)} for kw in cfg.get("keywords", [])]

    # 지난 키워드 재확인: 최근 글 범위에서 빠졌지만 한 번이라도 10위 안에 들었던 키워드를
    # 가장 오래 확인 안 한 것부터 한 번에 최대 15개씩 다시 본다 (노출 성과의 '지금' 상태용)
    hist_path = os.path.join(out, "history.json")
    ever, checked_on = {}, {}
    for h in load_json(hist_path, []):
        if h.get("blog_id") != blog_id:
            continue
        for k, v in (h.get("kw") or {}).items():
            checked_on[k] = h["date"]
            if len(v) > 2 and v[0] and v[0] <= 10:
                ever[k] = v[2]
    current = {k["keyword"] for c in checked for k in c["keywords"]}
    due = sorted((k for k in ever if k not in current), key=lambda k: (checked_on.get(k, ""), k))
    rechecked = [{"keyword": k, "logNo": ever[k], **search.rank(k, ever[k])} for k in due[:15]]
    if rechecked:
        print(f"지난 키워드 재확인 {len(rechecked)}개")

    # 키워드 검색량 (검색광고 API 키가 있을 때)
    tool = KeywordTool()
    all_kw = ([k["keyword"] for c in checked for k in c["keywords"]] + [w["keyword"] for w in watch]
              + [r["keyword"] for r in rechecked])
    kv_path = os.path.join(DATA_DIR, "keyword_volumes.json")
    kv_cache = load_json(kv_path, {})
    vols = tool.volumes(all_kw, kv_cache)
    save_json(kv_path, kv_cache)
    for k in [k for c in checked for k in c["keywords"]] + watch + rechecked:
        k["volume"] = vols.get(k["keyword"].replace(" ", ""))
        k["docs"] = search.doc_counts.get(k["keyword"])

    # 방문자: 매 수집의 5일치를 합쳐 긴 기록으로
    vpath = os.path.join(out, "visitors.json")
    vmap = {v["date"]: v["count"] for v in load_json(vpath, []) if v.get("blog_id", blog_id) == blog_id}
    for v in visitors or []:
        vmap[v["date"]] = v["count"]
    vseries = [{"date": d, "count": c} for d, c in sorted(vmap.items())][-400:]
    save_json(vpath, [{**v, "blog_id": blog_id} for v in vseries])

    print(f"경쟁 블로그 후보 {len(search.seen)}곳")
    prev_comp = prev.get("competitors") if prev.get("blog_id") == blog_id else None
    if search.blocked and prev_comp:
        competitors = prev_comp  # 검색이 막혀 후보를 못 모았으면 지난 결과 유지
    else:
        competitors = build_competitors({
            "blog_id": blog_id, "name": info.get("name") or profile["title"], "nickname": info.get("nickname"),
            "topic": info.get("topic"), "subscribers": info.get("subscribers"),
            "today_visitors": info.get("today_visitors"), "visitors_avg": avg_visitors(visitors),
            "total_posts": total,
            "posts_30d": sum(1 for p in plist if datetime.fromisoformat(p["date"]) >= stamp - timedelta(days=30)),
            "shared": [],
        }, search.seen, int(cfg.get("competitors", 20)))
    print(f"경쟁 블로그 {competitors['count']}곳 중 {competitors['my_rank']}위")

    idx = estimate_index(posts_12w, checked, visitors, info)
    diag, risk = diagnose(idx, checked, posts_12w, vseries)
    titles = {p["logNo"]: p["title"] for p in post_stats}
    for item in checked:
        if item["status"] in ("누락", "반영 대기"):
            others = [o for o in checked if o is not item and o["status"] in ("노출", "누락")]
            rate = sum(o["status"] == "노출" for o in others) / len(others) if len(others) >= 5 else None
            item["miss"] = miss_reasons(item, checked, plist, titles, stamp, rate)
    for item in checked:
        (item.get("content") or {}).pop("_sig", None)
    idx["low_quality_risk"] = risk
    idx["plan"] = level_plan(idx, checked, posts_12w, avg_visitors(visitors), cfg.get("goal_grade", "최적1"))
    idx["reflect"] = reflect_estimate(plist, load_json(os.path.join(out, "history.json"), []), idx, stamp)

    save_json(os.path.join(out, "latest.json"), {
        "configured": True,
        "blog_id": blog_id,
        "updated_at": stamp.isoformat(),
        "search_mode": search.mode,
        "keyword_tool": tool.enabled,
        "search_calls": search.calls,
        "search_reused": reused,
        "search_blocked": search.blocked,
        "profile": profile,
        "info": info,
        "total_posts": total,
        "last_post": plist[0]["date"] if plist else None,
        "posts_12w": len(posts_12w),
        "visitors": visitors,
        "index": idx,
        "diagnosis": diag,
        "posts": checked,
        "post_stats": post_stats,
        "watch_keywords": watch,
        "competitors": competitors,
    })

    today = stamp.strftime("%Y-%m-%d")
    history = [h for h in load_json(hist_path, []) if h.get("blog_id") == blog_id and h["date"] != today]
    history.append({
        "date": today, "blog_id": blog_id,
        "score": idx["score"], "grade": idx["grade"],
        "exposure_rate": idx["stats"]["exposure_rate"],
        "total_exposure_rate": idx["stats"]["total_exposure_rate"],
        "visitors_today": visitors[-1]["count"] if visitors else info.get("today_visitors"),
        "subscribers": info.get("subscribers"),
        "total_posts": total,
        "keywords": {w["keyword"]: w.get("rank") for w in watch},
        "competitor_rank": competitors["my_rank"],
        "competitor_count": competitors["count"],
        # 어제와 비교해 점수가 왜 바뀌었는지 설명하는 데 쓴다
        "factors": {f["key"]: None if f["value"] is None else round(f["value"] * f["weight"], 2)
                    for f in idx["factors"]},
        "stats": {k: idx["stats"].get(k) for k in ("visitors_avg", "weekly_posts", "weeks_active",
                                                  "avg_comments", "top10_keywords")},
        "kw": {k["keyword"]: [k.get("rank"), (k.get("volume") or {}).get("total"), c["logNo"]]
               for c in checked for k in c.get("keywords", []) if not k.get("error")}
              | {r["keyword"]: [r.get("rank"), (r.get("volume") or {}).get("total"), r["logNo"], "r"]
                 for r in rechecked if not r.get("error") and r["keyword"] not in current},  # "r" = 재확인
    })
    save_json(hist_path, history[-400:])
    print(f"완료: {idx['grade']} ({idx['score']}점), 블로그탭 {idx['stats']['exposure_rate']}, "
          f"통검 {idx['stats']['total_exposure_rate']}, 검색 {search.calls}회")
    return 0


if __name__ == "__main__":
    sys.exit(main())
