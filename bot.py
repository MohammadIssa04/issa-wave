import subprocess, colorsys, signal, atexit, threading, queue as pyqueue, asyncio, os, re, uuid, time, random, shutil, logging, json, array, math, urllib.request, urllib.parse
from typing import Literal, Optional
from concurrent.futures import ThreadPoolExecutor
import discord
import discord.opus
from discord import app_commands
import yt_dlp

TOKEN = os.environ["DISCORD_TOKEN"]
DJ_ROLE = os.environ.get("DJ_ROLE", "DJ")
DEFAULT_VOLUME = int(os.environ.get("DEFAULT_VOLUME", "30"))  # percent
URL_RE = re.compile(r"^https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", re.I)
FFMPEG_OPTS = "-vn -af silenceremove=start_periods=1:start_duration=0.05:start_threshold=-48dB,loudnorm=I=-18:TP=-2:LRA=11 -ar 48000 -ac 2"
FADE_IN, FADE_OUT, XFADE_DEFAULT = 2, 3, 12  # seconds: fade in at start, fade out at end, default crossfade overlap (/fade changes it)
MAX_QUEUE = 100
MAX_PLAYLIST = 50
PLAYLIST_RE = re.compile(r"^https?://(www\.|music\.)?youtube\.com/playlist\?.*list=", re.I)
ORANGE = 0xFF8C3C
PALETTE = [0xFF5E7E, 0xFF8C3C, 0xFFC93C, 0x3DDC97, 0x3CC8FF, 0x7C6CFF, 0xC864FF, 0xFF64C8]
EQ = "▁▂▃▄▅▆▇"


_colcache = {}
_colpool = ThreadPoolExecutor(max_workers=1)


def _cover_color(url):
    """Most vivid colour of a cover image (ffmpeg shrinks it to 24x24). None if it cannot be read."""
    try:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", url, "-vf", "scale=24:24", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, timeout=8).stdout
        if len(raw) < 24 * 24 * 3:
            return None
        px = []
        for i in range(0, 24 * 24 * 3, 3):
            r, g, b = raw[i] / 255, raw[i + 1] / 255, raw[i + 2] / 255
            h, sat, v = colorsys.rgb_to_hsv(r, g, b)
            px.append((sat * v, r, g, b))
        px.sort(reverse=True)
        top = px[: max(8, len(px) // 5)]
        r, g, b = (sum(p[k] for p in top) / len(top) for k in (1, 2, 3))
        h, sat, v = colorsys.rgb_to_hsv(r, g, b)
        r, g, b = colorsys.hsv_to_rgb(h, max(sat, 0.55), max(v, 0.85))  # keep the hue, make it bright enough to show on the card
        return (int(r * 255) << 16) | (int(g * 255) << 8) | int(b * 255)
    except Exception:
        return None


def _warm_color(url):
    _colcache[url] = _cover_color(url)


GENRES = [  # (words in title / channel / tags, icon, label, colour used when the cover colour is unknown)
    (re.compile(r"lo-?fi|chill|study|relax|sleep|calm", re.I), "🌙", "Chill", 0x6C8CFF),
    (re.compile(r"phonk|drift", re.I), "🏎️", "Phonk", 0xB44CFF),
    (re.compile(r"\b(rap|hip.?hop|trap|drill|freestyle|cypher)\b", re.I), "🎤", "Hip-hop", 0xFFB03C),
    (re.compile(r"\b(rock|metal|punk|grunge|hardcore)\b", re.I), "🎸", "Rock", 0xFF4D4D),
    (re.compile(r"\b(edm|house|techno|trance|dubstep|drum ?(and|&|n) ?bass|dnb|club|dj|remix|bass boosted)\b", re.I), "🎛️", "Electronic", 0x3CE0FF),
    (re.compile(r"piano|classical|orchestra|symphony|violin|instrumental", re.I), "🎹", "Classical", 0xE8D8A8),
    (re.compile(r"reggaeton|latino|salsa|bachata|corrido|cumbia|dembow", re.I), "💃", "Latin", 0xFF7A3C),
    (re.compile(r"arab|عرب|مهرجان|\braï\b|\brai\b", re.I), "🪘", "Arabic", 0x3DDC97),
    (re.compile(r"\b(country|folk|bluegrass)\b", re.I), "🤠", "Country", 0xC8924C),
    (re.compile(r"nightcore|sped.?up|slowed", re.I), "🌌", "Edit", 0xC864FF),
]


def genre_of(item):
    """Guess the genre from the title, channel and tags (YouTube gives no real genre). Returns (icon, label, colour or None)."""
    text = f"{item.get('title', '')} {item.get('uploader', '')} {' '.join(item.get('tags') or [])}"
    for rx, icon, label, col in GENRES:
        if rx.search(text):
            return icon, label, col
    return "🎵", "Music", None


def song_color(item):
    """Card colour = taken from the cover art (read in the background, the palette is used until it is ready)."""
    url = item.get("thumb")
    if url:
        if url not in _colcache:
            _colcache[url] = None
            _colpool.submit(_warm_color, url)
        elif _colcache[url] is not None:
            return _colcache[url]
    g = genre_of(item)[2]
    return g or PALETTE[sum(map(ord, item.get("id") or item["title"])) % len(PALETTE)]


def equalizer(playing):
    return " ".join(random.choice(EQ) for _ in range(9)) if playing else " ".join("▁" * 9)
LOOP_LABEL = {"off": "Off", "track": "🔂 Song", "queue": "🔁 Queue"}

if not discord.opus.is_loaded():
    discord.opus.load_opus("libopus.so.0")

OWNER_NAME = os.environ.get("OWNER_NAME", "the owner")  # shown in the DM auto-reply
ALLOWED_GUILDS = {int(x) for x in os.environ.get("ALLOWED_GUILDS", "").replace(" ", "").split(",") if x}
intents = discord.Intents.default()  # no message-content intent: the bot never reads chat
bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(
    bot,
    allowed_contexts=app_commands.AppCommandContext(guild=True, dm_channel=False, private_channel=False),
    allowed_installs=app_commands.AppInstallationType(guild=True, user=False),
)
state = {}


def st(gid):
    return state.setdefault(gid, {
        "q": [], "now": None, "vol": pl_settings().get(str(gid), {}).get("vol", DEFAULT_VOLUME), "loop": "off", "ch": None, "np": None,
        "task": None, "t0": 0.0, "paused_at": None, "paused_total": 0.0, "skip": False,
        "gen": 0, "starting": False, "autoplay": False, "last_id": None, "hist": [], "played": [], "noadd": False, "auto_fail": 0, "skipvotes": set(), "xfade": None, "lock": asyncio.Lock(), "conn": asyncio.Lock(), "idle": None,
    })


def fmt(sec):
    sec = int(max(0, sec or 0))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def is_dj(user):
    return any(r.name.lower() == DJ_ROLE.lower() for r in getattr(user, "roles", []))


def dj_only():
    async def pred(inter: discord.Interaction):
        if is_dj(inter.user):
            return True
        await inter.response.send_message(f"You need the **{DJ_ROLE}** role to use this.", ephemeral=True, delete_after=10)
        return False
    return app_commands.check(pred)


def rm(path):
    if path:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


def fetch(url, outdir):
    last = None
    for clients in (None, ["android_vr"]):
        opts = {
            "format": "bestaudio/best",
            "outtmpl": os.path.join(outdir, "%(id)s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "default_search": "ytsearch1",
            "js_runtimes": {"node": {}},
            "max_filesize": 300 * 1024 * 1024,
            "retries": 3,
            "fragment_retries": 3,
            "match_filter": yt_dlp.utils.match_filter_func("!is_live & duration < 10800"),
        }
        opts["extractor_args"] = {"youtube": ({"player_client": clients} if clients else {"skip": ["hls", "dash", "translated_subs"]})}
        t0 = time.monotonic()
        try:
            with yt_dlp.YoutubeDL(opts) as y:
                info = y.extract_info(url, download=True)
                if info and "entries" in info:
                    info = info["entries"][0] if info["entries"] else None
                if not info:
                    raise Exception("Skipped: live streams and videos over 3 hours are not allowed")
                path = y.prepare_filename(info)
            print(f"[timing] fetched in {time.monotonic() - t0:.1f}s: {info.get('title', '?')[:50]}", flush=True)
            note_fetch(True)
            return {"id": info.get("id"), "title": info.get("title", "?"), "path": path, "url": info.get("webpage_url") or url,
                    "thumb": info.get("thumbnail"), "dur": info.get("duration") or 0,
                    "uploader": info.get("uploader") or "", "tags": (info.get("tags") or [])[:15]}
        except Exception as e:
            last = e
            print("fetch failed with", clients, ":", str(e)[:160], flush=True)
            if "Skipped" in str(e):
                break
    note_fetch(False, str(last))
    raise last


def _flat(url, **extra):
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "js_runtimes": {"node": {}}}
    opts.update(extra)
    with yt_dlp.YoutubeDL(opts) as y:
        return y.extract_info(url, download=False)


def entry_to_item(e):
    vid = e.get("id")
    url = e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else None)
    title = e.get("title") or "?"
    if not url or title in ("[Private video]", "[Deleted video]") or e.get("live_status") == "is_live":
        return None
    thumbs = e.get("thumbnails") or []
    return {"id": vid, "title": title, "path": None, "url": url, "thumb": thumbs[-1]["url"] if thumbs else None,
            "dur": e.get("duration") or 0, "uploader": e.get("channel") or e.get("uploader") or ""}


def fetch_playlist(url):
    info = _flat(url, playlistend=MAX_PLAYLIST)
    items = [i for i in (entry_to_item(e) for e in (info.get("entries") or [])) if i]
    return info.get("title") or "playlist", items


SPOTIFY_RE = re.compile(r"^https?://open\.spotify\.com/(?:intl-[a-z]+/)?(track|album|playlist)/([A-Za-z0-9]+)", re.I)


def spotify_fetch(kind, sid):
    """Public embed page -> (name, [(title, artist), ...]). Only the track titles are used; the audio comes from YouTube."""
    req = urllib.request.Request(f"https://open.spotify.com/embed/{kind}/{sid}", headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace")
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        raise Exception("could not read the Spotify page")
    ent = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    name = ent.get("name") or ent.get("title") or "Spotify"
    if kind == "track":
        return name, [(ent.get("title") or name, (ent.get("artists") or [{"name": ""}])[0]["name"])]
    tl = ent.get("trackList") or []
    return name, [(t.get("title", ""), t.get("subtitle", "").replace("\xa0", " ").split(",")[0].strip()) for t in tl if t.get("title")][:MAX_PLAYLIST]


def fetch_related(vid):
    info = _flat(f"https://www.youtube.com/watch?v={vid}&list=RD{vid}", playlistend=30)
    return [i for i in (entry_to_item(e) for e in (info.get("entries") or [])) if i]


LAST_FILE = "/state/last.json"


def save_last(gid, vid):
    if not vid:
        return
    try:
        try:
            with open(LAST_FILE) as f:
                d = json.load(f)
        except Exception:
            d = {}
        d[str(gid)] = vid
        with open(LAST_FILE + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(LAST_FILE + ".tmp", LAST_FILE)
    except Exception as e:
        print("save_last failed:", str(e)[:100], flush=True)


def load_last(gid):
    try:
        with open(LAST_FILE) as f:
            return json.load(f).get(str(gid))
    except Exception:
        return None


_sugg = {}


_JUNK = re.compile(r"\s*[\(\[][^\)\]]*(official|audio|video|lyric|visuali[sz]er|mv|hd|4k|explicit|clean)[^\)\]]*[\)\]]", re.I)


def pretty(title, uploader):
    """'Don Toliver - TORE UP [Official Audio]' + 'Don Toliver' -> 'TORE UP — Don Toliver'."""
    t = _JUNK.sub("", title)
    t = re.sub(r"\s*\|.*$", "", t).strip()
    up = re.sub(r"\s*-\s*Topic$|VEVO$", "", uploader or "", flags=re.I).strip()
    if up and t.lower().startswith(up.lower() + " - "):
        t = t[len(up) + 3:].strip()
    return f"{t} — {up}" if up else t


def suggest(q):
    """Search-as-you-type: top YouTube hits as (label, url). Cached 10 min."""
    key = q.lower().strip()
    hit = _sugg.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    res, seen = [], set()
    for r in fetch_search(q):
        lab = pretty(r["title"], r["uploader"])[:100]
        if r.get("url") and len(r["url"]) <= 100 and lab.lower() not in seen:
            seen.add(lab.lower())
            res.append((lab, r["url"]))
    if len(_sugg) > 300:
        _sugg.clear()
    _sugg[key] = (time.time(), res)
    return res


def fetch_search(q):
    info = _flat("ytsearch5:" + q)
    return [i for i in (entry_to_item(e) for e in (info.get("entries") or [])) if i]


# ---------- now playing card ----------

def elapsed(s):
    if not s["t0"]:
        return 0
    ref = s["paused_at"] if s["paused_at"] else time.monotonic()
    return ref - s["t0"] - s["paused_total"]


def _png(w, h):
    """Fully transparent RGBA PNG, used only to give the lower embed the same width as the cover embed."""
    import zlib, struct
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x00" * (w * 4) for _ in range(h))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


PAD_PNG = _png(400, 2)


def pad_file():
    import io
    return discord.File(io.BytesIO(PAD_PNG), filename="pad.png")


def build_embed(guild):
    """Now Playing card: one clean embed. Genre line, big cover (colour taken from it), thin progress line, short info, next song."""
    s = st(guild.id)
    item = s["now"]
    vc = guild.voice_client
    paused = bool(vc and vc.is_paused())
    el = min(elapsed(s), item["dur"]) if item["dur"] else elapsed(s)
    pos = min(int(el / item["dur"] * 16) if item["dur"] else 0, 16)
    bar = "━" * pos + "●" + "─" * (16 - pos)
    ppl = sum(1 for m in vc.channel.members if not m.bot) if vc and vc.channel else 0
    icon, label, _ = genre_of(item)
    e = discord.Embed(color=song_color(item))
    e.set_author(name=("PAUSED" if paused else "NOW PLAYING") + f"  ·  {icon} {label}")
    artist = f"\n**{item['uploader'][:40]}**" if item.get("uploader") else ""
    loop = {"off": "off", "track": "song", "queue": "queue"}[s["loop"]]
    e.description = (f"## [{item['title'][:90]}]({item['url']}){artist}\n\n"
                     f"`{fmt(el)}` {bar} `{fmt(item['dur'])}`\n\n"
                     f"🔊 {s['vol']}%  ·  🔁 {loop}  ·  🎲 {'on' if s['autoplay'] else 'off'}  ·  👥 {ppl}")
    if s["q"]:
        n = s["q"][0]
        song_color(n)  # read the next cover's colour in advance
        e.description += f"\n\n⏭ **Next:** {n['title'][:60]}"
    if item.get("thumb"):
        e.set_image(url=item["thumb"])
    by = item.get("by")
    if by:
        e.set_footer(text=f"Requested by {by.display_name}", icon_url=by.display_avatar.url)
    else:
        e.set_footer(text="🎲 Autoplay")
    return [e]


def queue_embed(guild):
    s = st(guild.id)
    e = discord.Embed(title="📜 Queue", color=song_color(st(guild.id)["now"]) if st(guild.id)["now"] else ORANGE)
    if st(guild.id)["now"] and st(guild.id)["now"].get("thumb"):
        e.set_thumbnail(url=st(guild.id)["now"]["thumb"])
    lines = []
    if s["now"]:
        lines.append(f"**Now:** [{s['now']['title']}]({s['now']['url']}) `{fmt(s['now']['dur'])}`")
    for i, x in enumerate(s["q"][:15]):
        lines.append(f"`{i + 1}.` {x['title'][:70]} `{fmt(x['dur'])}`")
    if len(s["q"]) > 15:
        lines.append(f"…and {len(s['q']) - 15} more")
    total = sum(x["dur"] for x in s["q"])
    e.description = "\n".join(lines) or "The queue is empty."
    if s["q"]:
        e.set_footer(text=f"{len(s['q'])} songs · {fmt(total)} total · Loop: {LOOP_LABEL[s['loop']]}")
    return e


def xfade_secs(gid):
    v = st(gid)["xfade"]
    if v is None:
        v = pl_settings().get(str(gid), {}).get("xfade", XFADE_DEFAULT)
        st(gid)["xfade"] = v
    return v


def pl_settings():
    try:
        with open(STATE_DIR + "/settings.json") as f:
            return json.load(f)
    except Exception:
        return {}


def remember(s, item):
    if not item or not item.get("url"):
        return
    s["played"] = (s["played"] + [{"id": item.get("id"), "title": item["title"], "path": None, "url": item["url"],
                                   "thumb": item.get("thumb"), "dur": item.get("dur", 0), "uploader": item.get("uploader", ""),
                                   "by": item.get("by")}])[-20:]


def go_back(inter):
    s = st(inter.guild.id)
    vc = inter.guild.voice_client
    if not vc or not s["now"]:
        return "Nothing is playing."
    if not s["played"]:
        return "There is no previous song yet."
    s["q"].insert(0, s["played"].pop())
    s["noadd"] = True
    s["skip"] = True
    vc.stop()
    return None


def humans_in(vc):
    return [m for m in vc.channel.members if not m.bot] if vc and vc.channel else []


def skip_decision(inter):
    """DJ or a lone listener skips at once; otherwise a majority of the people in the voice channel must vote."""
    vc = inter.guild.voice_client
    if not vc or not (vc.is_playing() or vc.is_paused()):
        return False, "Nothing is playing."
    u = inter.user
    if not u.voice or u.voice.channel != vc.channel:
        return False, "Join my voice channel to skip."
    s = st(inter.guild.id)
    hs = humans_in(vc)
    if is_dj(u) or len(hs) <= 1:
        return True, "⏭ Skipped."
    s["skipvotes"].add(u.id)
    s["skipvotes"] &= {m.id for m in hs}
    need = len(hs) // 2 + 1
    if len(s["skipvotes"]) >= need:
        return True, f"⏭ Skipped by vote ({len(s['skipvotes'])}/{need})."
    return False, f"🗳 Skip vote {len(s['skipvotes'])}/{need}. Others in the channel can press ⏭ or use /skip."


EMOJI_DIR = "/app/emojis"
APP_EMOJIS = {}
EMOJI_BTN = {"back_btn": "iw_prev", "pp_btn": "iw_playpause", "skip_btn": "iw_next", "stop_btn": "iw_stop", "loop_btn": "iw_loop",
             "shuf_btn": "iw_shuffle", "vd_btn": "iw_voldown", "vu_btn": "iw_volup", "auto_btn": "iw_dice", "q_btn": "iw_queue"}


async def setup_emojis():
    """Upload the button icons as the app's own emojis (once). If it fails the buttons keep the normal emojis."""
    try:
        have = {e.name: e for e in await bot.fetch_application_emojis()}
        for name in set(EMOJI_BTN.values()):
            e = have.get(name)
            if not e:
                with open(f"{EMOJI_DIR}/{name}.png", "rb") as f:
                    e = await bot.create_application_emoji(name=name, image=f.read())
            APP_EMOJIS[name] = discord.PartialEmoji(name=e.name, id=e.id, animated=False)
    except Exception as ex:
        print("app emojis failed:", str(ex)[:150], flush=True)


class PlayerView(discord.ui.View):
    def __init__(self, gid):
        super().__init__(timeout=None)
        self.gid = gid
        for child in self.children:
            em = APP_EMOJIS.get(EMOJI_BTN.get(getattr(child, "custom_id", None)))
            if em:
                child.emoji = em

    async def interaction_check(self, inter: discord.Interaction):
        if inter.data.get("custom_id") in ("q_btn", "skip_btn") or is_dj(inter.user):
            return True
        await inter.response.send_message(f"You need the **{DJ_ROLE}** role to use the buttons.", ephemeral=True, delete_after=10)
        return False

    async def refresh(self, inter):
        g = inter.guild
        s = st(g.id)
        self.loop_btn.style = discord.ButtonStyle.success if s["loop"] != "off" else discord.ButtonStyle.secondary
        self.auto_btn.style = discord.ButtonStyle.success if s["autoplay"] else discord.ButtonStyle.secondary
        if s["now"]:
            await inter.response.edit_message(embeds=build_embed(g), view=self)
        else:
            await inter.response.defer()

    @discord.ui.button(emoji="⏮️", style=discord.ButtonStyle.secondary, row=0, custom_id="back_btn")
    async def back_btn(self, inter, button):
        msg = go_back(inter)
        if msg:
            await inter.response.send_message(msg, ephemeral=True, delete_after=6)
        else:
            await inter.response.defer()

    @discord.ui.button(emoji="⏯️", style=discord.ButtonStyle.primary, row=0, custom_id="pp_btn")
    async def pp_btn(self, inter, button):
        vc = inter.guild.voice_client
        s = st(inter.guild.id)
        if vc and vc.is_playing():
            vc.pause()
            s["paused_at"] = time.monotonic()
        elif vc and vc.is_paused():
            vc.resume()
            s["paused_total"] += time.monotonic() - (s["paused_at"] or time.monotonic())
            s["paused_at"] = None
        await self.refresh(inter)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, row=0, custom_id="skip_btn")
    async def skip_btn(self, inter, button):
        ok, msg = skip_decision(inter)
        if ok:
            st(inter.guild.id)["skip"] = True
            inter.guild.voice_client.stop()
            await inter.response.defer()
        else:
            await inter.response.send_message(msg, ephemeral=True, delete_after=8)

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, row=0, custom_id="stop_btn")
    async def stop_btn(self, inter, button):
        await inter.response.defer()
        await do_stop(inter.guild)

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, row=0, custom_id="loop_btn")
    async def loop_btn(self, inter, button):
        s = st(inter.guild.id)
        s["loop"] = {"off": "track", "track": "queue", "queue": "off"}[s["loop"]]
        await self.refresh(inter)

    @discord.ui.button(emoji="🔀", style=discord.ButtonStyle.secondary, row=1, custom_id="shuf_btn")
    async def shuf_btn(self, inter, button):
        random.shuffle(st(inter.guild.id)["q"])
        await self.refresh(inter)

    @discord.ui.button(emoji="🔉", style=discord.ButtonStyle.secondary, row=1, custom_id="vd_btn")
    async def vd_btn(self, inter, button):
        set_volume(inter.guild, st(inter.guild.id)["vol"] - 10)
        await self.refresh(inter)

    @discord.ui.button(emoji="🔊", style=discord.ButtonStyle.secondary, row=1, custom_id="vu_btn")
    async def vu_btn(self, inter, button):
        set_volume(inter.guild, st(inter.guild.id)["vol"] + 10)
        await self.refresh(inter)

    @discord.ui.button(label="Autoplay", emoji="🎲", style=discord.ButtonStyle.secondary, row=1, custom_id="auto_btn")
    async def auto_btn(self, inter, button):
        s = st(inter.guild.id)
        s["autoplay"] = not s["autoplay"]
        s["auto_fail"] = 0
        kick_autoplay(inter.guild)
        self.auto_btn.style = discord.ButtonStyle.success if s["autoplay"] else discord.ButtonStyle.secondary
        await self.refresh(inter)

    @discord.ui.button(label="Queue", emoji="📜", style=discord.ButtonStyle.secondary, row=1, custom_id="q_btn")
    async def q_btn(self, inter, button):
        await inter.response.send_message(embed=queue_embed(inter.guild), ephemeral=True)


def set_volume(guild, pct):
    s = st(guild.id)
    s["vol"] = max(1, min(100, pct))
    try:  # remember the volume per server, also after a restart
        d = pl_settings()
        d.setdefault(str(guild.id), {})["vol"] = s["vol"]
        with open(STATE_DIR + "/settings.json.tmp", "w") as f:
            json.dump(d, f)
        os.replace(STATE_DIR + "/settings.json.tmp", STATE_DIR + "/settings.json")
    except Exception as e:
        print("volume save failed:", str(e)[:100], flush=True)
    vc = guild.voice_client
    if vc and vc.source and hasattr(vc.source, "volume"):
        vc.source.volume = s["vol"] / 100


async def updater(guild, msg):
    while True:
        await asyncio.sleep(10)
        write_state()
        try:
            await msg.edit(embeds=build_embed(guild))
        except discord.NotFound:
            return
        except Exception:
            pass


async def drop_card(s):
    if s["task"]:
        s["task"].cancel()
        s["task"] = None
    msg, s["np"] = s["np"], None
    if msg:
        try:
            await msg.delete()
        except Exception:
            pass



# ---------- crossfade audio source ----------

def _scale(a, g):
    arr = array.array("h")
    arr.frombytes(a)
    return array.array("h", [int(x * g) for x in arr]).tobytes()


def _mix(a, b, t):
    go, gi = math.cos(t * math.pi / 2), math.sin(t * math.pi / 2)  # equal-power crossfade
    A = array.array("h"); A.frombytes(a)
    B = array.array("h"); B.frombytes(b)
    return array.array("h", [max(-32768, min(32767, int(x * go + y * gi))) for x, y in zip(A, B)]).tobytes()


def _pcm(item):
    return discord.FFmpegPCMAudio(item["path"], options=FFMPEG_OPTS)


class PreSource:
    """Starts decoding the next song in a background thread a few seconds early, so the crossfade never waits on ffmpeg start-up."""

    def __init__(self, item):
        self.item = item
        self.q = pyqueue.Queue(maxsize=300)  # 6 s of 20 ms frames
        self.src = _pcm(item)
        self.dead = False
        self.done = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.dead:
            try:
                d = self.src.read()
            except Exception:
                d = b""
            while not self.dead:
                try:
                    self.q.put(d, timeout=0.5)
                    break
                except pyqueue.Full:
                    pass
            if not d:
                return

    def read(self):
        if self.done:
            return b""
        d = self.q.get()
        if not d:
            self.done = True
        return d

    def cleanup(self):
        self.dead = True
        try:
            while True:
                self.q.get_nowait()
        except pyqueue.Empty:
            pass
        try:
            self.src.cleanup()
        except Exception:
            pass


class XSource(discord.AudioSource):
    """Plays one song, fades it in/out, and overlaps the next queued song over the last seconds (crossfade)."""

    def __init__(self, item, peek, on_mix, xf):
        self.xf = xf                # callable: crossfade seconds right now
        self.item = item            # the song that counts as 'now' (switches when the overlap starts)
        self.cur = _pcm(item)
        self.cur_dur = item.get("dur") or 0
        self.n = 0                  # 20 ms frames read of cur
        self.nxt = None
        self.pre = None
        self.pre_failed = False
        self.nx_dur = 0
        self.mi = 0
        self.mt = 1
        self.fresh = True           # first song: fade in
        self.peek, self.on_mix = peek, on_mix

    def _promote(self):
        try:
            self.cur.cleanup()
        except Exception:
            pass
        self.cur, self.nxt = self.nxt, None
        self.cur_dur, self.n, self.fresh = self.nx_dur, self.mi, False

    def read(self):
        a = self.cur.read()
        self.n += 1
        remain = (self.cur_dur - self.n * 0.02) if self.cur_dur >= 30 else None
        xf = self.xf()
        if self.nxt is None and self.pre is None and not self.pre_failed and remain is not None and xf > 0 and remain <= xf + 4:
            try:
                nx = self.peek()
                if nx and (nx.get("dur") or 0) >= 30 and nx is not self.item:
                    self.pre = PreSource(nx)
            except Exception as e:
                print("pre-buffer failed:", str(e)[:100], flush=True)
                self.pre, self.pre_failed = None, True
        if self.nxt is None and remain is not None and xf > 0 and remain <= xf:
            try:
                nx = self.peek()
            except Exception:
                nx = None
            if not nx and not getattr(self, "_warned", False):
                self._warned = True
                print("[crossfade] next song not ready, no overlap", flush=True)
            if nx and (nx.get("dur") or 0) >= 30 and nx is not self.item:
                try:
                    if self.pre and self.pre.item is nx:
                        self.nxt, self.pre = self.pre, None
                    else:
                        if self.pre:
                            self.pre.cleanup()
                            self.pre = None
                        self.nxt = _pcm(nx)
                    self.nx_dur = nx.get("dur") or 0
                    self.mi, self.mt = 0, max(1, int(remain * 50))
                    self.item = nx
                    self.on_mix(nx)
                    print(f"[crossfade] {xf}s into: {str(nx.get('title'))[:60]}", flush=True)
                except Exception as e:
                    print("crossfade start failed:", str(e)[:100], flush=True)
                    self.nxt = None
        if self.nxt is not None:
            b = self.nxt.read()
            if not a:
                if not b:
                    return b""
                self.mi += 1  # the old song ended early: finish the fade-in instead of jumping to full volume
                out = _scale(b, math.sin(min(1.0, self.mi / self.mt) * math.pi / 2))
                if self.mi >= self.mt:
                    self._promote()
                return out
            self.mi += 1
            out = _mix(a, b, min(1.0, self.mi / self.mt)) if b else a
            if self.mi >= self.mt:
                self._promote()
            return out
        if not a:
            return b""
        g = 1.0
        if self.fresh and self.n <= FADE_IN * 50:
            g = self.n / (FADE_IN * 50)
        if remain is not None and remain <= FADE_OUT:
            g = min(g, max(0.0, remain / FADE_OUT))
        return _scale(a, g) if g < 1.0 else a

    def cleanup(self):
        for p in (self.cur, self.nxt, self.pre):
            try:
                if p:
                    p.cleanup()
            except Exception:
                pass


# ---------- playback ----------

IDLE_STATUS = "✨ Play anything · /play"

# ---------- state for the Homepage widget (read-only info, no user data) ----------
STATE_DIR = "/state"
ALIVE = STATE_DIR + "/alive"          # exists while running; still there at start = last run ended without a clean stop
REASON = STATE_DIR + "/restart-reason"  # written by the watchdog / self-update before a restart
CHANNELS = STATE_DIR + "/channels.json"
SELFUPDATE = STATE_DIR + "/selfupdate"
BREAK_RE = re.compile(r"sign in|403|unable to extract|nsig|player response|requested format|confirm you.re not a bot|http error 4", re.I)


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return None


def _rmf(path):
    try:
        os.remove(path)
    except Exception:
        pass


# What happened last time? Read before anything overwrites the state files.
PREV_REASON = _read(REASON)
_rmf(REASON)
PREV_CRASHED = os.path.exists(ALIVE) and not PREV_REASON
try:
    with open(STATE_DIR + "/state.json") as _f:
        PREV_STATE = json.load(_f)
except Exception:
    PREV_STATE = {}
try:
    with open(ALIVE, "w") as _f:
        _f.write(str(int(time.time())))
except Exception:
    pass


def _clean_exit(*a):
    _rmf(ALIVE)
    os._exit(0)


signal.signal(signal.SIGTERM, _clean_exit)  # as PID 1 the bot ignored docker stop before
atexit.register(lambda: _rmf(ALIVE))
_fails = 0


def note_fetch(ok, err=""):
    """Count consecutive fetch failures that look like YouTube changed something. After 3: update yt-dlp (restart)."""
    global _fails
    if ok:
        _fails = 0
        return
    if BREAK_RE.search(err) and "private" not in err.lower() and "unavailable" not in err.lower():
        _fails += 1
        if _fails >= 3:
            _fails = 0
            try:
                bot.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self_update()))
            except Exception:
                pass


async def self_update():
    try:
        last = float(_read(SELFUPDATE) or 0)
    except Exception:
        last = 0
    if time.time() - last < 3600:  # at most once an hour, so it can never loop
        return
    with open(SELFUPDATE, "w") as f:
        f.write(str(time.time()))
    for g in bot.guilds:
        s = st(g.id)
        if s["now"] or s["q"]:
            await say(s, "🔧 YouTube changed something. I'm updating myself and restarting, back in about a minute.", 30)
    with open(REASON, "w") as f:
        f.write("update")
    await asyncio.sleep(3)
    os._exit(1)  # docker restarts the container and yt-dlp is updated on start


async def heartbeat():
    """Written every 20 s. The watchdog restarts the bot if this stops (frozen)."""
    while True:
        try:
            with open(STATE_DIR + "/heartbeat", "w") as f:
                f.write(str(int(time.time())))
        except Exception:
            pass
        await asyncio.sleep(20)


async def announce_restart():
    """After a crash, freeze or self-update: tell the channel where music was playing (only if it played in the last 15 min)."""
    if not (PREV_REASON or PREV_CRASHED):
        return
    if not (PREV_STATE.get("now") and time.time() - PREV_STATE.get("ts", 0) < 900):
        return
    texts = {"update": "✅ Updated and back. Your queue was cleared, use `/play` again.",
             "hang": "⚠️ I froze and was restarted automatically. I'm back, your queue was cleared, use `/play` again."}
    text = texts.get(PREV_REASON, "⚠️ I crashed and restarted by myself. I'm back, your queue was cleared, use `/play` again.")
    try:
        with open(CHANNELS) as f:
            chans = json.load(f)
    except Exception:
        chans = {}
    for cid in set(chans.values()):
        ch = bot.get_channel(int(cid))
        if ch:
            try:
                await ch.send(text, delete_after=90)
            except Exception:
                pass


def write_state():
    try:
        now = None
        q = []
        listeners = 0
        auto = False
        chans = {}
        for g in bot.guilds:
            s = st(g.id)
            if s["ch"]:
                chans[str(g.id)] = s["ch"].id
            if g.voice_client:
                listeners = max(listeners, sum(1 for m in g.voice_client.channel.members if not m.bot))
            if g.voice_client and s["now"]:
                it = s["now"]
                paused = s["paused_at"] is not None
                pos = ((s["paused_at"] if paused else time.monotonic()) - s["t0"] - s["paused_total"])
                now = {"title": it["title"], "artist": it.get("uploader", ""), "thumb": it.get("thumb"), "dur": it.get("dur", 0),
                       "pos": int(max(0, pos)), "paused": paused, "auto": bool(it.get("auto")), "loop": s["loop"], "vol": s["vol"]}
                q = [x["title"] for x in s["q"][:5]] + ([f"+{len(s['q']) - 5} more"] if len(s["q"]) > 5 else [])
                auto = s["autoplay"]
        if chans:
            try:
                with open(CHANNELS, "w") as f:
                    json.dump(chans, f)
            except Exception:
                pass
        tmp = STATE_DIR + "/state.json.tmp"
        with open(tmp, "w") as f:
            json.dump({"ts": int(time.time()), "online": True, "now": now, "queue": q, "listeners": listeners, "autoplay": auto}, f)
        os.replace(tmp, STATE_DIR + "/state.json")
    except Exception as e:
        print("state write failed:", str(e)[:100], flush=True)


def log_play(item):
    try:
        with open(STATE_DIR + "/plays.jsonl", "a") as f:
            f.write(json.dumps({"t": int(time.time()), "title": item["title"][:120], "artist": (item.get("uploader") or "")[:80], "auto": bool(item.get("auto"))}) + "\n")
    except Exception as e:
        print("play log failed:", str(e)[:100], flush=True)



def short_title(t, n=22):
    """Member-list line is narrow: drop (feat…)/[Official Video] parts and cut to n chars."""
    t = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", t).strip(" -–|")
    t = re.sub(r"\s+(feat\.?|ft\.?|featuring)\s.*$", "", t, flags=re.I).strip()
    t = t or "music"
    if len(t) > n and " - " in t:  # too long with artist: keep just the song name
        t = t.split(" - ", 1)[1].strip() or t
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


async def update_presence():
    """Status line under the bot's name: current song while playing, otherwise a hint."""
    write_state()
    titles = [st(g.id)["now"]["title"] for g in bot.guilds if g.voice_client and st(g.id)["now"]]
    try:
        if titles:
            act = discord.Activity(type=discord.ActivityType.listening, name="🎧 " + short_title(titles[0], 19))
        else:
            act = discord.CustomActivity(name=IDLE_STATUS)
        await bot.change_presence(activity=act)
    except Exception as e:
        print("presence failed:", str(e)[:100], flush=True)


async def say(s, text, secs=10):
    if s["ch"]:
        try:
            await s["ch"].send(text, delete_after=secs)
        except Exception:
            pass


async def autoplay_pick(guild):
    s = st(guild.id)
    try:
        recs = await asyncio.get_running_loop().run_in_executor(None, fetch_related, s["last_id"])
    except Exception as e:
        print("autoplay lookup failed:", str(e)[:160], flush=True)
        return None
    fresh = [r for r in recs if r["id"] not in s["hist"] and (not r["dur"] or r["dur"] <= 720)]
    if not fresh:
        return None
    pick = random.choice(fresh[:8])
    pick["by"] = None
    pick["auto"] = True
    return pick


async def _download(item):
    outdir = f"/tmp/{uuid.uuid4().hex}"
    os.makedirs(outdir)
    try:
        got = await asyncio.get_running_loop().run_in_executor(None, fetch, item["url"], outdir)
    except Exception:
        shutil.rmtree(outdir, ignore_errors=True)
        raise
    item.update(path=got["path"], thumb=got["thumb"] or item.get("thumb"), dur=got["dur"] or item["dur"],
                url=got["url"], tags=got.get("tags"))


async def ensure_file(item):
    """Download a lazy (playlist/search) item right before it plays (shared with prefetch)."""
    if item["path"]:
        return
    if not item.get("_t"):
        item["_t"] = asyncio.ensure_future(_download(item))
    await asyncio.shield(item["_t"])


async def prefetch(item, gen):
    try:
        await ensure_file(item)
    except Exception as e:
        print("prefetch failed:", str(e)[:120], flush=True)


async def preview_next(guild, item, gen):
    """With autoplay on and an empty queue, pick the next song right away so 'Up next' shows it and it is ready in time."""
    s = st(guild.id)
    try:
        if not (s["autoplay"] and not s["q"] and s["now"] is item and gen == s["gen"]):
            return
        nxt = await autoplay_pick(guild)
        if nxt and s["autoplay"] and not s["q"] and s["now"] is item and gen == s["gen"]:
            s["q"].append(nxt)
            await prefetch(nxt, gen)
    except Exception as e:
        print("preview failed:", str(e)[:120], flush=True)


def kick_autoplay(guild):
    """Autoplay was just switched on while a song is playing: line up the next song right away."""
    s = st(guild.id)
    if s["autoplay"] and s["now"] and not s["q"]:
        asyncio.create_task(preview_next(guild, s["now"], s["gen"]))


async def play_next(guild):
    s = st(guild.id)
    if s["starting"]:
        return
    s["starting"] = True
    try:
        while True:
            vc = guild.voice_client
            if not vc or vc.is_playing() or vc.is_paused():
                return
            if not s["q"] and s["autoplay"] and s["last_id"]:
                nxt = await autoplay_pick(guild)
                if nxt:
                    s["q"].append(nxt)
                else:
                    s["autoplay"] = False
                    await say(s, "🎲 Autoplay stopped: could not find a similar song.")
            if not s["q"]:
                s["now"] = None
                await update_presence()
                s["idle"] = asyncio.create_task(idle_leave(guild, s["gen"]))
                return
            if s["idle"]:
                s["idle"].cancel()
                s["idle"] = None
            item = s["q"].pop(0)
            gen = s["gen"]
            try:
                await ensure_file(item)
            except Exception as e:
                print("could not fetch queued song:", str(e)[:160], flush=True)
                if item.get("auto"):
                    s["auto_fail"] += 1
                    if s["auto_fail"] >= 3:
                        s["autoplay"] = False
                        await say(s, "🎲 Autoplay stopped: songs keep failing to download.")
                if s["ch"]:
                    try:
                        await s["ch"].send(f"⚠ Skipped **{item['title'][:80]}** (could not fetch it).", delete_after=10)
                    except Exception:
                        pass
                continue
            if gen != s["gen"] or not guild.voice_client:  # stopped while downloading
                rm(item["path"])
                return
            item["gen"] = gen
            s["auto_fail"] = 0
            s["last_id"] = item.get("id") or s["last_id"]
            save_last(guild.id, item.get("id"))
            if item.get("id"):
                s["hist"] = (s["hist"] + [item["id"]])[-100:]
            s["now"] = item
            s["skipvotes"].clear()
            log_play(item)
            s["t0"] = time.monotonic()
            s["paused_at"] = None
            s["paused_total"] = 0.0

            def peek():
                if s["loop"] == "track" or s["skip"] or gen != s["gen"]:
                    return None
                q = s["q"]
                if q and q[0].get("path") and os.path.exists(q[0]["path"]):
                    return q[0]
                return None

            def on_mix(nx):
                nx["gen"] = gen
                asyncio.run_coroutine_threadsafe(handoff(guild, nx), bot.loop)

            xsrc = {}

            def after(err):
                if err:
                    print("playback error:", err, flush=True)
                asyncio.run_coroutine_threadsafe(on_end(guild, xsrc["x"].item), bot.loop)

            vc = guild.voice_client
            xsrc["x"] = XSource(item, peek, on_mix, lambda: xfade_secs(guild.id))
            src = discord.PCMVolumeTransformer(xsrc["x"], volume=s["vol"] / 100)
            bitrate = max(64, min(int(vc.channel.bitrate / 1000), 384))
            vc.play(src, after=after, application="audio", bitrate=bitrate, signal_type="music",
                    fec=False, expected_packet_loss=0.01, bandwidth="full")
            print(f"[audio] opus {bitrate} kbps (voice channel limit {int(vc.channel.bitrate / 1000)} kbps)", flush=True)
            await drop_card(s)
            if s["ch"]:
                try:
                    s["np"] = await s["ch"].send(embeds=build_embed(guild), view=PlayerView(guild.id))
                    s["task"] = asyncio.create_task(updater(guild, s["np"]))
                except Exception as e:
                    print("could not post card:", e, flush=True)
            await update_presence()
            # warm up the next song while this one plays
            if s["q"] and not s["q"][0]["path"]:
                asyncio.create_task(prefetch(s["q"][0], gen))
            elif not s["q"] and s["autoplay"]:
                asyncio.create_task(preview_next(guild, item, gen))
            return
    finally:
        s["starting"] = False


async def handoff(guild, item):
    """The crossfade into `item` has started: it is now the current song."""
    s = st(guild.id)
    if item.get("gen") != s["gen"]:
        return
    if s["q"] and s["q"][0] is item:
        s["q"].pop(0)
    elif item in s["q"]:
        s["q"].remove(item)
    old = s["now"]
    if old and old is not item:
        remember(s, old)
        if s["loop"] == "queue":
            s["q"].append(old)
        else:
            rm(old["path"])
    s["auto_fail"] = 0
    s["last_id"] = item.get("id") or s["last_id"]
    save_last(guild.id, item.get("id"))
    if item.get("id"):
        s["hist"] = (s["hist"] + [item["id"]])[-100:]
    s["now"] = item
    s["skipvotes"].clear()
    log_play(item)
    s["t0"] = time.monotonic()
    s["paused_at"] = None
    s["paused_total"] = 0.0
    gen = s["gen"]
    await drop_card(s)
    if s["ch"]:
        try:
            s["np"] = await s["ch"].send(embeds=build_embed(guild), view=PlayerView(guild.id))
            s["task"] = asyncio.create_task(updater(guild, s["np"]))
        except Exception as e:
            print("could not post card:", e, flush=True)
    await update_presence()
    if s["q"] and not s["q"][0]["path"]:
        asyncio.create_task(prefetch(s["q"][0], gen))
    elif not s["q"] and s["autoplay"]:
        asyncio.create_task(preview_next(guild, item, gen))


async def on_end(guild, item):
    s = st(guild.id)
    if item.get("gen") != s["gen"]:  # stopped by /stop
        rm(item["path"])
        return
    await drop_card(s)
    if s["noadd"]:
        s["noadd"] = False
    else:
        remember(s, item)
    skipped, s["skip"] = s["skip"], False
    if s["loop"] == "track" and not skipped:
        s["q"].insert(0, item)
    elif s["loop"] == "queue":
        s["q"].append(item)
    else:
        rm(item["path"])
    await play_next(guild)


async def idle_leave(guild, gen):
    await asyncio.sleep(180)
    s = st(guild.id)
    vc = guild.voice_client
    if vc and vc.is_connected() and not vc.is_playing() and not vc.is_paused() and not s["q"] and s["gen"] == gen:
        await vc.disconnect()


async def do_stop(guild):
    s = st(guild.id)
    s["gen"] += 1
    for it in s["q"]:
        rm(it["path"])
    s["q"].clear()
    s["now"] = None
    s["loop"] = "off"
    s["autoplay"] = False
    s["last_id"] = None
    if s["idle"]:
        s["idle"].cancel()
        s["idle"] = None
    vc = guild.voice_client
    if vc:
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        await vc.disconnect()
    await drop_card(s)
    await update_presence()


# ---------- commands ----------

async def fsend(inter, content, secs=None):
    """Follow-up message that deletes itself after `secs` seconds (webhook sends have no delete_after)."""
    try:
        m = await inter.followup.send(content, wait=True)
    except discord.NotFound:  # the original reply was deleted meanwhile
        return None
    if secs:
        asyncio.create_task(m.delete(delay=secs))
    return m


async def get_vc(inter):
    s = st(inter.guild.id)
    async with s["conn"]:
        vc = inter.guild.voice_client
        if not vc:
            vc = await inter.user.voice.channel.connect(self_deaf=True)
        elif vc.channel != inter.user.voice.channel:
            await vc.move_to(inter.user.voice.channel)
        return vc


async def enqueue(inter: discord.Interaction, link: str):
    """inter must already be deferred. Handles single videos, search words and playlists."""
    s = st(inter.guild.id)
    if not inter.user.voice or not inter.user.voice.channel:
        return await fsend(inter, "Join a voice channel first.", secs=10)
    if len(s["q"]) >= MAX_QUEUE:
        return await fsend(inter, "The queue is full.", secs=10)
    s["ch"] = inter.channel
    loop = asyncio.get_running_loop()
    s["t_cmd"] = time.monotonic()
    # join the voice channel while the song downloads (saves ~1 s)
    vc_task = asyncio.create_task(get_vc(inter))

    async def fail(text):
        try:
            await vc_task
            await play_next(inter.guild)  # starts the idle timer if nothing is queued
        except Exception:
            pass
        return await fsend(inter, text, secs=15)

    spm = SPOTIFY_RE.match(link)
    sp_items = None
    if spm:
        try:
            sname, tracks = await loop.run_in_executor(None, spotify_fetch, spm.group(1).lower(), spm.group(2))
        except Exception as e:
            return await fail(f"Could not read that Spotify link: {str(e)[:150]}")
        if not tracks:
            return await fail("That Spotify link has no songs.")
        if spm.group(1).lower() == "track":
            link = f"{tracks[0][1]} - {tracks[0][0]}".strip(" -")
        else:
            sp_items = [{"id": None, "title": (f"{a} - {t}" if a else t), "path": None, "url": "ytsearch1:" + (f"{a} - {t}" if a else t),
                         "thumb": None, "dur": 0, "uploader": a} for t, a in tracks]
    if sp_items:
        items = sp_items[: MAX_QUEUE - len(s["q"])]
        msg = f"🟢 Added **{len(items)}** songs from Spotify **{sname[:80]}** (played from YouTube)"
    elif PLAYLIST_RE.match(link):
        try:
            name, items = await loop.run_in_executor(None, fetch_playlist, link)
        except Exception as e:
            return await fail(f"Could not read that playlist: {str(e)[:200]}")
        items = items[: MAX_QUEUE - len(s["q"])]
        if not items:
            return await fail("That playlist has no playable songs.")
        msg = f"📃 Added **{len(items)}** songs from **{name[:80]}**"
    else:
        if not URL_RE.match(link):
            link = "ytsearch1:" + link
        outdir = f"/tmp/{uuid.uuid4().hex}"
        os.makedirs(outdir)
        try:
            item = await loop.run_in_executor(None, fetch, link, outdir)
        except Exception as e:
            shutil.rmtree(outdir, ignore_errors=True)
            return await fail(f"Could not fetch that: {str(e)[:200]}")
        items = [item]
        msg = None
    for it in items:
        it["by"] = inter.user
    try:
        vc = await vc_task
    except Exception as e:
        for it in items:
            rm(it["path"])
        return await fsend(inter, f"Could not join the voice channel: {str(e)[:150]}", secs=15)
    async with s["lock"]:
        busy = vc.is_playing() or vc.is_paused()
        s["q"].extend(items)
        if msg is None:
            msg = f"➕ Added to queue: **{items[0]['title']}** (#{len(s['q'])})" if busy else f"▶ **{items[0]['title']}**"
        await fsend(inter, msg, secs=8)
        await play_next(inter.guild)
        print(f"[timing] command to playing: {time.monotonic() - s['t_cmd']:.1f}s", flush=True)


async def song_autocomplete(inter: discord.Interaction, current: str):
    q = (current or "").strip()
    if len(q) < 2 or q.startswith(("http://", "https://")):
        return []
    try:
        res = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, suggest, q), 2.4)
    except Exception:
        return []
    return [app_commands.Choice(name=n, value=u) for n, u in res]


@tree.command(name="play", description="Play a YouTube link, a playlist link, or search words")
@app_commands.describe(link="YouTube link, playlist link (youtube.com/playlist?list=...) or search words")
@app_commands.autocomplete(link=song_autocomplete)
@dj_only()
async def play(inter: discord.Interaction, link: str):
    if not inter.user.voice or not inter.user.voice.channel:
        return await inter.response.send_message("Join a voice channel first.", ephemeral=True, delete_after=10)
    await inter.response.defer()
    await enqueue(inter, link)


class SearchView(discord.ui.View):
    def __init__(self, user, results):
        super().__init__(timeout=60)
        self.user = user
        self.results = results
        self.message = None
        for i, r in enumerate(results):
            b = discord.ui.Button(label=str(i + 1), style=discord.ButtonStyle.primary, row=0)
            b.callback = self.make_cb(r)
            self.add_item(b)
        c = discord.ui.Button(emoji="✖️", style=discord.ButtonStyle.danger, row=0)
        c.callback = self.cancel
        self.add_item(c)

    async def interaction_check(self, inter):
        if inter.user.id == self.user.id:
            return True
        await inter.response.send_message("Only the person who searched can pick.", ephemeral=True, delete_after=8)
        return False

    def make_cb(self, r):
        async def cb(inter: discord.Interaction):
            await inter.response.defer()
            self.stop()
            try:
                await inter.message.delete()
            except Exception:
                pass
            await enqueue(inter, r["url"])
        return cb

    async def cancel(self, inter: discord.Interaction):
        self.stop()
        await inter.response.defer()
        try:
            await inter.message.delete()
        except Exception:
            pass

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.delete()
            except Exception:
                pass


@tree.command(name="search", description="Search YouTube and pick one of 5 results")
@app_commands.describe(query="What to search for")
@app_commands.autocomplete(query=song_autocomplete)
@dj_only()
async def search(inter: discord.Interaction, query: str):
    if not inter.user.voice or not inter.user.voice.channel:
        return await inter.response.send_message("Join a voice channel first.", ephemeral=True, delete_after=10)
    await inter.response.defer()
    try:
        results = await asyncio.get_running_loop().run_in_executor(None, fetch_search, query)
    except Exception as e:
        return await fsend(inter, f"Search failed: {str(e)[:200]}", secs=15)
    if not results:
        return await fsend(inter, "No results.", secs=10)
    e = discord.Embed(title=f"🔎 Results for “{query[:80]}”", color=ORANGE,
                      description="\n".join(f"**{i + 1}.** {r['title'][:80]} — {r['uploader'][:30]} `{fmt(r['dur'])}`"
                                            for i, r in enumerate(results)))
    e.set_footer(text="Pick a number within 60 seconds")
    view = SearchView(inter.user, results)
    view.message = await inter.followup.send(embed=e, view=view, wait=True)


@tree.command(name="previous", description="Go back to the previous song")
@dj_only()
async def previous(inter: discord.Interaction):
    msg = go_back(inter)
    if msg:
        return await inter.response.send_message(msg, ephemeral=True, delete_after=8)
    await inter.response.send_message("⏮ Going back.", delete_after=5)


@tree.command(name="skip", description="Skip the current song (with several listeners, a majority must vote)")
async def skip(inter: discord.Interaction):
    ok, msg = skip_decision(inter)
    if ok:
        st(inter.guild.id)["skip"] = True
        inter.guild.voice_client.stop()
        await inter.response.send_message(msg, delete_after=5)
    else:
        await inter.response.send_message(msg, ephemeral=not msg.startswith("🗳"), delete_after=10)


@tree.command(name="top", description="Most played songs so far")
async def top(inter: discord.Interaction):
    from collections import Counter
    c = Counter()
    try:
        with open(STATE_DIR + "/plays.jsonl") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    c[(d["title"], d.get("artist", ""))] += 1
                except Exception:
                    pass
    except Exception:
        pass
    if not c:
        return await inter.response.send_message("Nothing played yet.", ephemeral=True, delete_after=8)
    medals = ["🥇", "🥈", "🥉"]
    lines = [f"{medals[i] if i < 3 else f'`{i + 1}.`'} **{t[:60]}** · {n}×" for i, ((t, a), n) in enumerate(c.most_common(10))]
    e = discord.Embed(title="🏆 Top played", description="\n".join(lines), color=ORANGE)
    e.set_footer(text=f"Issa Wave · {sum(c.values())} plays in total")
    await inter.response.send_message(embed=e, delete_after=60)


@tree.command(name="fade", description="Set the crossfade between songs in seconds (0 = off, default 12)")
@app_commands.describe(seconds="0-20 seconds")
@dj_only()
async def fade(inter: discord.Interaction, seconds: app_commands.Range[int, 0, 20]):
    st(inter.guild.id)["xfade"] = seconds
    d = pl_settings()
    d.setdefault(str(inter.guild_id), {})["xfade"] = seconds
    try:
        with open(STATE_DIR + "/settings.json.tmp", "w") as f:
            json.dump(d, f)
        os.replace(STATE_DIR + "/settings.json.tmp", STATE_DIR + "/settings.json")
    except Exception as e:
        print("settings save failed:", str(e)[:100], flush=True)
    await inter.response.send_message(f"🎚 Crossfade is now **{seconds} s**." if seconds else "🎚 Crossfade **off** (songs only fade out/in).", delete_after=8)


@tree.command(name="pause", description="Pause or resume")
@dj_only()
async def pause(inter: discord.Interaction):
    vc = inter.guild.voice_client
    s = st(inter.guild.id)
    if vc and vc.is_playing():
        vc.pause()
        s["paused_at"] = time.monotonic()
        await inter.response.send_message("⏸ Paused.", delete_after=5)
    elif vc and vc.is_paused():
        vc.resume()
        s["paused_total"] += time.monotonic() - (s["paused_at"] or time.monotonic())
        s["paused_at"] = None
        await inter.response.send_message("▶ Resumed.", delete_after=5)
    else:
        await inter.response.send_message("Nothing is playing.", ephemeral=True, delete_after=10)


@tree.command(name="stop", description="Stop playing, clear the queue and leave")
@dj_only()
async def stop(inter: discord.Interaction):
    await inter.response.send_message("⏹ Stopped.", delete_after=5)
    await do_stop(inter.guild)


@tree.command(name="volume", description="Set the volume (1-100, default 30)")
@app_commands.describe(percent="Volume in percent, 1-100")
@dj_only()
async def volume(inter: discord.Interaction, percent: app_commands.Range[int, 1, 100]):
    set_volume(inter.guild, percent)
    await inter.response.send_message(f"🔊 Volume set to {percent}%.", delete_after=5)


@tree.command(name="queue", description="Show what is playing and the queue")
async def queue(inter: discord.Interaction):
    await inter.response.send_message(embed=queue_embed(inter.guild), ephemeral=True)


@tree.command(name="nowplaying", description="Show the current song")
async def nowplaying(inter: discord.Interaction):
    if st(inter.guild.id)["now"] and inter.guild.voice_client:
        await inter.response.send_message(embeds=build_embed(inter.guild), ephemeral=True)
    else:
        await inter.response.send_message("Nothing is playing.", ephemeral=True, delete_after=10)


@tree.command(name="loop", description="Repeat the current song, the whole queue, or nothing")
@app_commands.describe(mode="off, song or queue")
@dj_only()
async def loop(inter: discord.Interaction, mode: Literal["off", "song", "queue"]):
    st(inter.guild.id)["loop"] = "track" if mode == "song" else mode
    await inter.response.send_message(f"🔁 Loop: **{mode}**", delete_after=5)


@tree.command(name="autoplay", description="Endless music in the style of the last song. Just run it, no song needed")
@app_commands.describe(mode="on or off (leave empty to toggle)")
@dj_only()
async def autoplay(inter: discord.Interaction, mode: Optional[Literal["on", "off"]] = None):
    s = st(inter.guild.id)
    new = (not s["autoplay"]) if mode is None else (mode == "on")
    if not new:
        s["autoplay"] = False
        return await inter.response.send_message("🎲 Autoplay **off**.", delete_after=8)
    if not s["last_id"]:
        s["last_id"] = load_last(inter.guild.id)  # remembered from last time, even after a restart
    if not s["last_id"]:
        return await inter.response.send_message("I don't know your style yet. Play one song first, then `/autoplay` keeps it going.", ephemeral=True, delete_after=12)
    vc = inter.guild.voice_client
    idle = not (vc and (vc.is_playing() or vc.is_paused())) and not s["q"]
    if idle and not (inter.user.voice and inter.user.voice.channel):
        return await inter.response.send_message("Join a voice channel first.", ephemeral=True, delete_after=10)
    s["autoplay"] = True
    s["auto_fail"] = 0
    e = discord.Embed(title="🎲 Autoplay on", color=ORANGE,
                      description="Endless mix in the same style as your last song.\nStops with `/autoplay off`, `/stop`, or when everyone leaves.")
    if not idle:
        kick_autoplay(inter.guild)  # pick the next song now so Up next and /queue show it at once
        return await inter.response.send_message(embed=e, delete_after=12)
    await inter.response.defer()
    s["ch"] = inter.channel
    try:
        await get_vc(inter)
    except Exception as ex:
        s["autoplay"] = False
        return await fsend(inter, f"Could not join the voice channel: {str(ex)[:150]}", secs=15)
    s["t_cmd"] = time.monotonic()
    try:
        asyncio.create_task((await inter.followup.send(embed=e, wait=True)).delete(delay=12))
    except Exception:
        pass
    await play_next(inter.guild)

@tree.command(name="shuffle", description="Shuffle the queue")
@dj_only()
async def shuffle(inter: discord.Interaction):
    random.shuffle(st(inter.guild.id)["q"])
    await inter.response.send_message("🔀 Queue shuffled.", delete_after=5)


@tree.command(name="remove", description="Remove a song from the queue")
@app_commands.describe(position="Position in the queue (see /queue)")
@dj_only()
async def remove(inter: discord.Interaction, position: app_commands.Range[int, 1, 100]):
    s = st(inter.guild.id)
    if position > len(s["q"]):
        return await inter.response.send_message("No song at that position.", ephemeral=True, delete_after=10)
    it = s["q"].pop(position - 1)
    rm(it["path"])
    await inter.response.send_message(f"🗑 Removed **{it['title']}**", delete_after=8)


@tree.command(name="clear", description="Clear the queue (keeps the current song)")
@dj_only()
async def clear(inter: discord.Interaction):
    s = st(inter.guild.id)
    for it in s["q"]:
        rm(it["path"])
    s["q"].clear()
    await inter.response.send_message("🧹 Queue cleared.", delete_after=5)



# ---------- saved playlists (per server, stored in /state/playlists.json) ----------
PL_FILE = STATE_DIR + "/playlists.json"
pl_group = app_commands.Group(name="playlist", description="Save and load queues")


def pl_load():
    try:
        with open(PL_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def pl_save(d):
    tmp = PL_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, PL_FILE)


async def pl_names(inter: discord.Interaction, current: str):
    names = list(pl_load().get(str(inter.guild_id), {}))
    return [app_commands.Choice(name=n, value=n) for n in names if current.lower() in n.lower()][:25]


@pl_group.command(name="save", description="Save the current song and the queue as a playlist")
@app_commands.describe(name="Name of the playlist")
@dj_only()
async def pl_save_cmd(inter: discord.Interaction, name: app_commands.Range[str, 1, 40]):
    s = st(inter.guild.id)
    songs = [x for x in ([s["now"]] if s["now"] else []) + s["q"] if x.get("url")]
    if not songs:
        return await inter.response.send_message("Nothing to save: play something first.", ephemeral=True, delete_after=10)
    d = pl_load()
    g = d.setdefault(str(inter.guild_id), {})
    if name not in g and len(g) >= 20:
        return await inter.response.send_message("Too many saved playlists (max 20). Delete one first.", ephemeral=True, delete_after=10)
    g[name] = [{"id": x.get("id"), "title": x["title"][:150], "url": x["url"], "uploader": (x.get("uploader") or "")[:80],
                "dur": x.get("dur") or 0, "thumb": x.get("thumb")} for x in songs[:100]]
    pl_save(d)
    await inter.response.send_message(f"💾 Saved **{name}** ({len(g[name])} songs).", delete_after=8)


@pl_group.command(name="load", description="Add a saved playlist to the queue")
@app_commands.describe(name="Name of the playlist")
@app_commands.autocomplete(name=pl_names)
@dj_only()
async def pl_load_cmd(inter: discord.Interaction, name: str):
    songs = pl_load().get(str(inter.guild_id), {}).get(name)
    if not songs:
        return await inter.response.send_message("No playlist with that name. Use /playlist list.", ephemeral=True, delete_after=10)
    if not inter.user.voice or not inter.user.voice.channel:
        return await inter.response.send_message("Join a voice channel first.", ephemeral=True, delete_after=10)
    await inter.response.defer()
    s = st(inter.guild.id)
    s["ch"] = inter.channel
    items = [dict(x, path=None, by=inter.user) for x in songs][: MAX_QUEUE - len(s["q"])]
    if not items:
        return await fsend(inter, "The queue is full.", secs=10)
    try:
        vc = await get_vc(inter)
    except Exception as e:
        return await fsend(inter, f"Could not join the voice channel: {str(e)[:150]}", secs=15)
    async with s["lock"]:
        s["q"].extend(items)
        await fsend(inter, f"📃 Added **{len(items)}** songs from **{name}**", secs=8)
        await play_next(inter.guild)


@pl_group.command(name="list", description="Show the saved playlists")
async def pl_list_cmd(inter: discord.Interaction):
    g = pl_load().get(str(inter.guild_id), {})
    text = "\n".join(f"• **{n}** ({len(v)} songs)" for n, v in g.items()) or "No saved playlists yet. Use /playlist save."
    await inter.response.send_message(text, ephemeral=True)


@pl_group.command(name="delete", description="Delete a saved playlist")
@app_commands.describe(name="Name of the playlist")
@app_commands.autocomplete(name=pl_names)
@dj_only()
async def pl_delete_cmd(inter: discord.Interaction, name: str):
    d = pl_load()
    if name not in d.get(str(inter.guild_id), {}):
        return await inter.response.send_message("No playlist with that name.", ephemeral=True, delete_after=10)
    del d[str(inter.guild_id)][name]
    pl_save(d)
    await inter.response.send_message(f"🗑 Deleted **{name}**.", delete_after=8)


tree.add_command(pl_group)


@tree.error
async def on_err(inter: discord.Interaction, err):
    if isinstance(err, app_commands.CheckFailure):
        return
    print("command error:", inter.command.name if inter.command else "?", repr(err), flush=True)
    try:
        msg = f"Something went wrong: {str(err)[:200]}"
        if inter.response.is_done():
            await fsend(inter, msg, secs=15)
        else:
            await inter.response.send_message(msg, ephemeral=True, delete_after=15)
    except Exception:
        pass


@bot.event
async def on_voice_state_update(member, before, after):
    vc = member.guild.voice_client
    if vc and vc.channel and not any(not m.bot for m in vc.channel.members):
        await do_stop(member.guild)


async def sync_guild(g):
    tree.copy_global_to(guild=g)
    cmds = await tree.sync(guild=g)
    print("synced", len(cmds), "commands to", g.name, flush=True)


dm_seen = {}  # user id -> last time we answered a DM (anti-spam)
OWNER_ID = None


@bot.event
async def on_message(m: discord.Message):
    """Private messages only: politely say who I talk to. Message text is never read or stored."""
    if m.guild is not None or m.author.bot:
        return
    now = time.monotonic()
    if now - dm_seen.get(m.author.id, -1e9) < 300:
        return
    dm_seen[m.author.id] = now
    if OWNER_ID and m.author.id == OWNER_ID:
        e = discord.Embed(title=f"Hey {OWNER_NAME} 👋", color=ORANGE,
                          description="I only take commands inside your servers.\nJoin a voice channel and use `/play`, `/search` or `/autoplay`.")
    else:
        e = discord.Embed(title=f"Sorry, I only talk to {OWNER_NAME} 🎧", color=ORANGE,
                          description="I'm **Issa Wave**, a private music bot. I can't chat or take commands in DMs.\n\n"
                                      f"If you want info, contact **{OWNER_NAME}** directly.")
    e.set_footer(text="Issa Wave · private bot")
    try:
        await m.channel.send(embed=e)
    except Exception:
        pass


async def check_allowed(g):
    if ALLOWED_GUILDS and g.id not in ALLOWED_GUILDS:
        print("leaving unauthorised server:", g.name, g.id, flush=True)
        await g.leave()
        return False
    return True


@bot.event
async def on_guild_join(g):
    if await check_allowed(g):
        await sync_guild(g)


async def clean_stale(g):
    """Delete this bot's own leftover cards/replies (from before a restart)."""
    cutoff = discord.utils.utcnow() - __import__("datetime").timedelta(hours=1)
    for ch in g.text_channels:
        try:
            async for m in ch.history(limit=40, after=cutoff, before=discord.utils.utcnow() - __import__("datetime").timedelta(seconds=30)):
                if m.author.id == bot.user.id:
                    try:
                        await m.delete()
                    except Exception:
                        pass
        except Exception:
            pass


def warm_up():
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "js_runtimes": {"node": {}},
                               "extractor_args": {"youtube": {"skip": ["hls", "dash", "translated_subs"]}}}) as y:
            y.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
    except Exception:
        pass


_started = False


@bot.event
async def on_ready():
    global OWNER_ID
    try:
        app = await bot.application_info()
        OWNER_ID = app.team.owner_id if app.team else app.owner.id
    except Exception:
        OWNER_ID = None
    for g in list(bot.guilds):
        if not await check_allowed(g):
            continue
        await clean_stale(g)
    asyncio.get_running_loop().run_in_executor(None, warm_up)
    for g in bot.guilds:
        await sync_guild(g)
    await update_presence()
    await bot.http.bulk_upsert_global_commands(bot.application_id, [])
    global _started
    if not _started:
        _started = True
        await setup_emojis()
        asyncio.ensure_future(heartbeat())
        await announce_restart()
    print("ready as", bot.user, "in", [g.name for g in bot.guilds], flush=True)


bot.run(TOKEN, log_level=logging.INFO)
