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

## Сходство лица: пайплайн v2 (`pipeline.py` + `faceutil.py`)
Генерация FLUX.2 сама по себе даёт ~0.2–0.45 по ArcFace. Пересадка настоящего лица поднимает до 0.80–0.84
(реальные фото человека между собой ~0.85–0.87).

1. Модели (ONNX, CPU, ~3 ГБ) с `huggingface.co/facefusion/models-3.x` в `models/` (или `$FACE_MODELS`):
   yunet_2023_mar, arcface_w600k_r50, hyperswap_1b_256 (models-3.3.0), inswapper_128, gpen_bfr_512, gfpgan_1.4,
   codeformer, bisenet_resnet_34. Зависимости: `onnxruntime opencv-python-headless numpy onnx pillow`.
2. `pipeline.py scan --media <фото+видео> --anchor <1-4 фото лица> --work W` — находит лицо во всех кадрах (ArcFace).
3. `pipeline.py pick --work W` — центроид личности, источник для свопа, 24 лучших референса + `refs_sheet.jpg`.
4. Базы: `viking_portrait.py --face W/refs/ref_XX.jpg ...` — брать лысые анфас-кадры с закрытым ртом;
   крупный план («face fills the upper third of the frame»). Фото с характерной позой протекают в композицию.
5. `pipeline.py compose --work W base1.png ...` — swap (inswapper→hyperswap, pixel boost 512, LAB-цветокор,
   маска BiSeNet) + GPEN 512, выбирает лучший вариант по ArcFace.

Ограничения: модерация Workers AI режет «blood», оружие, иногда шторм/море — менять сид/формулировку.
Лимит 10k neurons/сутки ≈ 7 картинок 9b 1MP; сброс 00:00 UTC.
