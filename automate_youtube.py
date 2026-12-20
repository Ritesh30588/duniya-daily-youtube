"""
Duniya Daily - YouTube Shorts Automation
RSS -> Groq (script) -> Edge-TTS (voice) -> Pillow + FFmpeg (video) -> YouTube upload
No face. No personal voice. Fully automated.
"""

import os
import io
import json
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

RSS_FEEDS = [
    "https://feeds.feedburner.com/techcrunch",
    "https://www.theverge.com/rss/index.xml",
    "https://indianexpress.com/section/technology/feed/",
    "https://economictimes.indiatimes.com/markets/rssfeeds/1297593731.cms",
]

VOICE = "hi-IN-MadhurNeural"  # Free Edge-TTS Hindi male voice
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

W, H = 1080, 1920  # Vertical Shorts size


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


# ---------------- 2. FETCH NEWS ----------------
def fetch_news():
    entries = []
    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for e in feed.entries[:5]:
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
                        "title": e.get("title", ""),
                        "link": e.get("link", ""),
                        "summary": e.get("summary", "")[:500],
                        "image": image,
                        "source": feed.feed.get("title", "News"),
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
You are a YouTube Shorts scriptwriter for an Indian tech/AI/India news channel called "Duniya Daily".

News title: {news['title']}
Summary: {news['summary']}
Source: {news['source']}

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
  "hashtags": "#Shorts #TechNews #AINews #IndiaNews #DuniyaDaily"
}}
"""
        payload = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.7,
        "response_format": {"type": "json_object"},
    }

    r = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers=headers,
        json=payload,
        timeout=60,
    )

    if not r.ok:
        print("GROQ STATUS:", r.status_code)
        print("GROQ ERROR:", r.text)
        raise Exception("Groq API request failed")

    content = r.json()["choices"][0]["message"]["content"]
    content = content.replace("```json", "").replace("```", "").strip()

    start = content.find("{")
    end = content.rfind("}") + 1
    data = json.loads(content[start:end])

    # Safe fallbacks
    data.setdefault("script", f"{news['title']}. Subscribe to Duniya Daily for daily tech and AI news.")
    data.setdefault("headline", news["title"][:55])
    data.setdefault("caption", news["summary"][:200])
    data.setdefault("hashtags", "#Shorts #TechNews #AINews #IndiaNews #DuniyaDaily")
    return data


# ---------------- 4. EDGE-TTS VOICE ----------------
async def _tts(script, path):
    communicate = edge_tts.Communicate(script, VOICE)
    await communicate.save(path)


def make_voice(script, path="voice.mp3"):
    asyncio.run(_tts(script, path))
    return path


# ---------------- 5. IMAGE / TITLE CARD ----------------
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


def create_title_card(headline, image_bytes=None, out="bg.jpg"):
    if image_bytes:
        try:
            img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            # fill-crop to 1080x1920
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

    # dark overlay for readability
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 150))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    big = _font(72)
    small = _font(38)
    brand_font = _font(46)

    # wrap headline
    words = headline.split()
    lines, line = [], ""
    for w in words:
        test = (line + " " + w).strip()
        if draw.textlength(test, font=big) <= W - 140:
            line = test
        else:
            if line:
                lines.append(line)
            line = w
    if line:
        lines.append(line)
    lines = lines[:5]

    # draw centered with shadow
    line_h = 92
    block_h = len(lines) * line_h
    y = (H - block_h) // 2
    for ln in lines:
        tw = draw.textlength(ln, font=big)
        x = (W - tw) // 2
        draw.text((x + 4, y + 4), ln, font=big, fill=(0, 0, 0))
        draw.text((x, y), ln, font=big, fill=(255, 255, 255))
        y += line_h

    # top badge
    badge = "LIVE  •  NEWS UPDATE"
    bw = draw.textlength(badge, font=small)
    draw.rounded_rectangle(
        [(W - bw) // 2 - 30, 90, (W + bw) // 2 + 30, 160],
        radius=18,
        fill=(220, 30, 30),
    )
    draw.text(((W - bw) // 2, 105), badge, font=small, fill=(255, 255, 255))

    # bottom branding
    brand = "DUNIYA DAILY"
    bw2 = draw.textlength(brand, font=brand_font)
    draw.text(((W - bw2) // 2, H - 170), brand, font=brand_font, fill=(255, 200, 0))

    img.save(out, "JPEG", quality=90)
    return out


# ---------------- 6. FFMPEG VIDEO ----------------
def make_video(image_path, audio_path, out="short.mp4"):
    cmd = [
        "ffmpeg",
        "-y",
        "-loop", "1",
        "-i", image_path,
        "-i", audio_path,
        "-c:v", "libx264",
        "-tune", "stillimage",
        "-c:a", "aac",
        "-b:a", "128k",
        "-pix_fmt", "yuv420p",
        "-shortest",
        "-t", "58",
        "-r", "30",
        out,
    ]
    subprocess.run(cmd, check=True)
    return out


# ---------------- 7. YOUTUBE UPLOAD ----------------
def upload_youtube(access_token, video_path, title, description, tags):
    url = "https://youtube.googleapis.com/upload/youtube/v3/videos"
    params = {"part": "snippet,status"}

    snippet = {
        "title": title[:100],
        "description": description[:4900],
        "tags": [t.strip("#") for t in tags.split() if t.strip()][:15],
        "categoryId": "25",  # News & Politics
    }
    status = {
        "privacyStatus": "public",
        "selfDeclaredMadeForKids": False,
    }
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

    news = fetch_news()
    if not news:
        print("❌ No news found from RSS feeds.")
        return
    print(f"📰 News: {news['title']}")

    ai = groq_generate(news)
    print(f"✍️  Headline: {ai['headline']}")

    print("🎙️  Generating voiceover...")
    make_voice(ai["script"], "voice.mp3")

    print("🖼️  Preparing title card...")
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
        f"Follow us on Instagram: @theduniyadaily\n\n"
        f"{ai['hashtags']}"
    )
    title = f"{ai['headline']} {ai['hashtags']}"
    vid_id = upload_youtube(token, "short.mp4", title, desc, ai["hashtags"])

    print(f"✅ Uploaded successfully! https://youtu.be/{vid_id}")


if __name__ == "__main__":
    main()
