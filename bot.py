import asyncio, os, re, uuid, time, random, shutil, logging
from typing import Literal, Optional
import discord
import discord.opus
from discord import app_commands
import yt_dlp

TOKEN = os.environ["DISCORD_TOKEN"]
DJ_ROLE = os.environ.get("DJ_ROLE", "DJ")
OWNER_NAME = os.environ.get("OWNER_NAME", "the owner")  # shown in the DM auto-reply
DEFAULT_VOLUME = int(os.environ.get("DEFAULT_VOLUME", "30"))  # percent
URL_RE = re.compile(r"^https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", re.I)
FFMPEG_OPTS = "-vn -af loudnorm=I=-18:TP=-2:LRA=11 -ar 48000 -ac 2"
MAX_QUEUE = 100
MAX_PLAYLIST = 50
PLAYLIST_RE = re.compile(r"^https?://(www\.|music\.)?youtube\.com/playlist\?.*list=", re.I)
ORANGE = 0xFF8C3C
LOOP_LABEL = {"off": "Off", "track": "🔂 Song", "queue": "🔁 Queue"}

if not discord.opus.is_loaded():
    discord.opus.load_opus("libopus.so.0")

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
        "q": [], "now": None, "vol": DEFAULT_VOLUME, "loop": "off", "ch": None, "np": None,
        "task": None, "t0": 0.0, "paused_at": None, "paused_total": 0.0, "skip": False,
        "gen": 0, "starting": False, "autoplay": False, "last_id": None, "hist": [], "auto_fail": 0, "lock": asyncio.Lock(), "conn": asyncio.Lock(), "idle": None,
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
            return {"id": info.get("id"), "title": info.get("title", "?"), "path": path, "url": info.get("webpage_url") or url,
                    "thumb": info.get("thumbnail"), "dur": info.get("duration") or 0,
                    "uploader": info.get("uploader") or ""}
        except Exception as e:
            last = e
            print("fetch failed with", clients, ":", str(e)[:160], flush=True)
            if "Skipped" in str(e):
                break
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


def fetch_related(vid):
    info = _flat(f"https://www.youtube.com/watch?v={vid}&list=RD{vid}", playlistend=30)
    return [i for i in (entry_to_item(e) for e in (info.get("entries") or [])) if i]


def fetch_search(q):
    info = _flat("ytsearch5:" + q)
    return [i for i in (entry_to_item(e) for e in (info.get("entries") or [])) if i]


# ---------- now playing card ----------

def elapsed(s):
    if not s["t0"]:
        return 0
    ref = s["paused_at"] if s["paused_at"] else time.monotonic()
    return ref - s["t0"] - s["paused_total"]


def build_embed(guild):
    s = st(guild.id)
    item = s["now"]
    vc = guild.voice_client
    paused = bool(vc and vc.is_paused())
    el = min(elapsed(s), item["dur"]) if item["dur"] else elapsed(s)
    pos = int(el / item["dur"] * 15) if item["dur"] else 0
    bar = "▬" * pos + "🔘" + "▬" * (15 - pos)
    e = discord.Embed(
        title="⏸ Paused" if paused else "▶ Now playing",
        description=f"**[{item['title']}]({item['url']})**\n\n{bar}\n`{fmt(el)} / {fmt(item['dur'])}`",
        color=ORANGE,
    )
    if item.get("thumb"):
        e.set_thumbnail(url=item["thumb"])
    e.add_field(name="Requested by", value=item["by"].mention if item.get("by") else "🎲 Autoplay", inline=True)
    if vc and vc.channel:
        e.add_field(name="Voice", value=vc.channel.mention, inline=True)
    e.add_field(name="Volume", value=f"{s['vol']}%", inline=True)
    e.add_field(name="Loop", value=LOOP_LABEL[s["loop"]], inline=True)
    e.add_field(name="Autoplay", value="🎲 On" if s["autoplay"] else "Off", inline=True)
    e.add_field(name="In queue", value=str(len(s["q"])), inline=True)
    nxt = s["q"][0]["title"] if s["q"] else "—"
    e.add_field(name="Up next", value=(nxt[:40] + "…") if len(nxt) > 40 else nxt, inline=True)
    e.set_footer(text="Issa Wave")
    return e


def queue_embed(guild):
    s = st(guild.id)
    e = discord.Embed(title="📜 Queue", color=ORANGE)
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


class PlayerView(discord.ui.View):
    def __init__(self, gid):
        super().__init__(timeout=None)
        self.gid = gid

    async def interaction_check(self, inter: discord.Interaction):
        if inter.data.get("custom_id") == "q_btn" or is_dj(inter.user):
            return True
        await inter.response.send_message(f"You need the **{DJ_ROLE}** role to use the buttons.", ephemeral=True, delete_after=10)
        return False

    async def refresh(self, inter):
        g = inter.guild
        s = st(g.id)
        self.loop_btn.style = discord.ButtonStyle.success if s["loop"] != "off" else discord.ButtonStyle.secondary
        self.auto_btn.style = discord.ButtonStyle.success if s["autoplay"] else discord.ButtonStyle.secondary
        if s["now"]:
            await inter.response.edit_message(embed=build_embed(g), view=self)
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
        vc = inter.guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            st(inter.guild.id)["skip"] = True
            vc.stop()
        await inter.response.defer()

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, row=0, custom_id="stop_btn")
    async def stop_btn(self, inter, button):
        await inter.response.defer()
        await do_stop(inter.guild)

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, row=0, custom_id="loop_btn")
    async def loop_btn(self, inter, button):
        s = st(inter.guild.id)
        s["loop"] = {"off": "track", "track": "queue", "queue": "off"}[s["loop"]]
        await self.refresh(inter)

    @discord.ui.button(emoji="🔀", style=discord.ButtonStyle.secondary, row=0, custom_id="shuf_btn")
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
        self.auto_btn.style = discord.ButtonStyle.success if s["autoplay"] else discord.ButtonStyle.secondary
        await self.refresh(inter)

    @discord.ui.button(label="Queue", emoji="📜", style=discord.ButtonStyle.secondary, row=1, custom_id="q_btn")
    async def q_btn(self, inter, button):
        await inter.response.send_message(embed=queue_embed(inter.guild), ephemeral=True)


def set_volume(guild, pct):
    s = st(guild.id)
    s["vol"] = max(1, min(100, pct))
    vc = guild.voice_client
    if vc and vc.source and hasattr(vc.source, "volume"):
        vc.source.volume = s["vol"] / 100


async def updater(guild, msg):
    while True:
        await asyncio.sleep(10)
        try:
            await msg.edit(embed=build_embed(guild))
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


# ---------- playback ----------

IDLE_STATUS = "✨ Play anything · /play"


async def update_presence():
    """Status line under the bot's name: current song while playing, otherwise a hint."""
    titles = [st(g.id)["now"]["title"] for g in bot.guilds if g.voice_client and st(g.id)["now"]]
    try:
        if titles:
            act = discord.Activity(type=discord.ActivityType.listening, name=titles[0][:100])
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
                url=got["url"])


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
            if item.get("id"):
                s["hist"] = (s["hist"] + [item["id"]])[-100:]
            s["now"] = item
            s["t0"] = time.monotonic()
            s["paused_at"] = None
            s["paused_total"] = 0.0

            def after(err, item=item):
                if err:
                    print("playback error:", err, flush=True)
                asyncio.run_coroutine_threadsafe(on_end(guild, item), bot.loop)

            vc = guild.voice_client
            src = discord.PCMVolumeTransformer(discord.FFmpegPCMAudio(item["path"], options=FFMPEG_OPTS), volume=s["vol"] / 100)
            bitrate = max(64, min(int(vc.channel.bitrate / 1000), 384))
            vc.play(src, after=after, application="audio", bitrate=bitrate, signal_type="music",
                    fec=True, expected_packet_loss=0.05, bandwidth="full")
            await drop_card(s)
            if s["ch"]:
                try:
                    s["np"] = await s["ch"].send(embed=build_embed(guild), view=PlayerView(guild.id))
                    s["task"] = asyncio.create_task(updater(guild, s["np"]))
                except Exception as e:
                    print("could not post card:", e, flush=True)
            await update_presence()
            # warm up the next song while this one plays
            if s["q"] and not s["q"][0]["path"]:
                asyncio.create_task(prefetch(s["q"][0], gen))
            return
    finally:
        s["starting"] = False


async def on_end(guild, item):
    s = st(guild.id)
    if item.get("gen") != s["gen"]:  # stopped by /stop
        rm(item["path"])
        return
    await drop_card(s)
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
            vc = await inter.user.voice.channel.connect()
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

    if PLAYLIST_RE.match(link):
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


@tree.command(name="play", description="Play a YouTube link, a playlist link, or search words")
@app_commands.describe(link="YouTube link, playlist link (youtube.com/playlist?list=...) or search words")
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


@tree.command(name="skip", description="Skip the current song")
@dj_only()
async def skip(inter: discord.Interaction):
    vc = inter.guild.voice_client
    if vc and (vc.is_playing() or vc.is_paused()):
        st(inter.guild.id)["skip"] = True
        vc.stop()
        await inter.response.send_message("⏭ Skipped.", delete_after=5)
    else:
        await inter.response.send_message("Nothing is playing.", ephemeral=True, delete_after=10)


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
        await inter.response.send_message(embed=build_embed(inter.guild), ephemeral=True)
    else:
        await inter.response.send_message("Nothing is playing.", ephemeral=True, delete_after=10)


@tree.command(name="loop", description="Repeat the current song, the whole queue, or nothing")
@app_commands.describe(mode="off, song or queue")
@dj_only()
async def loop(inter: discord.Interaction, mode: Literal["off", "song", "queue"]):
    st(inter.guild.id)["loop"] = "track" if mode == "song" else mode
    await inter.response.send_message(f"🔁 Loop: **{mode}**", delete_after=5)


@tree.command(name="autoplay", description="Keep playing similar songs until everyone leaves or you stop it")
@app_commands.describe(mode="on or off (leave empty to toggle)")
@dj_only()
async def autoplay(inter: discord.Interaction, mode: Optional[Literal["on", "off"]] = None):
    s = st(inter.guild.id)
    new = (not s["autoplay"]) if mode is None else (mode == "on")
    if new and not s["last_id"]:
        return await inter.response.send_message("Play a song first, then I can find similar ones.", ephemeral=True, delete_after=10)
    s["autoplay"] = new
    s["auto_fail"] = 0
    if new:
        text = "🎲 Autoplay **on**. I'll keep playing similar songs until everyone leaves, or until you use `/autoplay off` or `/stop`."
    else:
        text = "🎲 Autoplay **off**."
    await inter.response.send_message(text, delete_after=12)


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
    e.set_footer(text="Private bot")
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
    print("ready as", bot.user, "in", [g.name for g in bot.guilds], flush=True)


bot.run(TOKEN, log_level=logging.INFO)
