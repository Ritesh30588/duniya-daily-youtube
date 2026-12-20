"""
Duniya Daily - YouTube Shorts Automation
RSS (same feeds as Instagram) -> Groq (script) -> Edge-TTS (voice) -> Pillow + FFmpeg -> YouTube upload

Optional:
  STORY_URL      - build the Short from this exact article URL (sent by the Instagram pipeline)
  STORY_TITLE    - headline/title for STORY_URL (fallback if the article page can't be fetched)
  STORY_SOURCE   - credit name for STORY_URL (e.g. BBC)
  STORY_CATEGORY - category badge for STORY_URL (e.g. world, tech, ai, india, markets)
  YT_PRIVACY     - public (default) / unlisted / private
  VOICE, VOICE_RATE, VOICE_PITCH - Edge-TTS voice tuning
  DRY_RUN        - 1/true: build voice + video but do NOT upload to YouTube
  SET_PRIVATE_VIDEO_ID - just make this existing video private, then exit

No face. No personal voice. Fully automated.
"""

import os
import io
import re
import sys
import math
import json
import html as html_lib
import random
import asyncio
import subprocess

import requests
import feedparser
import edge_tts
from PIL import Image, ImageDraw, ImageFont, ImageFilter

# ---------------- CONFIG ----------------
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
YT_CLIENT_ID = os.getenv("YT_CLIENT_ID")
YT_CLIENT_SECRET = os.getenv("YT_CLIENT_SECRET")
YT_REFRESH_TOKEN = os.getenv("YT_REFRESH_TOKEN")
STORY_URL = (os.getenv("STORY_URL") or "").strip()
STORY_TITLE = (os.getenv("STORY_TITLE") or "").strip()
STORY_SOURCE = (os.getenv("STORY_SOURCE") or "").strip()
STORY_CATEGORY = (os.getenv("STORY_CATEGORY") or "").strip().lower()
YT_PRIVACY = (os.getenv("YT_PRIVACY") or "public").strip().lower()
if YT_PRIVACY not in ("private", "unlisted", "public"):
    YT_PRIVACY = "public"
SET_PRIVATE_VIDEO_ID = (os.getenv("SET_PRIVATE_VIDEO_ID") or "").strip()

IG_REPO = "Ritesh30588/duniya-daily"
IG_FEEDS_URL = f"https://raw.githubusercontent.com/{IG_REPO}/main/feeds.txt"
FALLBACK_FEEDS = [
    ("tech", "https://techcrunch.com/feed/"),
    ("tech", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
    ("ai", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("india", "https://feeds.feedburner.com/ndtvnews-india-news"),
    ("markets", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("world", "https://feeds.bbci.co.uk/news/world/rss.xml"),
]

VOICE = (os.getenv("VOICE") or "en-IN-NeerjaNeural").strip()  # Free Edge-TTS Indian-English female voice (picked by ear)
VOICE_RATE = (os.getenv("VOICE_RATE") or "+6%").strip()        # natural talking speed (+18% sounded rushed/robotic)
VOICE_PITCH = (os.getenv("VOICE_PITCH") or "+0Hz").strip()     # Neerja sounds best at her natural pitch
DRY_RUN = (os.getenv("DRY_RUN") or "").strip().lower() in ("1", "true", "yes", "on")
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

W, H = 1080, 1920  # Vertical Shorts size

# Sponsored / non-news items to skip
JUNK = re.compile(r"(?i)(sponsored|giveaway|promo code|coupon|how i get|deals?\s*:)")


# ---------------- 1. YOUTUBE ACCESS TOKEN ----------------
def get_youtube_access_token():
    resp = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "grant_type": "refresh_token",
            "client_id": YT_CLIENT_ID,
            "client_secret": YT_CLIENT_SECRET,
            "refresh_token": YT_REFRESH_TOKEN,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


# ---------------- 2. STORY SOURCE ----------------
def _meta(page, name):
    p1 = r'<meta[^>]+(?:property|name)=["\']' + re.escape(name) + r'["\'][^>]+content=["\']([^"\']+)["\']'
    p2 = r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']' + re.escape(name) + r'["\']'
    m = re.search(p1, page, re.I) or re.search(p2, page, re.I)
    return html_lib.unescape(m.group(1)).strip() if m else ""


def _extract_article_media(page):
    """Pull article body text, photos and video flag from a news article page (BBC + generic)."""
    content, images, has_video = "", [], False
    paragraphs, img_models = [], []

    def walk(o):
        if isinstance(o, dict):
            t, md = o.get("type"), o.get("model")
            if t == "paragraph" and isinstance(md, dict) and md.get("text"):
                paragraphs.append(str(md["text"]).strip())
            if t == "rawImage" and isinstance(md, dict) and md.get("locator"):
                img_models.append(md)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', page, re.S)
    if m:
        try:
            walk(json.loads(m.group(1)))
        except Exception as ex:
            print(f"[article] next-data parse failed: {ex}")

    bad = re.compile(r"(?i)^(copyright|watch:|more on this story|read about|follow bbc|sign up|getty images|image source|image caption)")
    seen = []
    for p in paragraphs:
        p = re.sub(r"\s+", " ", p).strip()
        if len(p) < 45 or bad.search(p) or p in seen:
            continue
        seen.append(p)
    content = "\n".join(seen)[:4000]

    for md in img_models:
        loc = str(md.get("locator", "")).strip()
        if not loc or "images/ic/" in loc:
            continue  # skip video thumbnails
        if loc.startswith("http"):
            images.append(loc.replace("$widthxn", "1024xn"))
        elif loc.startswith("ichef.bbci.co.uk"):
            images.append("https://" + loc.replace("$widthxn", "1024xn"))
        else:
            origin = md.get("originCode") or "cpsprodpb"
            images.append(f"https://ichef.bbci.co.uk/news/1024/{origin}/{loc.lstrip('/')}")
    images = list(dict.fromkeys(images))

    has_video = bool(re.search(r"urn:bbc:pips:pid:", page)) or bool(
        re.search(r'"@type"\s*:\s*"VideoObject"|property="og:video', page)
    )

    if not content:
        ps = re.findall(r"<p[^>]*>(.*?)</p>", page, re.S | re.I)
        generic = []
        for p in ps:
            t = html_lib.unescape(re.sub(r"<[^>]+>", " ", p))
            t = re.sub(r"\s+", " ", t).strip()
            if len(t) >= 60 and t not in generic:
                generic.append(t)
        content = "\n".join(generic)[:4000]

    if not images:
        og = _meta(page, "og:image") or _meta(page, "twitter:image")
        if og:
            images = [og]

    return content, images[:5], has_video


def fetch_story_from_url(url):
    r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    page = r.text
    title = _meta(page, "og:title") or _meta(page, "twitter:title")
    if not title:
        m = re.search(r"<title>(.*?)</title>", page, re.S | re.I)
        title = html_lib.unescape(m.group(1)).strip() if m else "News story"
    content, images, has_video = _extract_article_media(page)
    summary = _meta(page, "og:description") or _meta(page, "description")
    return {
        "title": title,
        "summary": summary,
        "content": content,
        "images": images,
        "has_video": has_video,
        "link": url,
        "image": _meta(page, "og:image"),
        "source": STORY_SOURCE or url.split("/")[2].replace("www.", ""),
        "category": "world",
    }


def load_feeds():
    try:
        r = requests.get(IG_FEEDS_URL, timeout=30)
        r.raise_for_status()
        feeds = []
        for line in r.text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) >= 2:
                feeds.append((parts[0], parts[1]))
        if feeds:
            print(f"[feeds] loaded {len(feeds)} feeds from Instagram pipeline")
            return feeds
    except Exception as ex:
        print(f"[feeds] could not load Instagram feeds: {ex}")
    return FALLBACK_FEEDS


def fetch_news():
    entries = []
    for category, url in load_feeds():
        try:
            feed = feedparser.parse(url)
            for e in feed.entries[:6]:
                title = e.get("title", "").strip()
                if not title or JUNK.search(title):
                    continue
                image = ""
                if e.get("media_content"):
                    image = e["media_content"][0].get("url", "")
                elif e.get("media_thumbnail"):
                    image = e["media_thumbnail"][0].get("url", "")
                elif e.get("enclosures"):
                    for enc in e["enclosures"]:
                        if "image" in enc.get("type", ""):
                            image = enc.get("href", "")
                            break
                entries.append(
                    {
                        "title": title,
                        "link": e.get("link", ""),
                        "summary": re.sub(r"<[^>]+>", " ", e.get("summary", ""))[:500],
                        "image": image,
                        "source": feed.feed.get("title", "News"),
                        "category": category,
                    }
                )
        except Exception as ex:
            print(f"[RSS] skip {url}: {ex}")
    if not entries:
        return None
    return random.choice(entries)


# ---------------- 3. GROQ: SCRIPT + HEADLINE ----------------
# Labels the model sometimes leaves in the script ("First 3 seconds:", "बीच:") would be read aloud.
_LABEL = re.compile(
    r"(?i)(?:^|(?<=[\s.!?।\"'”’]))(?:"
    r"(?:first|last|next|final)\s+\d+\s*(?:-\s*\d+\s*)?(?:sec(?:ond)?s?|s)|hook|intro|middle|body|ending|outro|cta|call to action|voice\s*over|script"
    r"|पहले\s*\d*\s*सेकंड(?:्स)?|आखिरी\s*\d*\s*सेकंड(?:्स)?|अंतिम\s*\d*\s*सेकंड(?:्स)?|बीच|हुक|सीटीए|मिडिल"
    r")\s*(?:\([^)]*\))?\s*[:：\-–]\s*"
)


def _clean_spoken(text):
    text = _LABEL.sub(" ", text or "")
    text = re.sub(r"[\"“”‘’*_#\[\]]", "", text)
    text = re.sub(r"(?<!\w)'|'(?!\w)", "", text)
    return re.sub(r"\s+", " ", text).strip()


def groq_generate(news):
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    article_text = (news.get("content") or news.get("summary") or "")[:3000]
    prompt = f"""
You are a YouTube Shorts scriptwriter for "Duniya Daily", an Indian news channel.

News title: {news['title']}
Summary: {news['summary']}
Source: {news['source']}
Category: {news.get('category', 'news')}

Article text:
{article_text}

Write a 40-second YouTube Short voiceover script in Hinglish (Hindi + English mix, Roman script) based strictly on the article above.
Requirements:
- LANGUAGE: real everyday Hinglish, the way young Indians talk. Mostly Hindi sentence structure and Hindi words (hai, ki, ke, mein, se, ab, kya, kyunki, matlab, log, paisa), with English only for common terms (bank, police, cyber, account, phone, launch). Roughly 60-70% Hindi words.
  Good: "Bank of Maharashtra se 92 crore rupaye ki cyber chori ho gayi!"
  Bad (too English): "A massive cyber hit! 92 crore stolen from Bank of Maharashtra."
  Never write full English sentences. Do not start with "Hey guys".
- First 3 seconds: a strong hook.
- Middle: explain the key facts simply - what happened, who is involved, important numbers/details from the article.
- Do NOT invent facts. Do NOT force an India angle unless the article itself mentions India or it is clearly relevant.
- Last 4 seconds: CTA to subscribe "Duniya Daily".
- Total words: max 105. Short, punchy sentences.
- Write it exactly as it will be spoken, like a friendly anchor talking to a friend. NO section labels (no "Hook:", "First 3 seconds:", "Middle:", "CTA:"), no quotes, no stage directions.

Return ONLY valid JSON (no markdown, no code fences):
{{
  "script": "full voiceover script here",
  "tts_script": "the SAME script, word for word, written in Devanagari (Hindi script) so a Hindi voice reads it naturally. Write English words phonetically in Devanagari (e.g. Apple -> ऐपल, launch -> लॉन्च). Use commas and full stops (।) where a person would naturally pause. Keep numbers as digits.",
  "headline": "short punchy English headline, max 55 chars, correct spelling, wrap the 1-2 key words or numbers in square brackets like [this]",
  "caption": "2-3 line YouTube description in Hinglish (mostly Hindi words, Roman script)",
  "hashtags": "#Shorts #News #WorldNews #IndiaNews #DuniyaDaily",
  "video_keywords": "2-4 English words for generic stock footage matching this story"
}}
"""
    models = [
        {"model": "openai/gpt-oss-20b", "max_completion_tokens": 2048, "reasoning_effort": "low"},
        {"model": "llama-3.3-70b-versatile", "max_tokens": 1024},
        {"model": "llama-3.1-8b-instant", "max_tokens": 1024},
    ]

    last_err = ""
    for base_cfg in models:
        cfg = dict(base_cfg)
        model = cfg.pop("model")
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.7,
            "response_format": {"type": "json_object"},
            **cfg,
        }
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers=headers,
            json=payload,
            timeout=90,
        )
        if not r.ok:
            print(f"GROQ STATUS ({model}): {r.status_code}")
            print(f"GROQ ERROR ({model}): {r.text[:500]}")
            last_err = f"{model}: {r.status_code}"
            continue

        content = r.json()["choices"][0]["message"]["content"] or ""
        content = content.replace("```json", "").replace("```", "").strip()
        start = content.find("{")
        end = content.rfind("}") + 1
        if start < 0 or end <= start:
            print(f"GROQ EMPTY/INVALID JSON ({model})")
            last_err = f"{model}: invalid json"
            continue
        try:
            data = json.loads(content[start:end])
        except Exception as ex:
            print(f"GROQ JSON PARSE ERROR ({model}): {ex}")
            last_err = f"{model}: json parse"
            continue

        print(f"[groq] model used: {model}")
        data.setdefault("script", f"{news['title']}. Subscribe to Duniya Daily for daily news.")
        data.setdefault("headline", news["title"][:55])
        data.setdefault("caption", news["summary"][:200])
        data.setdefault("hashtags", "#Shorts #TechNews #AINews #IndiaNews #DuniyaDaily")
        data.setdefault("video_keywords", "news")
        data["script"] = _clean_spoken(data["script"])
        tts = _clean_spoken(data.get("tts_script") or "")
        if not re.search(r"[\u0900-\u097F]", tts):
            tts = data["script"]  # model skipped Devanagari: read the Roman script instead
        data["tts_script"] = tts
        return data

    raise Exception(f"Groq API request failed on all models ({last_err})")


# ---------------- 4. EDGE-TTS VOICE ----------------
# One long TTS call reads everything in the same flat tone, which is what sounds robotic.
# Instead: speak sentence by sentence (hook a bit livelier, sign-off a bit calmer),
# put short human-like breaths between sentences, then warm + level the audio with FFmpeg.
def _num(value, unit):
    m = re.match(r"^\s*([+-]?\d+(?:\.\d+)?)\s*" + unit + r"\s*$", value or "", re.I)
    return float(m.group(1)) if m else 0.0


def _fmt(n, unit):
    n = int(round(n))
    return f"{'+' if n >= 0 else '-'}{abs(n)}{unit}"


def _split_sentences(text):
    text = re.sub(r"\s+", " ", text or "").strip()
    parts = re.split(r"(?<=[.!?।])\s+", text)
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if out and len(p) < 18:  # glue tiny fragments to the previous sentence
            out[-1] = f"{out[-1]} {p}"
        else:
            out.append(p)
    return out or [text]


async def _tts_one(text, path, rate, pitch):
    communicate = edge_tts.Communicate(text, VOICE, rate=rate, pitch=pitch)
    await communicate.save(path)


def _silence(path, seconds):
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
        "-t", f"{seconds:.2f}", "-c:a", "libmp3lame", "-b:a", "48k", path,
    ], check=True)


# Warm, broadcast-style polish: cut rumble, a little body + presence, soften harsh "s",
# gentle compression, then loudness-normalise for Shorts (-14 LUFS).
VOICE_FILTER = (
    "highpass=f=70,"
    "equalizer=f=200:t=q:w=1:g=2.5,"
    "equalizer=f=3200:t=q:w=1.2:g=1.5,"
    "equalizer=f=7500:t=q:w=2:g=-2,"
    "acompressor=threshold=-20dB:ratio=2.5:attack=15:release=200:makeup=2,"
    "loudnorm=I=-14:TP=-1.5:LRA=9"
)


def make_voice(script, path="voice.mp3"):
    base_rate = _num(VOICE_RATE, "%")
    base_pitch = _num(VOICE_PITCH, "Hz")
    sentences = _split_sentences(script)
    print(f"[tts] voice={VOICE} rate={VOICE_RATE} pitch={VOICE_PITCH} sentences={len(sentences)}")
    pieces = []
    try:
        last = len(sentences) - 1
        for i, sent in enumerate(sentences):
            if i == 0:                   # hook: a touch more energy
                r, p = base_rate + 4, base_pitch + 2
            elif i == last and last > 0:  # sign-off / CTA: calmer, friendlier
                r, p = base_rate - 3, base_pitch - 1
            else:                        # tiny natural variation, like a real speaker
                r, p = base_rate + random.choice([-2, 0, 1, 2]), base_pitch + random.choice([-1, 0, 1])
            seg = f"tts_{i:02d}.mp3"
            asyncio.run(_tts_one(sent, seg, _fmt(r, "%"), _fmt(p, "Hz")))
            pieces.append(seg)
            if i < last:
                gap = f"gap_{i:02d}.mp3"
                _silence(gap, 0.38 if i == 0 else random.uniform(0.20, 0.30))
                pieces.append(gap)
        with open("tts_list.txt", "w") as f:
            for seg in pieces:
                f.write(f"file '{seg}'\n")
        raw = "voice_raw.wav"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "tts_list.txt",
            "-ar", "24000", "-ac", "1", raw,
        ], check=True)
    except Exception as ex:
        print(f"[tts] sentence mode failed ({ex}); falling back to one-shot TTS")
        raw = "voice_raw.mp3"
        asyncio.run(_tts_one(re.sub(r"\s+", " ", script).strip(), raw, VOICE_RATE, VOICE_PITCH))
    try:
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-i", raw, "-af", VOICE_FILTER,
            "-ar", "44100", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "128k", path,
        ], check=True)
    except Exception as ex:
        print(f"[tts] audio polish failed ({ex}); using unprocessed voice")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", raw, "-c:a", "libmp3lame", path], check=True)
    return path


# ---------------- 5. STOCK VIDEO (keyless: Pexels / Coverr / Mixkit / Pixabay) ----------------
UA_BROWSER = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "in", "on", "at", "to", "for", "from",
    "with", "by", "as", "is", "are", "was", "were", "be", "been", "it", "its",
    "this", "that", "these", "those", "after", "over", "under", "into", "amid",
    "new", "news", "says", "said", "will", "could", "would", "may", "might",
    "about", "against", "before", "during", "between", "more", "most", "than",
}


def _clean_words(text):
    words = re.findall(r"[a-zA-Z]{3,}", (text or "").lower())
    return [w for w in words if w not in STOPWORDS]


def _get_html(url, timeout=25, retries=1):
    for _ in range(retries + 1):
        try:
            r = requests.get(
                url,
                timeout=timeout,
                headers={
                    "User-Agent": UA_BROWSER,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            if r.status_code == 200:
                return r.text
            print(f"[stock] {url.split('?')[0]} -> HTTP {r.status_code}")
        except Exception as ex:
            print(f"[stock] {url.split('?')[0]} error: {ex}")
    return ""


def pexels_scrape(query):
    """Pexels search page (no API key). Prefers portrait 1080x1920 clips."""
    url = f"https://www.pexels.com/search/videos/{requests.utils.quote(query)}/?orientation=portrait"
    html = _get_html(url)
    if not html:
        return []
    urls = list(dict.fromkeys(re.findall(
        r'https://videos\.pexels\.com/video-files/\d+/[^"\'\s\\]+\.mp4', html
    )))

    def score(u):
        name = u.rsplit("/", 1)[-1]
        if "_1080_1920_" in name:
            return 6
        if "_720_1280_" in name:
            return 5
        if "_1920_1080_" in name:
            return 4
        if "_1280_720_" in name:
            return 3
        if "_uhd_" in name or "_sd_" in name or "_tiny" in name:
            return 0
        return 2

    by_id = {}
    for u in urls:
        m = re.search(r"/video-files/(\d+)/", u)
        if not m:
            continue
        vid, s = m.group(1), score(u)
        if s <= 0:
            continue
        if vid not in by_id or s > by_id[vid][0]:
            by_id[vid] = (s, u)

    ordered = []
    for s in sorted({x[0] for x in by_id.values()}, reverse=True):
        group = [u for sc, u in by_id.values() if sc == s]
        random.shuffle(group)
        ordered.extend(group)
    return [{"url": u, "credit": "Video via Pexels"} for u in ordered[:8]]


def coverr_scrape(query):
    """Coverr search page (no API key)."""
    url = f"https://coverr.co/s?q={requests.utils.quote(query)}"
    html = _get_html(url)
    if not html:
        return []
    slugs = list(dict.fromkeys(re.findall(
        r'https://cdn\.coverr\.co/videos/([^/"\']+)/(?:1080p|720p)\.mp4', html
    )))
    slugs = [
        s for s in slugs
        if not re.search(r"(paywall|banner-whatsapp|walking-to-the-mountain)", s)
    ]
    random.shuffle(slugs)
    return [
        {"url": f"https://cdn.coverr.co/videos/{s}/1080p.mp4", "credit": "Video via Coverr"}
        for s in slugs[:8]
    ]


def mixkit_scrape(query):
    """Mixkit tag page (no API key, free license)."""
    slug = "-".join(_clean_words(query)) or "news"
    html = _get_html(f"https://mixkit.co/free-stock-video/{slug}/")
    if not html:
        return []
    urls = list(dict.fromkeys(re.findall(
        r'https://assets\.mixkit\.co/videos/\d+/\d+-(?:1080|720)\.mp4', html
    )))
    best = {}
    for u in urls:
        m = re.search(r"/videos/(\d+)/", u)
        if not m:
            continue
        vid, q = m.group(1), (1080 if "-1080.mp4" in u else 720)
        if vid not in best or q > best[vid][0]:
            best[vid] = (q, u)
    urls = [u for _, u in sorted(best.values(), key=lambda x: -x[0])]
    random.shuffle(urls)
    return [{"url": u, "credit": "Video via Mixkit"} for u in urls[:6]]


def pixabay_scrape(query):
    """Pixabay search page (no API key). Uses the _medium.mp4 variant."""
    url = f"https://pixabay.com/videos/search/{requests.utils.quote(query)}/"
    html = _get_html(url)
    if not html:
        return []
    tiny = list(dict.fromkeys(re.findall(
        r'https://cdn\.pixabay\.com/video/[^"\'\s\\]+_tiny\.mp4', html
    )))
    random.shuffle(tiny)
    return [
        {"url": u.replace("_tiny.mp4", "_medium.mp4"), "credit": "Video via Pixabay"}
        for u in tiny[:6]
    ]


STOCK_SOURCES = (pexels_scrape, coverr_scrape, mixkit_scrape, pixabay_scrape)


def fetch_stock_clips(query, category=""):
    """Return a list of candidate stock clips, trying the full query first, then simpler terms."""
    terms = []
    q = (query or "").strip()
    if q:
        terms.append(q)
    for w in _clean_words(q):
        if w not in terms:
            terms.append(w)
    for extra in (category, "news", "city"):
        if extra and extra not in terms:
            terms.append(extra)
    terms = terms[:5]

    for term in terms:
        for source in STOCK_SOURCES:
            try:
                clips = source(term)
            except Exception as ex:
                print(f"[stock] {source.__name__}('{term}') error: {ex}")
                clips = []
            if clips:
                print(f"[stock] {source.__name__}('{term}') -> {len(clips)} clip(s)")
                return clips
    return []


def download_file(url, dest):
    if not url:
        return None
    try:
        r = requests.get(url, timeout=120, headers={"User-Agent": UA_BROWSER})
        r.raise_for_status()
        if len(r.content) < 100_000:
            return None
        with open(dest, "wb") as f:
            f.write(r.content)
        return dest
    except Exception as ex:
        print(f"[download] {ex}")
        return None


def is_valid_video(path):
    try:
        r = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_type,width,height",
                "-of", "default=noprint_wrappers=1", path,
            ],
            capture_output=True, text=True, timeout=30,
        )
        out = r.stdout or ""
        return r.returncode == 0 and "codec_type=video" in out and "width=" in out
    except Exception as ex:
        print(f"[ffprobe] {ex}")
        return False


# ---------------- 6. IMAGE / OVERLAY ----------------
def download_image(url):
    if not url:
        return None
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 200 and "image" in r.headers.get("Content-Type", ""):
            return r.content
    except Exception as ex:
        print(f"[IMG] failed: {ex}")
    return None


def _gradient():
    img = Image.new("RGB", (W, H))
    draw = ImageDraw.Draw(img)
    top = (12, 18, 48)
    bottom = (48, 12, 70)
    for y in range(H):
        t = y / H
        color = (
            int(top[0] + (bottom[0] - top[0]) * t),
            int(top[1] + (bottom[1] - top[1]) * t),
            int(top[2] + (bottom[2] - top[2]) * t),
        )
        draw.line([(0, y), (W, y)], fill=color)
    return img


FONT_CANDIDATES = [
    FONT_BOLD,
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]


def _font(size):
    for path in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def _headline_words(text):
    """Split headline into (word, highlighted) pairs; [bracketed] words are highlighted amber."""
    parts = re.split(r"(\[[^\]]+\])", text or "")
    words = []
    for part in parts:
        hl = part.startswith("[") and part.endswith("]")
        clean = re.sub(r"[\[\]]", "", part).strip()
        for w in clean.split():
            if words and re.fullmatch(r"[.,:;!?%)\]}]+", w):
                prev_w, prev_hl = words[-1]
                words[-1] = (prev_w + w, prev_hl)
            else:
                words.append((w, hl))
    return words or [("News Update", False)]


def _wrap_words(draw, words, font, max_w):
    lines, current = [], []
    for word, hl in words:
        trial = " ".join(w for w, _ in (current + [(word, hl)]))
        if current and draw.textlength(trial, font=font) > max_w:
            lines.append(current)
            current = [(word, hl)]
        else:
            current.append((word, hl))
    if current:
        lines.append(current)
    return lines


def _draw_headline(draw, lines, font, center_y, line_h, bg_fill=None, bg_pad=22, shadow=False):
    block_h = len(lines) * line_h
    y = center_y - block_h // 2
    space = draw.textlength(" ", font=font)
    for line in lines:
        widths = [draw.textlength(w, font=font) for w, _ in line]
        total = sum(widths) + space * (len(line) - 1)
        x = (W - total) / 2
        if bg_fill:
            draw.rounded_rectangle(
                [x - bg_pad, y - 8, x + total + bg_pad, y + line_h - 12],
                radius=16, fill=bg_fill,
            )
        cx = x
        for (word, hl), ww in zip(line, widths):
            fill = (255, 200, 0, 255) if hl else (255, 255, 255, 255)
            if shadow:
                draw.text((cx + 3, y + 3), word, font=font, fill=(0, 0, 0, 200))
            draw.text((cx, y), word, font=font, fill=fill)
            cx += ww + space
        y += line_h


CATEGORY_LABELS = {
    "tech": "TECH", "ai": "AI", "india": "INDIA", "markets": "MARKETS",
    "world": "WORLD", "business": "BUSINESS", "news": "NEWS",
}


def _draw_branding(draw, source, category):
    label = CATEGORY_LABELS.get((category or "").lower(), "NEWS")
    badge = f"{label}  \u2022  NEWS UPDATE"
    bf = _font(36)
    bw = draw.textlength(badge, font=bf)
    draw.rounded_rectangle(
        [(W - bw) // 2 - 32, 96, (W + bw) // 2 + 32, 162],
        radius=33, fill=(220, 30, 30, 240),
    )
    draw.text(((W - bw) // 2, 110), badge, font=bf, fill=(255, 255, 255, 255))

    if source:
        sf = _font(28)
        s_text = f"Source: {source}"
        sw = draw.textlength(s_text, font=sf)
        draw.text(((W - sw) // 2, H - 244), s_text, font=sf, fill=(235, 235, 235, 235))

    brand = "DUNIYA DAILY"
    brand_font = _font(46)
    bw2 = draw.textlength(brand, font=brand_font)
    draw.rounded_rectangle(
        [(W - bw2) // 2 - 26, H - 196, (W + bw2) // 2 + 26, H - 112],
        radius=18, fill=(0, 0, 0, 165),
    )
    draw.text(((W - bw2) // 2, H - 184), brand, font=brand_font, fill=(255, 200, 0, 255))


def create_title_card(headline, image_bytes=None, out="bg.jpg", source="", category=""):
    base = None
    if image_bytes:
        try:
            pic = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            ratio = max(W / pic.width, H / pic.height)
            pic = pic.resize((int(pic.width * ratio), int(pic.height * ratio)), Image.LANCZOS)
            left = (pic.width - W) // 2
            top = (pic.height - H) // 2
            pic = pic.crop((left, top, left + W, top + H))
            base = pic.filter(ImageFilter.GaussianBlur(radius=6))
        except Exception:
            base = None
    if base is None:
        base = _gradient()

    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(H):
        edge = abs(y - H / 2) / (H / 2)  # 0 center -> 1 top/bottom
        sd.line([(0, y), (W, y)], fill=(4, 8, 26, int(110 + 95 * edge)))
    img = Image.alpha_composite(base.convert("RGBA"), shade)
    draw = ImageDraw.Draw(img)

    big = _font(74)
    lines = _wrap_words(draw, _headline_words(headline), big, W - 150)[:5]
    _draw_headline(draw, lines, big, H // 2, 96, shadow=True)
    _draw_branding(draw, source, category)

    img.convert("RGB").save(out, "JPEG", quality=92)
    return out


def create_overlay(headline, out="overlay.png", source="", category="", headline_y=None, max_lines=5):
    """Transparent PNG overlay (headline + badge + brand) for video/photo background."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    big = _font(74)
    lines = _wrap_words(draw, _headline_words(headline), big, W - 150)[:max_lines]
    _draw_headline(draw, lines, big, H // 2 if headline_y is None else headline_y, 96, bg_fill=(0, 0, 0, 170))
    _draw_branding(draw, source, category)

    img.save(out)
    return out


# ---------------- 7. FFMPEG VIDEO ----------------
def media_duration(path):
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=30,
        )
        return float((r.stdout or "0").strip())
    except Exception:
        return 0.0


def download_source_video(url, out="source.mp4"):
    """Download the article's embedded video via yt-dlp (returns None on failure)."""
    try:
        cmd = [
            sys.executable, "-m", "yt_dlp",
            "--no-warnings", "--no-playlist",
            "-f", "bv*[height<=720]+ba/b[height<=720]/b",
            "--merge-output-format", "mp4",
            "-o", out, url,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if res.returncode != 0:
            tail = (res.stderr or res.stdout or "").strip().splitlines()[-3:]
            print("[video] yt-dlp failed:", " | ".join(tail)[:300])
            return None
        if os.path.exists(out) and is_valid_video(out):
            return out
    except Exception as ex:
        print(f"[video] source video error: {ex}")
    return None


def download_article_photos(urls, limit=4):
    """Download article photos as local jpg files."""
    paths = []
    for i, url in enumerate((urls or [])[:limit], 1):
        data = download_image(url)
        if not data:
            continue
        try:
            Image.open(io.BytesIO(data)).verify()
        except Exception:
            continue
        p = f"article_photo_{i}.jpg"
        with open(p, "wb") as f:
            f.write(data)
        paths.append(p)
    return paths


def _render_image_scene(photo_path, overlay_path, duration, out):
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-loop", "1", "-framerate", "30", "-t", f"{duration:.3f}", "-i", photo_path,
        "-loop", "1", "-framerate", "30", "-t", f"{duration:.3f}", "-i", overlay_path,
        "-filter_complex",
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "zoompan=z='min(1+0.0007*on,1.12)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        "d=1:s=1080x1920:fps=30,eq=brightness=-0.10[bg];"
        "[1:v]format=rgba,fade=t=in:st=0:d=0.4:alpha=1[ov];"
        "[bg][ov]overlay=0:0:shortest=1[v]",
        "-map", "[v]", "-t", f"{duration:.3f}", "-r", "30", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        out,
    ]
    subprocess.run(cmd, check=True)
    return out


def _render_landscape_video_scene(video_path, start, overlay_top_path, duration, out):
    """Landscape news clip as a sharp 16:9 card over a blurred copy, headline on top."""
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-stream_loop", "-1", "-ss", f"{start:.2f}", "-t", f"{duration:.3f}", "-i", video_path,
        "-loop", "1", "-framerate", "30", "-t", f"{duration:.3f}", "-i", overlay_top_path,
        "-filter_complex",
        "[0:v]split=2[a][b];"
        "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "boxblur=20:3,eq=brightness=-0.30:saturation=0.9[bg];"
        "[b]scale=1080:-2[fg];"
        "[bg][fg]overlay=0:690[card];"
        "[1:v]format=rgba,fade=t=in:st=0:d=0.4:alpha=1[ov];"
        "[card][ov]overlay=0:0:shortest=1[v]",
        "-map", "[v]", "-t", f"{duration:.3f}", "-r", "30", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        out,
    ]
    subprocess.run(cmd, check=True)
    return out


def _render_portrait_video_scene(video_path, start, overlay_path, duration, out):
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-stream_loop", "-1", "-ss", f"{start:.2f}", "-t", f"{duration:.3f}", "-i", video_path,
        "-loop", "1", "-framerate", "30", "-t", f"{duration:.3f}", "-i", overlay_path,
        "-filter_complex",
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "eq=brightness=-0.10:saturation=1.05[bg];"
        "[1:v]format=rgba,fade=t=in:st=0:d=0.4:alpha=1[ov];"
        "[bg][ov]overlay=0:0:shortest=1[v]",
        "-map", "[v]", "-t", f"{duration:.3f}", "-r", "30", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        out,
    ]
    subprocess.run(cmd, check=True)
    return out


def make_video_from_article_media(video_path, photo_paths, overlay_center, overlay_top, audio_path, out="short.mp4"):
    """Build a multi-scene Short from the article's own video + photos, with the voiceover."""
    voice_dur = media_duration(audio_path) or 45.0
    total = max(6.0, min(voice_dur + 0.4, 58.0))
    scene_d = 5.0
    n = max(1, int(math.ceil((total - 0.01) / scene_d)))

    video_dur = 0.0
    landscape_video = False
    if video_path and os.path.exists(video_path) and is_valid_video(video_path):
        video_dur = media_duration(video_path) or 0.0
        if video_dur >= 1.0:
            try:
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", video_path],
                    capture_output=True, text=True, timeout=20,
                )
                w_str, h_str = (probe.stdout or "1280x720").strip().split("x")[:2]
                landscape_video = int(w_str) >= int(h_str)
            except Exception:
                landscape_video = True
        else:
            video_path = None

    scenes = []
    if video_path:
        vi, pi = 0, 0
        for i in range(n):
            if i % 2 == 0 or not photo_paths:
                start = 0.0
                if video_dur > scene_d + 0.5:
                    start = (vi * 9.0) % max(0.1, video_dur - scene_d - 0.1)
                scenes.append(("video", video_path, start))
                vi += 1
            else:
                scenes.append(("photo", photo_paths[pi % len(photo_paths)], 0.0))
                pi += 1
    else:
        for i in range(n):
            scenes.append(("photo", photo_paths[i % len(photo_paths)], 0.0))

    seg_files = []
    for i, (kind, path, start) in enumerate(scenes):
        d = min(scene_d, total - i * scene_d)
        if d <= 0.2:
            break
        seg = f"seg_{i:02d}.mp4"
        if kind == "video":
            if landscape_video:
                _render_landscape_video_scene(path, start, overlay_top, d, seg)
            else:
                _render_portrait_video_scene(path, start, overlay_center, d, seg)
        else:
            _render_image_scene(path, overlay_center, d, seg)
        print(f"[render] scene {i + 1}/{len(scenes)} ({kind}, {d:.1f}s)")
        seg_files.append(seg)

    with open("segments.txt", "w", encoding="utf-8") as f:
        for s in seg_files:
            f.write(f"file '{os.path.abspath(s)}'\n")

    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "concat", "-safe", "0", "-i", "segments.txt",
        "-i", audio_path,
        "-map", "0:v", "-map", "1:a",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
        "-t", f"{total:.3f}", "-shortest",
        out,
    ]
    subprocess.run(cmd, check=True)
    return out
def make_video(image_path, audio_path, out="short.mp4"):
    """Slow Ken Burns zoom on the title card, with the voiceover."""
    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", image_path,
        "-i", audio_path,
        "-filter_complex",
        "[0:v]scale=1080:1920,zoompan=z='min(1+0.00045*on,1.14)':"
        "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=30,"
        "format=yuv420p[v]",
        "-map", "[v]", "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", "-t", "58",
        out,
    ]
    subprocess.run(cmd, check=True)
    return out


def make_video_from_clip(clip_path, overlay_path, audio_path, out="short.mp4"):
    """Loop a stock clip under the transparent text overlay, with the voiceover."""
    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", clip_path,
        "-i", audio_path,
        "-loop", "1", "-framerate", "30", "-i", overlay_path,
        "-filter_complex",
        "[2:v]format=rgba,fade=t=in:st=0:d=0.5:alpha=1[ov];"
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "eq=brightness=-0.10:saturation=1.06[bg];"
        "[bg][ov]overlay=0:0:eof_action=repeat[v]",
        "-map", "[v]", "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "128k",
        "-t", "58", "-shortest",
        out,
    ]
    subprocess.run(cmd, check=True)
    return out


def set_video_privacy(access_token, video_id, privacy="private"):
    r = requests.put(
        "https://www.googleapis.com/youtube/v3/videos",
        params={"part": "status"},
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        json={"id": video_id, "status": {"privacyStatus": privacy}},
        timeout=30,
    )
    if not r.ok:
        print("YT PRIVACY ERROR:", r.status_code, r.text[:400])
    r.raise_for_status()
    return True


# ---------------- 8. YOUTUBE UPLOAD ----------------
def upload_youtube(access_token, video_path, title, description, tags, privacy="private"):
    url = "https://youtube.googleapis.com/upload/youtube/v3/videos"
    params = {"part": "snippet,status"}

    snippet = {
        "title": title[:100],
        "description": description[:4900],
        "tags": [t.strip("#") for t in tags.split() if t.strip()][:15],
        "categoryId": "25",  # News & Politics
    }
    status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}
    meta = json.dumps({"snippet": snippet, "status": status})

    boundary = "----DuniyaDailyBoundary"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": f"multipart/related; boundary={boundary}",
    }

    with open(video_path, "rb") as f:
        video_bytes = f.read()

    body = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{meta}\r\n"
        f"--{boundary}\r\n"
        f"Content-Type: video/mp4\r\n\r\n"
    ).encode("utf-8") + video_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    r = requests.post(url, params=params, headers=headers, data=body, timeout=300)
    r.raise_for_status()
    return r.json().get("id")


# ---------------- MAIN ----------------
def main():
    print("🚀 Duniya Daily YouTube automation started")

    if SET_PRIVATE_VIDEO_ID:
        print(f"🔒 Setting video {SET_PRIVATE_VIDEO_ID} to private...")
        token = get_youtube_access_token()
        set_video_privacy(token, SET_PRIVATE_VIDEO_ID, "private")
        print(f"✅ Video is now private: https://youtu.be/{SET_PRIVATE_VIDEO_ID}")
        return

    if STORY_URL:
        try:
            news = fetch_story_from_url(STORY_URL)
        except Exception as ex:
            if not STORY_TITLE:
                raise
            print(f"[article] page fetch failed ({ex}); using supplied title/source only")
            host = re.sub(r"^https?://(www\.)?", "", STORY_URL).split("/")[0]
            news = {
                "title": STORY_TITLE, "summary": "", "content": "", "images": [],
                "has_video": False, "link": STORY_URL, "image": "",
                "source": STORY_SOURCE or host, "category": STORY_CATEGORY or "world",
            }
        if STORY_SOURCE:
            news["source"] = STORY_SOURCE
        if STORY_CATEGORY:
            news["category"] = STORY_CATEGORY
    else:
        news = fetch_news()
        if news and news.get("link"):
            try:
                extra = fetch_story_from_url(news["link"])
                news["content"] = extra.get("content", "")
                news["images"] = extra.get("images", [])
                news["has_video"] = extra.get("has_video", False)
                if not news.get("image") and extra.get("image"):
                    news["image"] = extra["image"]
            except Exception as ex:
                print(f"[article] enrich failed: {ex}")
    if not news:
        print("❌ No news found.")
        return
    print(f"📰 News: {news['title']}")
    if news.get("content"):
        print(f"[article] text loaded: {len(news['content'])} chars")

    ai = groq_generate(news)
    print(f"✍️  Headline: {ai['headline']}")

    print("🎙️  Generating voiceover...")
    # Hindi / multilingual voices read the Devanagari script best; en-IN voices (Neerja, Prabhat) read Roman Hinglish.
    use_devanagari = VOICE.lower().startswith("hi-") or "multilingual" in VOICE.lower()
    spoken = (ai.get("tts_script") if use_devanagari else None) or ai["script"]
    make_voice(spoken, "voice.mp3")

    credit_line = f"Photo: {news['source']}"
    video_path = None
    category = news.get("category", "")

    # A) Best: build the Short from the article's own video + photos
    article_video = None
    photo_paths = []
    if news.get("has_video") and news.get("link"):
        print("📥 Downloading video from the article...")
        article_video = download_source_video(news["link"], "source.mp4")
        if article_video:
            print(f"[video] article video ready ({media_duration(article_video):.1f}s)")
    if news.get("images"):
        photo_paths = download_article_photos(news["images"], limit=4)
        print(f"[photos] downloaded {len(photo_paths)} article photo(s)")

    if article_video or photo_paths:
        print("🎬 Rendering video from article video/photos...")
        create_overlay(ai["headline"], "overlay_center.png", source=news["source"], category=category)
        create_overlay(
            ai["headline"], "overlay_top.png", source=news["source"],
            category=category, headline_y=430, max_lines=4,
        )
        make_video_from_article_media(
            article_video, photo_paths, "overlay_center.png", "overlay_top.png",
            "voice.mp3", "short.mp4",
        )
        credit_line = f"Video/Photos: {news['source']}"
        video_path = "short.mp4"

    # B) Fallback: keyless stock B-roll video
    if not video_path:
        clips = fetch_stock_clips(ai.get("video_keywords") or news["title"], category)
        used_clip = None
        for cand in clips:
            if download_file(cand["url"], "clip.mp4") and is_valid_video("clip.mp4"):
                used_clip = cand
                break
            print(f"[stock] unusable clip, trying next: {cand['url'][:90]}")

        if used_clip:
            print(f"🎞️  Using stock clip: {used_clip['credit']}")
            create_overlay(ai["headline"], "overlay.png", source=news["source"], category=category)
            print("🎬 Rendering video with stock clip...")
            make_video_from_clip("clip.mp4", "overlay.png", "voice.mp3", "short.mp4")
            credit_line = f"{used_clip['credit']} | Article photo: {news['source']}"
            video_path = "short.mp4"

    # C) Last resort: article photo title card
    if not video_path:
        print("🖼️  No article video/photos or stock clip, using article photo title card...")
        img_bytes = download_image(news.get("image", ""))
        create_title_card(ai["headline"], img_bytes, "bg.jpg", source=news["source"], category=category)
        print("🎬 Rendering video...")
        make_video("bg.jpg", "voice.mp3", "short.mp4")

    if DRY_RUN:
        print(f"[dry-run] script (Roman): {ai['script']}")
        print(f"[dry-run] script (spoken): {ai.get('tts_script')}")
        print(f"[dry-run] voice.mp3 {media_duration('voice.mp3'):.1f}s, short.mp4 ready. Skipping YouTube upload.")
        return

    print("🔑 Getting YouTube access token...")
    token = get_youtube_access_token()

    print(f"📤 Uploading to YouTube (privacy={YT_PRIVACY})...")
    desc = (
        f"{ai['caption']}\n\n"
        f"Full story: {news['link']}\n"
        f"Source: {news['source']}\n"
        f"{credit_line}\n"
        f"Follow us on Instagram: @theduniyadaily\n\n"
        f"{ai['hashtags']}"
    )
    plain_headline = re.sub(r"[\[\]]", "", ai["headline"]).strip()
    title = f"{plain_headline} #Shorts"
    vid_id = upload_youtube(token, "short.mp4", title, desc, ai["hashtags"], privacy=YT_PRIVACY)

    print(f"✅ Uploaded successfully ({YT_PRIVACY})! https://youtu.be/{vid_id}")


if __name__ == "__main__":
    main()
