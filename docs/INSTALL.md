# Installing SkyFall

SkyFall is a voice assistant for Windows that can see your screen and use your apps for you: open
and arrange windows, fill in forms, click through websites, read things out, and point at or
draw on what it's talking about.

## What you need

- Windows 10 or 11, 64-bit. A graphics card isn't needed.
- A microphone. Speakers or headphones help.
- An internet connection.
- A free Google Gemini API key. It takes a minute to get one, and the steps are below.

## 1. Download

1. Open the project's **Releases** page on GitHub. It's in the right-hand column of the
   repository page.
2. Under the newest release, download **`SkyFall-<version>-win-x64.zip`** (about 135 MB).

## 2. Unzip

1. Right-click the zip, choose **Extract All...**, and pick a folder you own, such as
   `Documents\SkyFall` or `D:\Apps\SkyFall`.
2. Don't run it from inside the zip, and avoid `C:\Program Files`: SkyFall saves its settings
   and logs next to itself.

## 3. Start it

Double-click **`SkyFall.exe`** in the extracted folder.

The first time, Windows SmartScreen may say "Windows protected your PC", because the app isn't
signed by a paid certificate. Click **More info**, then **Run anyway**.

## 4. Add your Gemini key

1. Go to https://aistudio.google.com/apikey and sign in with a Google account.
2. Click **Create API key** and copy it.
3. In SkyFall's **Setup** window, paste it into **Gemini API key**. SkyFall checks the key with
   Google and saves it on your PC only.

## 5. Use it

- Press **Ctrl+Space**, or click the capsule at the top of the screen, and talk. Press
  Ctrl+Space again to stop listening.
- You can also click the capsule's text and type.
- To stop whatever SkyFall is doing, click **Stop**, press **Esc** twice quickly, or move your
  mouse. Moving the mouse always takes control back.
- Before it sends, submits, buys or deletes anything, SkyFall asks you first.

Things to try:

- "Minimize everything"
- "Open Notepad and write a shopping list"
- "Snap this window to the left"
- "Fill in this form with my details", then say the details
- "What does this error mean?"
- "Circle the download button"

## Speed: what's instant and what isn't

| Kind of request | Typical time |
| --- | --- |
| Window commands: minimize, close, snap, switch, scroll, volume | Instant, under 0.3 s |
| A single click on something it can name: a button, link or menu item | About 1 s |
| Each step of a multi-step job (a form, a website, an app it has to work out) | About 1.5–3 s |

Multi-step jobs are planned by Google's online model, and each round trip to it takes about a
second or more. Nothing that reasons about your screen can be done in milliseconds over the
internet. SkyFall cuts the number of round trips instead:

- it fills a whole form in one step;
- it plans several steps from one look at the screen;
- it remembers routines it has done before.

## Updating

SkyFall checks for a new version when it starts. When one is out, Home shows **Update now**. Click it: SkyFall downloads the new version, closes, swaps its program files and opens again by itself. Your key, settings, learned notes and logs stay as they are.

## Optional extras

- **Already included.** Two small models run on your own PC:
  - Smart Turn notices the moment you finish speaking.
  - Vosk recognises quick commands like "minimize everything" instantly, without waiting for
    the internet.
- **Offline click model (optional, 2.3 GB).** This is a vision model that finds unlabelled icons
  on screen without the internet, so those clicks are more accurate. Double-click
  **`Install offline click model.cmd`** in the SkyFall folder. It downloads the model, checks
  every file, and SkyFall uses it from the next start. Without it, SkyFall finds things through
  Windows itself and Google's model, which works for most apps.
- **Settings.** Copy `config\skyfall.default.toml` to `config\skyfall.toml` and edit the copy.
  The comments in the file explain every setting.

## Privacy

- **What's sent:** while SkyFall is listening, your voice and screenshots of your screen go to
  Google's Gemini service, under your own API key.
- **What stays on your PC:** nothing else leaves your computer. Logs are kept in the `logs`
  folder.
- **What to hide first:** close passwords and other private things before you ask SkyFall to
  look at your screen.

## Problems

- **"Add a Gemini key in Setup to start"**: paste a key as in step 4.
- **Nothing happens when I speak**: check that Windows lets apps use the microphone. Go to
  Settings > Privacy & security > Microphone.
- **"The reasoning model is not answering right now"**: your free key hit Google's
  per-minute limit. Wait a minute, or use a key with billing enabled.
- **It clicked the wrong thing**: say what it should have done ("no, the blue button"). It
  corrects itself and remembers.
- **Anything else**: open an issue on GitHub. Attach the newest file from `logs`, and read it
  first: it contains what you said.

## Uninstall

1. Quit SkyFall from its tray icon.
2. Delete the folder. SkyFall installs nothing else on your PC.
