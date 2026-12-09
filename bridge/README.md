# Мост: патчи к Quasar Bridge

Здесь — наши изменения к [Quasar Bridge](https://github.com/skrashevich/quasar-bridge)
**v0.7.6**, которые:

1. **Озвучивают llm-ответы вашим голосом** (TTS с вашего сервера, `/tts`) вместо
   голоса Алисы. При любой ошибке/таймауте синтеза — автоматический откат на
   штатный голос Алисы (колонка никогда не молчит).
2. **Проговаривают случайную фразу вашим голосом перед запуском музыки** вместо
   штатного «Включаю» (сам запуск музыки отдаётся Алисе как обычно).
3. Содержат пример конфигурации **роутинга** (что отдать Алисе, что — вашему LLM).

> Проект основан на Quasar Bridge (лицензия **Apache-2.0**). Файлы в `patches/` —
> это diff'ы наших изменений к исходникам v0.7.6; `fish.go` — наш новый файл.
> Исходники моста мы не распространяем: их нужно взять из upstream (см. ниже).

## Состав

```
fish.go                  — НОВЫЙ файл: синтез llm-ответов через /tts + фраза перед музыкой
patches/native.go.patch  — врезка synthesizeFish в reply() + перехват музыкального ответа
patches/progress.go.patch— Fish и на отложенном (>10с) пути ответа
patches/main.go.patch    — проброс настроек Fish из окружения в сессию
config.example.json      — пример routing (правила: что Алисе, что LLM)
runtime.env.example      — как навести колонку на ваш сервер и включить свой голос
```

## Что меняют патчи (суть)

- `native.go`: для ответов с `route=="llm"` вместо штатного `synthesize()` (→ Яндекс)
  вызывается `synthesizeFish()` (из `fish.go`) — тянет Ogg/Opus с вашего `/tts` и
  эмитит его в колонку как `TtsSpeak` + бинарные кадры. Плюс: при музыкальном
  ответе Яндекса (директива `audio_play`) глушится штатный TTS-поток «Включаю» и
  подставляется фраза вашим голосом; `audio_play` не трогается.
- `progress.go`: тот же Fish-путь для «отложенных» ответов (когда генерация дольше
  `local_progress.after_ms`).
- `main.go`: чтение `QUASAR_FISH_TTS` и проброс URL (`<llm_base_url>/tts`) и ключа
  (`QUASAR_LLM_API_KEY`) в сессию моста.

Контракт `/tts` на вашем сервере: принимает `{"text": "..."}`, отдаёт поток
**Ogg/Opus 48 кГц моно**; при ошибке — не-200 (тогда мост озвучит голосом Алисы).

## Сборка (кросс-компиляция под ARM64)

Нужен Go **1.27.3** и машина с интернетом (удобно — тот же сервер).

```bash
# 1. Взять исходники v0.7.6 с vendor/ из релиза upstream и распаковать.
#    (архив релиза quasar-bridge v0.7.6; модуль go.mod = "quasarbridge")
cd quasar-bridge-source

# 2. Положить наш новый файл и наложить патчи:
cp /path/to/this/repo/bridge/fish.go internal/bridge/fish.go
git apply /path/to/this/repo/bridge/patches/*.patch
#   (без git: patch -p1 < .../native.go.patch  и т.д.)

# 3. Собрать под колонку (Amlogic A113X = arm64):
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -mod=vendor -trimpath \
  -ldflags '-s -w -X quasarbridge/internal/update.Version=v0.7.6' \
  -o quasar-bridge ./cmd/quasar-bridge

# 4. (опционально) сжать UPX, чтобы влезть по размеру:
upx --best --lzma quasar-bridge
```

Если пользуетесь AirPlay-сборкой — примените `station-pcm-package -arch arm64`
как в upstream перед UPX.

## Установка на колонку

Бинарь кладётся вместо штатного `quasar-bridge` в `/data/opt/quasar-bridge/app/bin/`.
**Обязательно сделайте бэкап** текущего бинаря перед заменой — для отката.

```bash
# на колонке (dropbear часто без sftp — заливайте через `cat >`):
cp /data/opt/quasar-bridge/app/bin/quasar-bridge \
   /data/opt/quasar-bridge/app/bin/quasar-bridge.bak
# ...залить новый, затем:
sh /data/opt/quasar-bridge/app/control.sh restart
sh /data/opt/quasar-bridge/app/control.sh status
```

Откат — вернуть бэкап и `control.sh restart`.

## Включение

1. `runtime.env` — см. [runtime.env.example](runtime.env.example):
   навести на ваш сервер + `QUASAR_FISH_TTS=1`.
2. `config.json` — роутинг: см. [config.example.json](config.example.json)
   (`default_route: "llm"`, правила `yandex` для команд, музыки, громкости и т.п.).

## Лицензия

`fish.go` и патчи — часть этого репозитория (MIT). Они являются производной
работой от Quasar Bridge (Apache-2.0); собранный бинарь включает код upstream и
распространяется на условиях его лицензии. Указывайте авторство Quasar Bridge.
