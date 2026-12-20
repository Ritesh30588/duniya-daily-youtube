"""
Duniya Daily - YouTube Shorts Automation
RSS (same feeds as Instagram) -> Groq (script) -> Edge-TTS (voice) -> Pillow + FFmpeg -> YouTube upload

Optional:
  STORY_URL    - build the Short from this exact article URL (one-off / consistent with Instagram post)
  STORY_SOURCE - credit name for STORY_URL (e.g. BBC)
  PIXABAY_API_KEY / PEXELS_API_KEY - stock B-roll video clips (copyright-safe)

No face. No personal voice. Fully automated.
"""

import os
import io
import re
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
PIXABAY_API_KEY = os.getenv("PIXABAY_API_KEY")
PEXELS_API_KEY = os.getenv("PEXELS_API_KEY")
STORY_URL = os.getenv("STORY_URL", "").strip()
STORY_SOURCE = os.getenv("STORY_SOURCE", "").strip()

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

VOICE = "hi-IN-MadhurNeural"  # Free Edge-TTS Hindi male voice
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


def fetch_story_from_url(url):
    r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    page = r.text
    title = _meta(page, "og:title") or _meta(page, "twitter:title")
    if not title:
        m = re.search(r"<title>(.*?)</title>", page, re.S | re.I)
        title = html_lib.unescape(m.group(1)).strip() if m else "News story"
    return {
        "title": title,
        "summary": _meta(page, "og:description") or _meta(page, "description"),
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
def groq_generate(news):
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    prompt = f"""
You are a YouTube Shorts scriptwriter for an Indian news channel called "Duniya Daily".

News title: {news['title']}
Summary: {news['summary']}
Source: {news['source']}
Category: {news.get('category', 'news')}

Write a 55-second YouTube Short script in Hinglish (Hindi + English mix, Roman script).
Requirements:
- First 3 seconds: a strong hook.
- Middle: explain the news simply and tell why it matters for India.
- Last 5 seconds: CTA to subscribe "Duniya Daily".
- Total words: max 130.

Return ONLY valid JSON (no markdown, no code fences):
{{
  "script": "full voiceover script here",
  "headline": "short punchy headline in English, max 55 characters",
  "caption": "2-3 line YouTube description in Hinglish",
  "hashtags": "#Shorts #TechNews #AINews #IndiaNews #DuniyaDaily",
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
        return data

    raise Exception(f"Groq API request failed on all models ({last_err})")


# ---------------- 4. EDGE-TTS VOICE ----------------
async def _tts(script, path):
    communicate = edge_tts.Communicate(script, VOICE)
    await communicate.save(path)


def make_voice(script, path="voice.mp3"):
    asyncio.run(_tts(script, path))
    return path


# ---------------- 5. STOCK VIDEO (Pixabay / Pexels) ----------------
def pixabay_video(query):
    if not PIXABAY_API_KEY:
        return None
    try:
        r = requests.get(
            "https://pixabay.com/api/videos/",
            params={
                "key": PIXABAY_API_KEY,
                "q": query[:100],
                "video_type": "film",
                "per_page": 20,
                "safesearch": "true",
            },
            timeout=30,
        )
        r.raise_for_status()
        hits = r.json().get("hits", [])
        random.shuffle(hits)
        for h in hits:
            vids = h.get("videos", {})
            cand = vids.get("large") or vids.get("medium") or vids.get("small")
            if cand and cand.get("url"):
                return {
                    "url": cand["url"],
                    "credit": f"Video: {h.get('user', 'Pixabay')} via Pixabay",
                }
    except Exception as ex:
        print(f"[pixabay] {ex}")
    return None


def pexels_video(query):
    if not PEXELS_API_KEY:
        return None
    try:
        r = requests.get(
            "https://api.pexels.com/videos/search",
            params={
                "query": query,
                "orientation": "portrait",
                "per_page": 20,
                "size": "medium",
            },
            headers={"Authorization": PEXELS_API_KEY},
            timeout=30,
        )
        r.raise_for_status()
        vids = r.json().get("videos", [])
        random.shuffle(vids)
        for v in vids:
            files = [
                f for f in v.get("video_files", [])
                if f.get("file_type") == "video/mp4" and (f.get("width") or 0) >= 720
            ]
            if files:
                files.sort(key=lambda f: abs((f.get("width") or 0) - 1080))
                return {
                    "url": files[0]["link"],
                    "credit": f"Video: {v.get('user', {}).get('name', 'Pexels')} via Pexels",
                }
    except Exception as ex:
        print(f"[pexels] {ex}")
    return None


def fetch_stock_clip(query):
    return pixabay_video(query) or pexels_video(query)


def download_file(url, dest):
    if not url:
        return None
    try:
        r = requests.get(url, timeout=120, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        if len(r.content) < 50_000:
            return None
        with open(dest, "wb") as f:
            f.write(r.content)
        return dest
    except Exception as ex:
        print(f"[download] {ex}")
        return None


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


def _font(size):
    try:
        return ImageFont.truetype(FONT_BOLD, size)
    except Exception:
        return ImageFont.load_default()


def _wrap(draw, text, font, max_w):
    words = text.split()
    lines, line = [], ""
    for w in words:
        test = (line + " " + w).strip()
        if draw.textlength(test, font=font) <= max_w:
            line = test
        else:
            if line:
                lines.append(line)
            line = w
    if line:
        lines.append(line)
    return lines


def create_title_card(headline, image_bytes=None, out="bg.jpg"):
    if image_bytes:
        try:
            img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            ratio = max(W / img.width, H / img.height)
            img = img.resize((int(img.width * ratio), int(img.height * ratio)), Image.LANCZOS)
            left = (img.width - W) // 2
            top = (img.height - H) // 2
            img = img.crop((left, top, left + W, top + H))
            img = img.filter(ImageFilter.GaussianBlur(radius=4))
        except Exception:
            img = _gradient()
    else:
        img = _gradient()

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 150))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    big = _font(72)
    small = _font(38)
    brand_font = _font(46)

    lines = _wrap(draw, headline, big, W - 140)[:5]

    line_h = 92
    block_h = len(lines) * line_h
    y = (H - block_h) // 2
    for ln in lines:
        tw = draw.textlength(ln, font=big)
        x = (W - tw) // 2
        draw.text((x + 4, y + 4), ln, font=big, fill=(0, 0, 0))
        draw.text((x, y), ln, font=big, fill=(255, 255, 255))
        y += line_h

    badge = "LIVE  \u2022  NEWS UPDATE"
    bw = draw.textlength(badge, font=small)
    draw.rounded_rectangle(
        [(W - bw) // 2 - 30, 90, (W + bw) // 2 + 30, 160],
        radius=18,
        fill=(220, 30, 30),
    )
    draw.text(((W - bw) // 2, 105), badge, font=small, fill=(255, 255, 255))

    brand = "DUNIYA DAILY"
    bw2 = draw.textlength(brand, font=brand_font)
    draw.text(((W - bw2) // 2, H - 170), brand, font=brand_font, fill=(255, 200, 0))

    img.save(out, "JPEG", quality=90)
    return out


def create_overlay(headline, out="overlay.png"):
    """Transparent PNG overlay (headline + badge + brand) for stock-video background."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    big = _font(72)
    small = _font(38)
    brand_font = _font(46)

    lines = _wrap(draw, headline, big, W - 160)[:5]

    line_h = 92
    block_h = len(lines) * line_h
    y = (H - block_h) // 2
    for ln in lines:
        tw = draw.textlength(ln, font=big)
        x = (W - tw) // 2
        draw.rounded_rectangle(
            [x - 20, y - 8, x + tw + 20, y + 84],
            radius=14,
            fill=(0, 0, 0, 150),
        )
        draw.text((x, y), ln, font=big, fill=(255, 255, 255, 255))
        y += line_h

    badge = "LIVE  \u2022  NEWS UPDATE"
    bw = draw.textlength(badge, font=small)
    draw.rounded_rectangle(
        [(W - bw) // 2 - 30, 90, (W + bw) // 2 + 30, 160],
        radius=18,
        fill=(220, 30, 30, 235),
    )
    draw.text(((W - bw) // 2, 105), badge, font=small, fill=(255, 255, 255, 255))

    brand = "DUNIYA DAILY"
    bw2 = draw.textlength(brand, font=brand_font)
    draw.rounded_rectangle(
        [(W - bw2) // 2 - 22, H - 192, (W + bw2) // 2 + 22, H - 108],
        radius=16,
        fill=(0, 0, 0, 150),
    )
    draw.text(((W - bw2) // 2, H - 180), brand, font=brand_font, fill=(255, 200, 0, 255))

    img.save(out)
    return out


# ---------------- 7. FFMPEG VIDEO ----------------
def make_video(image_path, audio_path, out="short.mp4"):
    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", image_path,
        "-i", audio_path,
        "-c:v", "libx264", "-tune", "stillimage",
        "-c:a", "aac", "-b:a", "128k",
        "-pix_fmt", "yuv420p",
        "-shortest", "-t", "58", "-r", "30",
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
        "-i", overlay_path,
        "-filter_complex",
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "eq=brightness=-0.12:saturation=1.05[bg];[bg][2:v]overlay=0:0[v]",
        "-map", "[v]", "-map", "1:a",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "128k",
        "-t", "58", "-shortest",
        out,
    ]
    subprocess.run(cmd, check=True)
    return out


# ---------------- 8. YOUTUBE UPLOAD ----------------
def upload_youtube(access_token, video_path, title, description, tags):
    url = "https://youtube.googleapis.com/upload/youtube/v3/videos"
    params = {"part": "snippet,status"}

    snippet = {
        "title": title[:100],
        "description": description[:4900],
        "tags": [t.strip("#") for t in tags.split() if t.strip()][:15],
        "categoryId": "25",  # News & Politics
    }
    status = {"privacyStatus": "public", "selfDeclaredMadeForKids": False}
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

    news = fetch_story_from_url(STORY_URL) if STORY_URL else fetch_news()
    if not news:
        print("❌ No news found.")
        return
    print(f"📰 News: {news['title']}")

    ai = groq_generate(news)
    print(f"✍️  Headline: {ai['headline']}")

    print("🎙️  Generating voiceover...")
    make_voice(ai["script"], "voice.mp3")

    credit_line = f"Photo: {news['source']}"
    video_path = None

    # Try stock B-roll video first (copyright-safe); fallback to article photo card
    clip = fetch_stock_clip(ai.get("video_keywords") or "news")
    if clip and download_file(clip["url"], "clip.mp4"):
        print(f"🎞️  Using stock clip: {clip['credit']}")
        create_overlay(ai["headline"], "overlay.png")
        print("🎬 Rendering video with stock clip...")
        make_video_from_clip("clip.mp4", "overlay.png", "voice.mp3", "short.mp4")
        credit_line = f"{clip['credit']} | Article photo: {news['source']}"
        video_path = "short.mp4"

    if not video_path:
        print("🖼️  Preparing title card (no stock video key or fetch failed)...")
        img_bytes = download_image(news.get("image", ""))
        create_title_card(ai["headline"], img_bytes, "bg.jpg")
        print("🎬 Rendering video...")
        make_video("bg.jpg", "voice.mp3", "short.mp4")

    print("🔑 Getting YouTube access token...")
    token = get_youtube_access_token()

    print("📤 Uploading to YouTube...")
    desc = (
        f"{ai['caption']}\n\n"
        f"Full story: {news['link']}\n"
        f"Source: {news['source']}\n"
        f"{credit_line}\n"
        f"Follow us on Instagram: @theduniyadaily\n\n"
        f"{ai['hashtags']}"
    )
    title = f"{ai['headline']} #Shorts"
    vid_id = upload_youtube(token, "short.mp4", title, desc, ai["hashtags"])

    print(f"✅ Uploaded successfully! https://youtu.be/{vid_id}")


if __name__ == "__main__":
    main()
