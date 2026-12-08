<p align="center">
  <img src="assets/banner.png" alt="Grok Bot и Telegram" width="100%">
</p>

# telegram-grok-wake

Личный мост **Telegram → Telegram Serverless → хук Grok Bot**.

Вы пишете своему Telegram-боту — код на **Telegram Serverless** принимает сообщение, проверяет доступ и будит webhook-рутину **Grok Bot**. Ответ возвращается в тот же чат и топик. Компьютер Grok Bot может засыпать между задачами: приём сообщений всегда работает на серверах Telegram.

## Как это работает

```text
Telegram
   │  webhook ведёт платформа Telegram Serverless
   ▼
serverless/ (на серверах Telegram)
   │  1. личка (chat.id == from.id) и allowlist (TG_OWNER_ID / allowed_ids)
   │  2. дедуп update_id, rate-limit, склейка альбомов и серий пересылок
   │  3. плашка «🗨️ Думаю...» (+ опционально стикер) и запись в память
   │  4. POST на webhook рутины (Authorization: Bearer <key>, до 4 попыток)
   ▼
Рутина Grok Bot (bin/ и tgbridge/)
   │  скачивает файлы (tg-fetch-attachments) и отвечает через tg-send
   ▼
Тот же чат в Telegram (плашка «🗨️ Думаю...» остаётся, стикер удаляется)
```

## Что умеет

* **Не теряет сообщения при сне бокса:** приём и очередь повторов работают в Serverless, застрявшие серии и альбомы подбираются автоматически, недоставленное можно дослать через `bin/tg-redeliver`.
* **Самовосстановление:** скрипты `bin/` сами проверяют зависимости и режим приёма при запуске и при необходимости чинят окружение (`bin/tg-selfheal`, [docs/SELFHEAL.md](docs/SELFHEAL.md)).
* **Умный вывод в Telegram:** короткие ответы — обычным сообщением, длинные отчёты с заголовками/таблицами — как Rich Message (до 32 768 символов) с фолбэком, плюс стриминг и файлы/фото.
* **Команды меню (`bin/tg-cloud commands`):**
  * `/new`, `/reset` — очистить историю текущего чата/топика.
  * `/pro` — режим оркестратора (работает и как `/pro задача`, и в 2 шага: `/pro`, затем текст или пересланное сообщение).
  * `/skills` — создать/обновить скилл из последнего разговора.
  * `/usage` — карточка лимитов Grok с кнопкой обновления и опциональным блоком API-расходов ([docs/USAGE_CARD.md](docs/USAGE_CARD.md)).
  * `/weather` — прогноз погоды ([docs/WEATHER.md](docs/WEATHER.md)).
* **Настройки по умолчанию:** включён стикер «думаю» (`VikostVSpack`, выключить — `TG_STICKER_PACK=off`), плашка «🗨️ Думаю...» сохраняется (`TG_PLACEHOLDER_MODE=keep`), город погоды — Киев, часовой пояс — UTC (`TG_TIMEZONE`).

## Быстрый старт

Подробная пошаговая настройка (в том числе руками самого Grok Bot) — в [SKILL.md](SKILL.md).

1. Создайте отдельного бота у [@BotFather](https://t.me/BotFather) (`/newbot`), сохраните `TG_BOT_TOKEN` и включите **Serverless** (получите `TGCLOUD_TOKEN`).
2. Задеплойте `serverless/` (Node.js 22+):
   ```bash
   cd serverless && npm ci && npx tgcloud login && npx tgcloud push
   ```
3. Создайте webhook-рутину в Grok Bot, вставьте инструкцию из [docs/ROUTINE_PROMPT.md](docs/ROUTINE_PROMPT.md) и сохраните `ROUTINE_URL` + ключ (`TGGROK_ROUTINE_KEY`).
4. На боксе установите зависимости и задайте конфиг (Python 3.11+):
   ```bash
   bin/tg-install
   cp examples/env.example ~/.config/tg-bridge/env
   # укажите TG_BOT_TOKEN, TG_OWNER_ID, ROUTINE_URL, TGCLOUD_TOKEN и TGGROK_ROUTINE_KEY
   ```
5. Синхронизируйте настройки и проверьте мост:
   ```bash
   bin/tg-cloud setup
   bin/tg-cloud commands
   bin/tg-health
   ```

## Основные команды

| Команда | Назначение |
| :--- | :--- |
| `bin/tg-send text\|rich\|stream\|photo\|file` | Отправка ответа в Telegram (первый вызов удаляет стикер) |
| `bin/tg-fetch-attachments --chat ID FILE_ID…` | Скачать вложения (до 20 МБ) |
| `bin/tg-health` | Проверка режима, ключей, вебхука и очередей |
| `bin/tg-cloud setup\|status\|deploy\|commands` | Управление настройками, деплоем и меню в Serverless |
| `bin/tg-redeliver [--send] [--drop ID]` | Доставка или сброс недоставленных сообщений |
| `bin/tg-mode [serverless\|polling]` | Просмотр или переключение режима приёма |
| `bin/tg-selfheal` | Проверка и восстановление зависимостей и режима |

## Безопасность

* Принимаются только личные чаты (`chat.id == from.id`) из allowlist (`TG_OWNER_ID` + опционально `TG_ALLOWED_USER_IDS`).
* Все команды кроме `/new` и `/reset` доступны только владельцу; команды внутри пересланных сообщений игнорируются.
* Секреты не хранятся в коде, передаются через переменные/файлы `0600` и маскируются в логах и ответах.

## Тесты и структура

```bash
.venv/bin/python -m unittest discover -s tests -t .   # Python-тесты
node --test tests/serverless/*.mjs                    # Node.js-тесты
```

Список всех файлов — в [docs/MANIFEST.md](docs/MANIFEST.md), история версий — в [docs/CHANGELOG.md](docs/CHANGELOG.md).
