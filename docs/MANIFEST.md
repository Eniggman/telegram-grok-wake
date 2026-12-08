# Содержимое пакета telegram-grok-wake v5.5.0

**Версия 5.5.0 (2026-12-08).** Публичная сборка без личных данных. Включает полный код моста v5.5.0: код Telegram Serverless (`serverless/`), скрипты на компьютере Grok Bot (`bin/`, `tgbridge/`) и тесты (`tests/`).

Главное в 5.x:
- **5.0.0 — самовосстановление после замены компьютера:** `bin/_selfheal.sh`, `bin/tg-selfheal`, `bin/tg-install --if-needed`, `tgbridge/selfheal.py`, описание в `docs/SELFHEAL.md`.
- **5.1.0 — фоновая задача вместо busy-wait:** `serverless/tgcloud/tasks/finish.js` (`tasks.enqueue` с задержкой), подбор «осиротевших» серий (`sweepStale`, `recover_bursts`).
- **5.5.0 — надёжность, безопасность и поведение плашки:** безопасный двухшаговый `/pro` (вкл. пересланные сообщения), режим плашки по умолчанию `keep` (остаётся `«🗨️ Думаю...»`, удаляется только стикер), учёт открытых серий в rate-limit, автоподбор потерянных альбомов (`orphanAlbums`), ограничение размера ответа для `cloud-outbox.jsonl`, блокировки `state.json`, безопасный HTTPS-клиент и валидация id в `bin/xai-usage`, экранирование в виджете погоды, проверка всех 4 Python-зависимостей в `bin/_selfheal.sh`.

Набор файлов, чтобы человек со своим Grok Bot повторил связку **Telegram → Telegram Serverless → рутина Grok Bot**.

Основной путь — папка `serverless/`. Секреты (токены, ключи, свои URL и id) в пакет не входят.

- Гайд: [../SKILL.md](../SKILL.md)
- Кратко о схеме: [../README.md](../README.md)
- Текст инструкции рутины: [ROUTINE_PROMPT.md](ROUTINE_PROMPT.md)

---

## Корень и папки

| Путь | Зачем |
|---|---|
| `README.md`, `SKILL.md` | Краткий обзор и пошаговый гайд по Telegram Serverless. |
| `.gitignore`, `LICENSE`, `NOTICE` | Игнор-лист, лицензии. |
| `requirements.in`, `requirements.txt`, `supervisord.conf` | Зависимости Python и конфиг супервизора на боксе. |
| `assets/` | `banner.png`, `grok-bot-appicon.png`, `telegram-logo.png`. |
| `docs/` | `MANIFEST.md`, `CHANGELOG.md`, `ROUTINE_PROMPT.md`, `SELFHEAL.md`, `WEATHER.md`, `USAGE_CARD.md`. |
| `examples/` | `env.example`, `xai-team-id.example` (шаблоны настроек без секретов). |
| `bin/` | Скрипты на компьютере Grok Bot: `tg-send`, `tg-health`, `tg-selfheal`, `tg-install`, `tg-weather-widget`, `xai-usage` и др. |
| `tgbridge/` | Python-код этих скриптов. |
| `tests/` | Тесты: Python (`python -m unittest discover -s tests`) и Node (`node --test tests/serverless/*.mjs`). |
| `widgets/preview.png` | Пример картинки-превью виджета погоды. |

---

## Папка `serverless/` — основной путь

Код v5.5.0 на Telegram Serverless. Секреты и свои user id в исходниках не зашиты: их записывают в базу проекта (`owner_id`, `allowed_ids`, `routine_url`, `routine_key`).

| Файл | Зачем |
|---|---|
| `tgcloud/handlers/message.js` | Вход: входящее сообщение. |
| `tgcloud/handlers/stopped_message_generation.js` | Вход: нажатие «Стоп» на черновике. |
| `tgcloud/lib/bridge.js` | Мост: проверка, дедуп, плашка «🗨️ Думаю...» + стикер, двухшаговый `/pro`, серии и альбомы, вызов рутины. |
| `tgcloud/lib/core.js` | Allowlist, сборка JSON, префикс `/pro`, нарезка длинного текста, маскирование URL. |
| `tgcloud/lib/store.js` | Конфиг, история, `seen` (дедуп `update_id`), пачки/альбомы, атомарный захват плейсхолдера и `/pro`, housekeeping. |
| `tgcloud/lib/pause.js` | Пауза между повторными попытками доставки (только на пути ошибки). |
| `tgcloud/lib/usage_card.js` | Карточка `/usage`. |
| `tgcloud/handlers/callback_query.js` | Нажатия кнопок (usage-карточка). |
| `tgcloud/tasks/finish.js` | v5.1+: фоновая задача, завершает альбомы и серии сообщений (`tasks.enqueue`). |
| `tgcloud/endpoints/box.js` | Канал с компьютера (`npx tgcloud run`): настройки, валидация, история, `placeholder_claim`/`release`, `usage_card`, `recover_bursts`. |
| `tgcloud/schema.js` | Таблицы базы (`messages`, `deliveries`, `kv`, `seen`, `topics`, `album_parts`, `burst_parts`, `stops`, `placeholders`). |
| `tgcloud.jsonc`, `package.json`, `package-lock.json` | Конфиг и CLI `@tgcloud/cli` `0.3.0`. |
| `AGENTS.md`, `docs/tgcloud-sdk.md` | Справка для агента и SDK. |
| `.gitignore` | Игнорирует `.tgcloud/` и `node_modules/`. |

---

## С чего начать

1. Прочитай `SKILL.md`.
2. Создай бота у @BotFather, включи Serverless, выложи `serverless/`.
3. Создай webhook-рутину в Grok Bot, запиши URL и ключ через `bin/tg-cloud setup` (или `config_set`).
4. Никакие токены в файлы пакета насовсем не вписывай.
