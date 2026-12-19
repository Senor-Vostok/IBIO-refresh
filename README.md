# IBIO

Музыкальный бот для Discord на Python 3.12. Для установки приложения на сервер
нужны scopes `bot` и `applications.commands` и права просмотра канала,
отправки сообщений, подключения и передачи голоса. Для обложек включите «Встраивать ссылки». Привилегированные intents не нужны.

Войдите в голосовой канал. Вызовите `/play` с названием трека или ссылкой на трек
SoundCloud или видео YouTube. Очередь общая для участников канала, до 50 ожидающих треков.
`/panel` открывает новую карточку плеера в текущем чате. Она обновляется при смене
трека, паузе и повторе. Через час без взаимодействия откройте её заново.
«Добавить» открывает поиск, «Далее» пропускает трек, «Очередь» показывает по 10
позиций на странице. ❤ сохраняет текущий трек,
`/favorites` открывает личный список. `/dis` сбрасывает очередь и отключает бота.
При перезапуске сохраняется только избранное. YouTube может ограничивать доступ с IP хостинга.
Служба ищет по названию в SoundCloud. Префикс `yt:` выбирает YouTube, `sc:` выбирает SoundCloud. Для смены источника по умолчанию укажите `IBIO_SEARCH=yt` в /etc/ibio.env. Для YouTube используется IPv4. Если видео недоступно, бот может предложить выбор записей с SoundCloud.

Для ссылок на отдельный трек Spotify (open.spotify.com/track/…) и Яндекс Музыки
(music.yandex.ru/album/…/track/… или /track/…) бот передаёт публичный идентификатор
в Songlink, затем ищет исполнителя и название на YouTube. В плеере и избранном
остаётся видео YouTube. Версия записи может отличаться. Альбомы и плейлисты
не поддерживаются.

## Установка на Ubuntu 24.04

Выполняйте от root на машине с git и python3-venv. Подготовьте /etc/ibio.env
с правами 600 и одной строкой `DISCORD_TOKEN=ваш_токен`. Не добавляйте его в Git.

```sh
useradd --system --home-dir /var/lib/ibio --shell /usr/sbin/nologin ibio
git clone https://github.com/Senor-Vostok/IBIO-refresh.git /opt/ibio
cd /opt/ibio
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest
install -m 644 ibio.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ibio
journalctl -u ibio -n 30
```

## Обновление

После отправки проверенного коммита в main выполните на сервере в /opt/ibio
`git pull --ff-only origin main`, сверьте `git rev-parse HEAD`, повторите установку
зависимостей, тесты, установку файла службы и daemon-reload, затем
`systemctl restart ibio`. Для переноса остановите службу и перенесите отдельно
/etc/ibio.env и /var/lib/ibio/favorites.db (владелец базы ibio).
