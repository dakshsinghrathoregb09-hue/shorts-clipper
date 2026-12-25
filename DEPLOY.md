# Deploy Shorts Clipper on Render (free plan, from an iPhone)

This uses Render's **free** web service: 512 MB RAM, 0.1 CPU, no disk, no card.
The site sleeps after 15 minutes with no use. The next visit takes about 1 minute to wake up.
Free plan limits: videos up to 60 minutes and 300 MB; Whisper uses the `tiny` model, only when a video has no captions.

You need two free accounts, made by hand: **GitHub** (holds the files) and **Render** (runs the site). No card for either.

## 1. Make a GitHub account

1. Open Safari and go to **github.com/signup**.
2. Enter your email, a password and a username. Tap **Create account**.
3. Type the code from your email. Skip the extra questions (tap **Skip personalization** if it shows).

## 2. Put the files in a public GitHub repository

1. In Safari open **github.com/new**.
2. **Repository name**: `shorts-clipper`. Tap **Public**. Tap **Create repository**.
3. Add each file below. For every file:
   - Tap **Add file** → **Create new file**.
   - In the file name box type the full path exactly as shown (for example `app/main.py`; typing `/` makes the folder).
   - In Freebuff, open the same file, copy all of it, and paste it into the big text box on GitHub.
   - Tap **Commit changes** (green button), then **Commit changes** again to confirm.
   - Repeat with the next path.

```
Dockerfile
.dockerignore
render.yaml
requirements.txt
app/__init__.py
app/auth.py
app/captions.py
app/config.py
app/download.py
app/highlights.py
app/jobs.py
app/main.py
app/pipeline.py
app/render.py
app/transcribe.py
app/whisper_worker.py
static/app.js
static/index.html
static/login.html
static/style.css
```

Notes:

- `.dockerignore` has no name before the dot: tap **Add file → Create new file** and type `.dockerignore`. If GitHub says the name is not allowed, copy the file `.dockerignore` in Freebuff, skip this file; it is optional.
- The caption font is downloaded during the Render build, so you do not need to upload any binary file.
- Faster way, if you have a computer: on the repository page tap **Add file → Upload files** and drag the files and folders (`app`, `static`, `Dockerfile`, `.dockerignore`, `render.yaml`, `requirements.txt`) from this project. Leave out `.venv`, `data` and `tests`.

## 3. Make a Render account

1. In Safari open **dashboard.render.com/register**.
2. Tap **Sign up with GitHub** (or use your email) and approve. No card is asked for.

## 4. Deploy the app

1. In the Render dashboard tap **New +** → **Blueprint**.
2. Tap **Connect account** (GitHub) and allow Render to read your repository. Then tap **Connect** next to `shorts-clipper`.
3. **Blueprint Name**: `shorts-clipper`. **Branch**: `main`. Leave the Blueprint Path empty. Tap **Next** (or continue).
4. Render reads `render.yaml` and shows one web service on the **Free** plan.
5. In the form, type a value for **`APP_PASSWORD`**: the password you will use to log in (8 or more characters, for example 5 random words). Leave **`SESSION_SECRET`** as it is (Render generates it).
6. Tap **Apply** (or **Deploy Blueprint**).

The first build takes about 5 to 10 minutes. When it finishes, the service page shows your link at the top, like:

```
https://shorts-clipper-xxxx.onrender.com
```

If the page asks for a card, close it and check that the service plan shows **Free**; the free plan never needs a card.

## 5. Use the site on the iPhone

1. Open the link in Safari. The first open after a sleep shows a loading screen for about 1 minute.
2. Type your `APP_PASSWORD` and tap **Log in**. The browser keeps you logged in for 30 days.
3. Paste a YouTube link and tap **Make clips**. Keep the page open while the four steps run. Rendering is slow on the free plan: expect a few minutes for 3 to 5 clips.
4. Play a clip to check it. Tap **Download MP4**; the clip is saved in the **Files** app (Downloads folder).
5. To get one-tap access: Safari **Share** → **Add to Home Screen**.

## If YouTube blocks a download (sign-in check)

Sometimes YouTube asks the server for a sign-in check and blocks the download. The app tries 3 times with different YouTube player clients. If all 3 fail, you can give the app cookies from your own browser:

1. On a computer, install a browser extension that exports cookies as `cookies.txt` (for example **Get cookies.txt LOCALLY** for Chrome or Firefox).
2. Log in to `youtube.com` in that browser, then use the extension to export the YouTube cookies to a file named `cookies.txt`.
3. Turn the file into one line of base64 text with the command `base64 -w0 cookies.txt` (macOS: `base64 -i cookies.txt`). On Windows PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cookies.txt"))`.
4. In Render: open the **shorts-clipper** service → **Environment** → add **`YT_COOKIES_B64`** and paste that line as the value → **Save**. The service restarts.

The cookies are a secret: anyone with them can use your YouTube account. Do not put them in the GitHub repository and do not share them. Delete the variable in Render when you no longer need it. YouTube cookies can expire; export them again if downloads start failing again.

If `YT_COOKIES_B64` is not set, the app works as before.

## If you change the password later

In Render: open the **shorts-clipper** service → **Environment** → edit `APP_PASSWORD` → **Save**. The service restarts; log in again with the new password.

## What the free plan means

- **Sleep:** after 15 minutes with no visitors the service stops. Your login stays valid. Jobs that were running stop and are lost; files on the server are gone (download your clips first).
- **One job at a time.** Jobs wait in a queue, one after the other.
- **One password for one person.** Do not share the link.
- **Limits:** videos up to 60 minutes and 300 MB. Longer or bigger videos show a clear message.
- **No captions on the video?** Whisper (`tiny` model) transcribes it slowly. Videos with YouTube captions finish much faster.
- **Sign-in check from YouTube:** the app retries 3 times with different player clients. If it keeps failing, add `YT_COOKIES_B64` (see above).
- **Check the creator's clip rules before you use a clip.**
