# Задание для локального Claude Code (Windows, RTX 5060 Ti 16 GB)

Запуск: PowerShell →
```
mkdir D:\ai -Force; cd D:\ai
git clone -b ccr-322c144a-rhurcn https://github.com/ragnarzenno/mainpage.git
cd mainpage\content\viking
claude
```
и вставить текст ниже.

---
Сделай LoRA моего лица на FLUX.2 klein 4B и серию 4K-портретов «жёсткий викинг». Всё в этой папке (content/viking):
README.md, lora/README.md, lora/setup_windows.ps1, lora/train_klein4b_16gb.yaml, lora/gen_klein_lora.py, pipeline.py, faceutil.py.

1. Поставь ai-toolkit по lora/setup_windows.ps1 в D:\ai\ai-toolkit. Проверь torch.cuda на RTX 5060 Ti (нужен cu128+).
2. Датасет: папка D:\ai\photos (мои фото). Отбери 20–40 лучших (лицо крупно, резко, разный свет/ракурс,
   без фильтров), кропы с головой и плечами ≥1024 px в D:\ai\ai-toolkit\datasets\rgnrr, подписи
   "a photo of rgnrr man, <что на фото>". Покажи мне сетку отобранного.
3. Сверь ключи train_klein4b_16gb.yaml с config/examples ai-toolkit для FLUX.2 klein, поправь, запусти обучение.
   При OOM: resolution [512], rank 16. Выбери лучший чекпойнт по сэмплам (обычно 1000–1750 шагов).
4. Генерация: lora/gen_klein_lora.py по всем сценам, 4 сида. Отбери лучшие по сходству и качеству.
5. 4K: модели FaceFusion с huggingface.co/facefusion (см. README.md раздел v3) в D:\ai\models,
   `pipeline.py finish <лучшие> --out %USERPROFILE%\Desktop\viking4k` (FACE_MODELS=D:\ai\models).
6. Проверь каждый 4K-кадр кропом лица (швы, мыло, сходство), плохие переделай. Итог — на рабочий стол.
