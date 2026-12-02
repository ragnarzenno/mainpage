# Viking portraits — контент-отдел

Лицо по фото-референсу + образ жёсткого викинга. Модель: FLUX.2 [klein] на Cloudflare Workers AI
(бесплатный лимит 10k neurons/день: ~7 картинок 1MP на 9b или ~300 картинок 512² на 4b).

## Файлы
- `viking_portrait.py` — генератор (multipart → `@cf/black-forest-labs/flux-2-klein-{9b,4b}`).
  Отправляет до 3 фото лица + референс стиля (`../../me.jpg`) как `input_image_0..3`, сжатые до <512px.
- `scenes.json` — сцены: jarl, raid, throne, fjord, berserker, odin.
- `fetch_avatars.py` — забирает публичные аватарки (og:image) из TG/VK/IG в `refs/`.
- `refs/`, `out/` — в .gitignore, репо публичный.

## Запуск
```bash
pip install pillow                     # единственная зависимость
export CF_ACCOUNT_ID=... CF_API_TOKEN=...
./fetch_avatars.py --tg ragnarzenno --vk <id> --ig <handle>
./viking_portrait.py --face refs/tg_ragnarzenno.jpg --scene jarl --count 3
./viking_portrait.py --face refs/a.jpg --face refs/b.jpg --scene raid --model 4b   # черновики
./viking_portrait.py --face refs/a.jpg --scene throne --dry-run                    # проверить промпт
```
Токен: Cloudflare → My Profile → API Tokens → шаблон «Workers AI» (Read + Edit).

## Качество
- Лучший результат — 2–3 чётких фото анфас/3-4 при дневном свете, ≥512px. Аватарки соцсетей мелкие.
- `--no-style` если стиль `me.jpg` перебивает лицо; разные `--seed` для вариантов.
