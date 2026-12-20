"""Make one short sample per voice so you can listen and pick a favourite.
Uses the same sentence-by-sentence voice + audio polish as the real Shorts."""
import os, sys, asyncio
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import edge_tts
import automate_youtube as yt

HINDI = ("बैंक ऑफ महाराष्ट्र से बानवे करोड़ रुपये की साइबर चोरी! चौदह से सत्रह दिसंबर के बीच हैकर्स बैंक के डिजिटल सिस्टम में घुस गए। "
         "अब दो सौ पुलिसकर्मी और साइबर एक्सपर्ट्स दोषियों को ढूंढ रहे हैं। ऐसी ही खबरों के लिए सब्सक्राइब करो दुनिया डेली!")
ROMAN = ("Bank of Maharashtra se 92 crore rupaye ki cyber chori! 14 se 17 December ke beech hackers bank ke digital system mein ghus gaye. "
         "Ab 200 police personnel aur cyber experts culprits ko dhoondh rahe hain. Aisi hi khabron ke liye subscribe karo Duniya Daily!")

# (file name, voice, rate, pitch, text)
SAMPLES = [
    ("01-madhur-current",        "hi-IN-MadhurNeural",              "+6%",  "-2Hz", HINDI),
    ("02-madhur-deeper-slower",  "hi-IN-MadhurNeural",              "+0%",  "-5Hz", HINDI),
    ("03-madhur-energetic",      "hi-IN-MadhurNeural",              "+12%", "+2Hz", HINDI),
    ("04-swara-female-hindi",    "hi-IN-SwaraNeural",               "+6%",  "+0Hz", HINDI),
    ("05-prabhat-male-indian-en","en-IN-PrabhatNeural",             "+6%",  "+0Hz", ROMAN),
    ("06-neerja-female-indian-en","en-IN-NeerjaNeural",             "+6%",  "+0Hz", ROMAN),
    ("07-neerja-expressive",     "en-IN-NeerjaExpressiveNeural",    "+6%",  "+0Hz", ROMAN),
    ("08-andrew-multilingual",   "en-US-AndrewMultilingualNeural",  "+6%",  "+0Hz", HINDI),
    ("09-brian-multilingual",    "en-US-BrianMultilingualNeural",   "+6%",  "+0Hz", HINDI),
    ("10-ava-multilingual",      "en-US-AvaMultilingualNeural",     "+6%",  "+0Hz", HINDI),
    ("11-emma-multilingual",     "en-US-EmmaMultilingualNeural",    "+6%",  "+0Hz", HINDI),
]

async def list_voices():
    vs = await edge_tts.list_voices()
    for v in vs:
        n = v["ShortName"]
        if n.startswith(("hi-IN", "en-IN")) or "Multilingual" in n:
            print(f"[voices] {n:40s} {v['Gender']}")

asyncio.run(list_voices())
os.makedirs("samples", exist_ok=True)
for name, voice, rate, pitch, text in SAMPLES:
    yt.VOICE, yt.VOICE_RATE, yt.VOICE_PITCH = voice, rate, pitch
    try:
        yt.make_voice(text, path=f"samples/{name}.mp3")
        print(f"[ok] {name}: {voice} {rate} {pitch}")
    except Exception as ex:
        print(f"[fail] {name}: {voice}: {ex}")
