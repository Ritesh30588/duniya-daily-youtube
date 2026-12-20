# Duniya Daily — YouTube Shorts Automation

Fully automated, faceless, voiceless YouTube Shorts channel for **Duniya Daily**: [@theduniyadaily-f2w](https://www.youtube.com/@theduniyadaily-f2w).

## How it works

```
GitHub Actions (cron)
   -> RSS feeds (Tech, AI, India, Markets)
   -> Groq AI (script + headline + caption + hashtags)
   -> Edge-TTS (free AI voiceover)
   -> Pillow (title card) + FFmpeg (vertical video)
   -> YouTube Data API v3 (upload as Short)
```

## One-time setup

### 1. Create a GitHub repository
Push these files to a new GitHub repo.

### 2. Add GitHub Secrets
Go to **Settings -> Secrets and variables -> Actions** and add:

| Secret | Where to get it |
|--------|-----------------|
| `GROQ_API_KEY` | https://console.groq.com |
| `YT_CLIENT_ID` | Google Cloud Console (client_secret.json) |
| `YT_CLIENT_SECRET` | Google Cloud Console (client_secret.json) |
| `YT_REFRESH_TOKEN` | Printed by the one-time OAuth script |

### 3. Enable the workflow
GitHub -> Actions tab -> enable workflows if prompted.

### 4. Test manually
Actions -> **Duniya Daily YouTube Shorts** -> **Run workflow**.

## Schedule (IST)

| Time | Action |
|------|--------|
| 8:00 AM | Short |
| 11:00 AM | Short |
| 2:00 PM | Short |
| 5:00 PM | Short |
| 9:30 PM | Short (Reel slot) |

> GitHub cron runs in UTC. IST = UTC + 5:30.

## Notes

- Test-mode OAuth refresh tokens expire in 7 days. Publish the OAuth app to keep it permanent.
- Article images may be copyrighted. For safer uploads, swap the image source to Pexels/Pixabay.
- Shorts require: vertical video, under 60s, `#Shorts` in title/description.
