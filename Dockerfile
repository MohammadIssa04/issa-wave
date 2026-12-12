FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libopus0 nodejs ca-certificates && rm -rf /var/lib/apt/lists/*
# davey is pinned: 0.2.0 does not work with discord.py 2.7.x (voice encryption never becomes ready, no audio)
RUN pip install --no-cache-dir "discord.py[voice]" yt-dlp "davey==0.1.7"
WORKDIR /app
COPY bot.py /app/bot.py
COPY assets/emojis /app/emojis
ENV HOME=/tmp
# yt-dlp is updated on every start (YouTube changes often)
CMD ["sh","-c","pip install -q --no-cache-dir -U --target /tmp/ytdlp yt-dlp >/dev/null 2>&1; PYTHONPATH=/tmp/ytdlp exec python -u bot.py"]
