import asyncio
import logging
import os
from collections import defaultdict

import discord
from discord import app_commands

from music import Player, SourceError, alternatives, favorites, normalize, original_link, resolve, slots, youtube_title
from yt_dlp.utils import DownloadError


class Bot(discord.Client):
    async def setup_hook(self):
        await tree.sync()

    async def on_ready(self):
        logging.info("IBIO connected")

    async def on_voice_state_update(self, member, before, after):
        if member == self.user and after.channel is None:
            player = players.get(member.guild.id)
            if player and player.voice and not player.voice.is_connected():
                await player.clear()


bot = Bot(intents=discord.Intents(guilds=True, voice_states=True),
          allowed_mentions=discord.AllowedMentions.none())
tree = app_commands.CommandTree(bot)
players = defaultdict(Player)


async def failure(i, error):
    error = getattr(error, "original", error)
    logging.warning("Command failure (%s)", type(error).__name__)
    if isinstance(error, ValueError):
        msg = str(error)
    elif isinstance(error, discord.Forbidden):
        msg = "Discord запретил действие. Проверьте права бота в канале."
    else:
        msg = "Не удалось выполнить команду. Попробуйте ещё раз."
    if i.response.is_done():
        await i.followup.send(msg, ephemeral=True)
    else:
        await i.response.send_message(msg, ephemeral=True)


tree.error(failure)


class View(discord.ui.View):
    async def on_error(self, interaction, error, item):
        await failure(interaction, error)


def access(i):
    channel = getattr(getattr(i.user, "voice", None), "channel", None)
    if not channel:
        raise ValueError("Сначала войдите в голосовой канал сервера.")
    p = players[i.guild_id]
    if p.voice and p.voice.channel != channel:
        raise ValueError("Войдите в голосовой канал бота.")
    return p, channel


async def offer_versions(i, target, reason):
    async with slots:
        title = await asyncio.to_thread(youtube_title, target)
        try:
            matches = await asyncio.to_thread(alternatives, title) if title else []
        except (DownloadError, OSError, ValueError):
            matches = []
    if not matches:
        await i.followup.send(f"{reason} Попробуйте /play с названием трека или ссылкой SoundCloud.",
                              ephemeral=True)
        return
    view = View(timeout=180)
    menu = discord.ui.Select(placeholder="Выбрать версию с SoundCloud", options=[
        discord.SelectOption(label=t.title[:100], value=str(n),
                             description=((duration(t.duration) + " · ") if t.duration else "")
                             + t.url.split("/")[3][:70]) for n, t in enumerate(matches)])

    async def choose(interaction):
        access(interaction)
        selected = matches[int(menu.values[0])]
        await interaction.response.edit_message(content="Загружаю выбранный трек…", view=None)
        try:
            recording = await resolve(selected.url)
            video = normalize(target).rsplit("=", 1)[1]
            track = recording.with_origin(target, title, f"https://i.ytimg.com/vi/{video}/hqdefault.jpg")
            link = await enqueue(interaction, track)
            text = f"Добавлено · **{discord.utils.escape_markdown(track.title)}**\n[Открыть плеер]({link})"
        except (SourceError, ValueError) as error:
            text = str(error)
        await interaction.edit_original_response(content=text)

    menu.callback = choose
    view.add_item(menu)
    await i.followup.send(f"{reason}\nПо названию **{discord.utils.escape_markdown(title)}** "
                          "нашлись записи на SoundCloud. Выберите одну для очереди.", view=view, ephemeral=True)


async def add(i, query):
    access(i)
    target = normalize(query)
    await i.response.defer(thinking=True, ephemeral=True)
    try:
        track = await resolve(query)
    except SourceError as error:
        if target.startswith("https://www.youtube.com/watch?"):
            return await offer_versions(i, original_link(query, target), str(error))
        raise
    link = await enqueue(i, track)
    label = f"Добавлено · {track.platform}"
    await i.followup.send(f"{label} · **{discord.utils.escape_markdown(track.title)}**\n[Открыть плеер]({link})", ephemeral=True)


async def enqueue(i, track):
    p, channel = access(i)
    await p.enqueue(channel, track, i.channel.send)
    return await boards[i.guild_id].show(p, i.channel)


@tree.command(description="Название или ссылка на трек YouTube, SoundCloud, Spotify или Яндекс Музыки")
@app_commands.guild_only()
async def play(i: discord.Interaction, url: str):
    await add(i, url)


@tree.command(name="dis", description="Очистить очередь и отключить бота")
@app_commands.guild_only()
async def leave(i: discord.Interaction):
    p, _ = access(i)
    await i.response.defer(ephemeral=True, thinking=True)
    await p.clear()
    await i.followup.send("Очередь очищена.", ephemeral=True)


@tree.command(description="Открыть панель управления")
@app_commands.guild_only()
async def panel(i: discord.Interaction):
    await i.response.defer(thinking=True, ephemeral=True)
    link = await boards[i.guild_id].show(players[i.guild_id], i.channel, replace=True)
    await i.followup.send(f"[Перейти к плееру]({link})", ephemeral=True)


@tree.command(name="favorites", description="Мои любимые треки")
@app_commands.guild_only()
async def show_favorites(i: discord.Interaction):
    await show_page(i, 0)


async def show_page(i, page, edit=False):
    tracks = favorites(i.user.id, page=page)
    if not tracks:
        await i.response.send_message("В избранном пока пусто. Нажмите ❤ во время воспроизведения.", ephemeral=True)
        return
    view = View(timeout=300)
    menu = discord.ui.Select(placeholder=f"Избранное  ·  Страница {page + 1}", options=[
        discord.SelectOption(label=t.title[:100], value=str(n)) for n, t in enumerate(tracks[:25])])

    async def choose(interaction):
        await add(interaction, tracks[int(menu.values[0])].url)

    menu.callback = choose
    view.add_item(menu)
    for label, target in [("Назад", page - 1), ("Далее", page + 1)]:
        if target < 0 or (target > page and len(tracks) <= 25):
            continue
        button = discord.ui.Button(label=label)

        async def change(interaction, number=target):
            await show_page(interaction, number, True)

        button.callback = change
        view.add_item(button)
    if edit:
        await i.response.edit_message(view=view)
    else:
        await i.response.send_message(view=view, ephemeral=True)


def duration(seconds):
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:{minutes:02}" if hours else str(minutes)) + f":{seconds:02}"


def queue_lines(tracks, start=0):
    return "\n".join(f"`{n:02}`  {discord.utils.escape_markdown(t.title[:80])}"
                     for n, t in enumerate(tracks, start + 1))


def card(p):
    track = p.current
    if not track:
        embed = discord.Embed(title="Что послушаем?", color=0x8B83FF,
                              description="Войдите в голосовой канал и нажмите **Добавить** или **Избранное**.")
        embed.set_author(name="IBIO  /  Музыка")
        return embed
    paused = p.voice.is_paused()
    state = "Пауза" if paused else "Сейчас играет" if p.voice.is_playing() else "Загрузка…"
    info = [track.platform]
    if track.duration:
        info.append(duration(track.duration))
    if p.repeat:
        info.append("Повтор включён")
    embed = discord.Embed(title=track.title, url=track.url, description="  ·  ".join(info),
                          color=0xF5BB56 if paused else 0x8B83FF)
    embed.set_author(name=f"IBIO  /  {state}")
    if track.cover:
        embed.set_thumbnail(url=track.cover)
    if p.queue:
        embed.add_field(name=f"Дальше  ·  {len(p.queue)}",
                        value=queue_lines([t for t, _ in list(p.queue)[:3]]), inline=False)
    embed.set_footer(text=f"♫  {p.voice.channel.name}   •   /panel")
    return embed


def presentation(p, channel):
    embed = card(p)
    view = Panel(p)
    if channel.permissions_for(channel.guild.me).embed_links:
        return dict(embed=embed, content=None, view=view)
    lines = [embed.author.name, f"**{discord.utils.escape_markdown(embed.title)}**", embed.description]
    lines.extend(f"{field.name}\n{field.value}" for field in embed.fields)
    return dict(content="\n".join(lines), embed=None, view=view)


class Board:
    def __init__(self):
        self.message = None
        self.lock = asyncio.Lock()
        self.pending = None

    def schedule(self, p):
        if not self.pending or self.pending.done():
            self.pending = asyncio.create_task(self.refresh(p))

    async def refresh(self, p):
        await asyncio.sleep(0.35)
        self.pending = None
        async with self.lock:
            if self.message:
                try:
                    await self.message.edit(**presentation(p, self.message.channel))
                except discord.HTTPException as exc:
                    logging.warning("Panel refresh failed (%s)", exc.status)
                    if exc.status == 404:
                        self.message = None

    async def show(self, p, channel, replace=False):
        async with self.lock:
            old = self.message
            if old and not replace and old.channel.id == channel.id:
                try:
                    await old.edit(**presentation(p, channel))
                    return old.jump_url
                except discord.NotFound:
                    pass
            self.message = await channel.send(**presentation(p, channel))
            p.changed = lambda: self.schedule(p)
            if old:
                try:
                    await old.edit(content="Панель закрыта. Откройте плеер через /panel.", embed=None, view=None)
                except discord.HTTPException:
                    pass
            return self.message.jump_url


boards = defaultdict(Board)


class Search(discord.ui.Modal, title="Добавить в очередь"):
    query = discord.ui.TextInput(label="Название или ссылка", max_length=400,
                                 placeholder="YouTube, SoundCloud, Spotify или Яндекс Музыка")

    async def on_submit(self, interaction):
        await add(interaction, self.query.value)

    async def on_error(self, interaction, error):
        await failure(interaction, error)


async def queue_page(i, page=0, edit=False):
    p, _ = access(i)
    tracks = [t for t, _ in p.queue]
    pages = max(1, (len(tracks) + 9) // 10)
    page = min(page, pages - 1)
    start = page * 10
    embed = discord.Embed(title=f"Очередь  ·  {len(tracks)}", color=0x8B83FF,
                          description=queue_lines(tracks[start:start + 10], start) or "Дальше треков нет.")
    if p.current:
        embed.set_author(name=f"Сейчас  /  {p.current.title[:240]}")
    embed.set_footer(text=f"Страница {page + 1} из {pages}")
    view = View(timeout=300)
    for label, target in [("Назад", page - 1), ("Далее", page + 1)]:
        if 0 <= target < pages:
            button = discord.ui.Button(label=label)

            async def change(interaction, number=target):
                await queue_page(interaction, number, True)

            button.callback = change
            view.add_item(button)
    payload = dict(embed=embed, view=view)
    if not i.app_permissions.embed_links:
        payload = dict(content=f"{embed.title}\n{embed.description}\n{embed.footer.text}", view=view)
    if edit:
        await i.response.edit_message(**payload)
    else:
        await i.response.send_message(**payload, ephemeral=True)


class Panel(View):
    def __init__(self, p):
        super().__init__(timeout=3600)
        paused = p.voice and p.voice.is_paused()
        active = paused or (p.voice and p.voice.is_playing())
        self.pause.disabled = self.skip.disabled = not active
        self.repeat.disabled = self.like.disabled = not p.current
        self.queue.disabled = not p.queue
        if paused:
            self.pause.label = "Продолжить"
            self.pause.emoji = "▶️"
        if p.repeat:
            self.repeat.style = discord.ButtonStyle.success

    @discord.ui.button(label="Пауза", emoji="⏸️", style=discord.ButtonStyle.primary, row=0)
    async def pause(self, i, button):
        p, _ = access(i)
        if p.voice and p.voice.is_paused():
            p.voice.resume()
        elif p.voice and p.voice.is_playing():
            p.voice.pause()
        else:
            raise ValueError("Сейчас ничего не играет.")
        p.changed()
        await i.response.defer()

    @discord.ui.button(label="Далее", emoji="⏭️", row=0)
    async def skip(self, i, button):
        p, _ = access(i)
        if not p.voice or not (p.voice.is_playing() or p.voice.is_paused()):
            raise ValueError("Нет активного трека.")
        p.repeat = False
        p.voice.stop()
        await i.response.defer()

    @discord.ui.button(label="Повтор", emoji="🔂", row=0)
    async def repeat(self, i, button):
        p, _ = access(i)
        if not p.current:
            raise ValueError("Нет активного трека.")
        p.repeat = not p.repeat
        p.changed()
        await i.response.defer()

    @discord.ui.button(emoji="❤️", row=0)
    async def like(self, i, button):
        track = access(i)[0].current
        if not track:
            raise ValueError("Нет активного трека.")
        favorites(i.user.id, track)
        await i.response.send_message("Трек в избранном.", ephemeral=True)

    @discord.ui.button(label="Добавить", emoji="➕", style=discord.ButtonStyle.primary, row=1)
    async def search(self, i, button):
        access(i)
        await i.response.send_modal(Search())

    @discord.ui.button(label="Очередь", row=1)
    async def queue(self, i, button):
        await queue_page(i)

    @discord.ui.button(label="Избранное", row=1)
    async def saved(self, i, button):
        await show_page(i, 0)


if __name__ == "__main__":
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set DISCORD_TOKEN")
    logging.basicConfig(level=logging.INFO)
    bot.run(token, log_handler=None)
