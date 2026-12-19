import logging
import os
from collections import defaultdict

import discord
from discord import app_commands

from music import Player, favorites, normalize, resolve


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
    msg = str(error) if isinstance(error, ValueError) else "Не удалось выполнить команду. Проверьте права бота и доступность трека."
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


async def add(i, query):
    access(i)
    normalize(query)
    await i.response.defer(thinking=True)
    track = await resolve(query)
    p, channel = access(i)
    await p.enqueue(channel, track, i.channel.send)
    await i.followup.send(f"В очереди · **{discord.utils.escape_markdown(track.title)}**", view=Panel())


@tree.command(description="Добавить трек по названию или ссылке YouTube или SoundCloud")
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
    await i.response.send_message("**IBIO · Управление музыкой**", view=Panel())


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
    menu = discord.ui.Select(placeholder="Выбрать трек", options=[
        discord.SelectOption(label=t.title[:100], value=t.url) for t in tracks[:25]])

    async def choose(interaction):
        await add(interaction, menu.values[0])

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


class Panel(View):
    def __init__(self):
        super().__init__(timeout=1800)

    @discord.ui.button(label="Пауза / Продолжить")
    async def pause(self, i, button):
        v = access(i)[0].voice
        if v and v.is_paused():
            v.resume()
            msg = "Продолжаю."
        elif v and v.is_playing():
            v.pause()
            msg = "Пауза."
        else:
            msg = "Сейчас ничего не играет."
        await i.response.send_message(msg, ephemeral=True)

    @discord.ui.button(label="Пропустить")
    async def skip(self, i, button):
        p, _ = access(i)
        if not p.voice or not (p.voice.is_playing() or p.voice.is_paused()):
            raise ValueError("Нет активного трека.")
        p.repeat = False
        p.voice.stop()
        await i.response.send_message("Трек пропущен.", ephemeral=True)

    @discord.ui.button(label="Повтор")
    async def repeat(self, i, button):
        p, _ = access(i)
        if not p.current:
            raise ValueError("Нет активного трека.")
        p.repeat = not p.repeat
        await i.response.send_message("Повтор включён." if p.repeat else "Повтор выключен.", ephemeral=True)

    @discord.ui.button(label="❤", style=discord.ButtonStyle.danger)
    async def like(self, i, button):
        track = access(i)[0].current
        if not track:
            raise ValueError("Нет активного трека.")
        favorites(i.user.id, track)
        await i.response.send_message("Трек в избранном.", ephemeral=True)

    @discord.ui.button(label="Избранное")
    async def saved(self, i, button):
        await show_page(i, 0)

    @discord.ui.button(label="Очередь")
    async def queue(self, i, button):
        p, _ = access(i)
        titles = [p.current.title] if p.current else []
        titles.extend(t.title for t, _ in p.queue)
        lines = [f"{n}. {discord.utils.escape_markdown(title[:90])}" for n, title in enumerate(titles[:10], 1)]
        await i.response.send_message("\n".join(lines) or "Очередь пуста.", ephemeral=True)


if __name__ == "__main__":
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set DISCORD_TOKEN")
    logging.basicConfig(level=logging.INFO)
    bot.run(token, log_handler=None)
