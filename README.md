<p align="center">
  <img src="assets/banner.gif" alt="Issa Wave" width="720">
</p>

<p align="center">
  <img alt="python" src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white&style=for-the-badge">
  <img alt="discord.py" src="https://img.shields.io/badge/discord.py-2.7-5865F2?logo=discord&logoColor=white&style=for-the-badge">
  <img alt="docker" src="https://img.shields.io/badge/docker-hardened-2496ED?logo=docker&logoColor=white&style=for-the-badge">
  <img alt="license" src="https://img.shields.io/badge/license-All%20rights%20reserved-FF8C3C?style=for-the-badge">
</p>

<h1 align="center">🎧 Issa Wave</h1>
<p align="center"><b>A private Discord music bot with a live Now&nbsp;Playing card, real crossfade, playlists, autoplay and zero chat spam.</b></p>

<p align="center"><img src="assets/avatar.gif" alt="avatar" width="120"></p>

---

## ✨ Why it's nice

| | |
|---|---|
| 🎶 **Play anything** | YouTube links, search words, or whole playlists (up to 50 songs) |
| 🃏 **Live card** | Big cover art, colour per song, progress bar with time left, requester, volume, loop, listeners and "up next" with its cover. Deletes itself when the song ends |
| 🎚 **Real crossfade** | The next song starts decoding early and is mixed in under the last seconds of the current one (equal-power fade, 12 s by default, `/fade` changes it) |
| 💾 **Playlists & stats** | Save the queue as a playlist, load it later, see the most played songs. Survives restarts |
| 🧹 **Tidy channels** | Replies vanish after a few seconds, nothing piles up |
| 🎲 **Autoplay** | Keeps playing similar songs until everyone leaves or you stop it |
| 🔊 **Good sound** | 48 kHz stereo, high-bitrate Opus, loudness-normalised so songs are equally loud |
| 🔒 **Locked down** | Private app, role-controlled, never reads chat, leaves unknown servers |
| ⚡ **Fast** | Joins the voice channel while the song downloads; songs are deleted after playback |

## 🃏 The Now Playing card

<p align="center"><img src="assets/now-playing-card.svg" width="600" alt="The Now Playing card: cover art, progress bar, info line, up next with its cover, and two rows of control buttons"></p>

Two rows of buttons: previous, play/pause, skip, stop, loop, then shuffle, volume down/up, autoplay and queue.

## 🎮 Commands

| Command | What it does |
|---|---|
| `/play <link / words / playlist>` | Play or queue a song or playlist |
| `/search <words>` | Pick one of 5 results with buttons |
| `/skip` `/pause` `/stop` | Control playback (`/stop` also clears the queue and leaves) |
| `/queue` `/nowplaying` | See what's coming (only visible to you) |
| `/loop off\|song\|queue` | Repeat modes |
| `/shuffle` `/remove <n>` `/clear` | Manage the queue |
| `/volume <1-100>` | Default is 30 |
| `/autoplay [on\|off]` | Endless similar songs |
| `/previous` | Go back to the previous song |
| `/fade <seconds>` | Crossfade between songs (0 = off, default 12) |
| `/top` | Most played songs so far |
| `/save` `/load` `/list` `/delete` | Save the queue as a playlist and load it again |

Everything except `/queue` and `/nowplaying` needs the `DJ` role (configurable).

## 🔒 Security by design

- Never reads chat (no message-content intent). DMs get a polite auto-reply and are **never read or stored**
- Slash commands work only inside servers (no DMs, no user-install)
- `ALLOWED_GUILDS`: the bot **leaves every server that isn't on your list**
- Runs in Docker as a non-root user, **read-only filesystem**, all capabilities dropped, memory and process limits
- The token lives only in `.env`, which is git-ignored

## 👀 Showcase only

This is a personal project shared to show what it does and how it is built. It is not open source: you are welcome to look, but not to copy, run or reuse it. See [LICENSE](LICENSE).

## 🧩 How it works

```mermaid
flowchart LR
  U[/play, /search/] --> Y[yt-dlp]
  Y -->|audio file in RAM disk| F[ffmpeg + loudnorm]
  F --> O[Opus encoder]
  O --> V[Discord voice]
  V --> C[Now Playing card]
  C -->|song ends| D[card deleted + file removed]
```

## 📝 Notes

- `davey` is pinned to **0.1.7**: version 0.2.0 breaks voice with discord.py 2.7.x (silent audio).
- yt-dlp updates itself on every container start because YouTube changes often.
- Respect YouTube's Terms of Service and the copyright laws of your country. This project is not affiliated with Discord or YouTube.

## 📄 License

All rights reserved, see [LICENSE](LICENSE).
