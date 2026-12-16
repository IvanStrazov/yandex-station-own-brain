# Рут Станции Лайт 2-го поколения (Plum, YNDX-00028) — метод retail CA

> ⚠️ **Это не часть нашего проекта, а предусловие к нему.** Сам рут описывает
> сообщество (ссылки в конце). Этот файл — краткая практическая выжимка метода,
> которым удалось получить root **конкретно на Станции Лайт 2-го поколения без
> часов** (YNDX-00028, кодовое имя `plum`, SoC Amlogic A113X). На других моделях
> и прошивках порядок другой — ищите гайд под свою модель.
>
> Ошибка в номере раздела или в подменённом CA-бандле **превращает колонку в
> кирпич без описанного способа восстановления.** Делайте только если понимаете
> каждый шаг и готовы к риску. Всё — на свой страх и риск.

## Почему именно этот метод

На сборках Plum **после гейта осени 2026** классический DNS-метод рута закрыт.
Рабочим остаётся **патч retail CA-бандла в factory mode** (прошивка остаётся
своей, версия не меняется — меняется только trust store). Источник метода —
[HackAlice](https://hackalice.me/start/retail-ca/).

Идея: в factory mode колонка доверяет кастомному CA. Поднимаем локальный стенд
(подменный сервер активации + DNS), колонка ходит на него, через ADB монтируем
system-раздел и подменяем файл CA-сертификатов на бандл, которому доверяет наш
стенд. После этого remoteActivation открывает root-ADB, и дальше закрепляемся.

## Что понадобится

- **ПК в одной сети с колонкой** (проводной роутер, доступ к DHCP-настройкам).
- **ADB** (platform-tools).
- **Стенд eQuasar** — подменный сервер активации.
  [git.gay/iwakura/eQuasar](https://git.gay/iwakura/eQuasar) (nginx через
  docker-compose; если Docker нет — ставится как простой HTTPS-прокси на том же
  сертификате, см. ниже).
- **Локальный DNS** (dnsmasq или свой резолвер) — eQuasar его не включает.
- **retail CA-бандл** `retail-ca-certificates-with-aaa.pem`
  (123 сертификата, sha256 `5b62f4434ecee31e1e0dfbd57a50fce15be54c4fdfc0f4ccc4a140f0c88f68db`)
  из [Marker284/yandex-station-binaries](https://github.com/Marker284/yandex-station-binaries).
- **dropbear + dropbearkey** оттуда же: для Plum — ELF 32-bit ARM, **hard-float
  (armhf)**, статические (тот же SoC, что у Лайта 1).
- **yandex-noupdate.sh** из
  [Marker284/yandex-station-extended](https://github.com/Marker284/yandex-station-extended)
  `contrib/` — отключение OTA после рута.

## Стенд: eQuasar + DNS

eQuasar должен отвечать:

- `GET /get_sync_info` → `adbd.remoteActivation: true`, `network: true`;
- `GET /check_updates` → `{"hasUpdate": false}`;
- `GET /generate_204` → `204`;
- всё остальное — прокси в настоящий Яндекс (апстрим резолвить через публичный
  DNS, напр. `77.88.8.8`, чтобы не было петли через свой же подменный DNS).

DNS заворачивает:

```
quasar.yandex.net, quasar.yandex.ru, scbh.yandex.net  -> <IP стенда>
strm.yandex.ru, rpc.alice.yandex.net, uniproxy.alice.yandex.net,
  alice.yandex.net, alice-ats.yandex.net, alice-ats-test.yandex.net  -> 127.0.0.1
AAAA для всех подменённых имён  -> NODATA   (иначе станция уйдёт в настоящий IPv6)
```

Прописать этот DNS в DHCP роутера (оба поля). **Исходные значения запишите —
в конце вернёте.**

Грабли стенда:
- если на ПК активен VPN с перехватом :53 (AdGuard, TUN) — DNS на ПК работать
  не будет; поднимайте DNS на отдельной машине/VPS и пускайте по source-IP;
- eQuasar/HTTPS биндить строго на LAN-IP, не на `0.0.0.0`;
- `/register` у eQuasar должен проксироваться с правильным SNI (`server_hostname`
  апстрима), иначе активация падает.

Проверка стенда до включения колонки:

```bash
curl -sk --resolve quasar.yandex.net:443:<IP> https://quasar.yandex.net/get_sync_info
curl -sk --resolve quasar.yandex.net:443:<IP> https://quasar.yandex.net/check_updates
```

## Порядок рута

1. **Стенд поднят и проверен** (эндпоинты + DNS в DHCP). Колонку пока не
   включаем.
2. **Factory mode:** выключить питание → зажать кнопку **отключения микрофона**
   (не паузу!) → не отпуская, подать питание, держать ~15–20 с. По подсветке
   режим **не виден** — проверять по логу стенда / по `adb`.
3. В «Доме с Алисой» подключить к сети с нашим DNS. Ошибка приложения — норм,
   если в логе eQuasar видны запросы колонки.
4. `adb connect <IP колонки>:5555` → `adb shell id` → ждём `uid=0`.
5. `adb push retail-ca-certificates-with-aaa.pem /data/local/tmp/retail-ca.crt`.
6. **Разметка (для Plum):** `cat /proc/mtd`. У Plum:
   - `mtd3` = `system` (UBI, том `rootfs`);
   - `mtd5` = `bkupgrade` — **не трогать** (резервная прошивка);
   - `mtd6` = `recovery`.
   ```sh
   ubiattach /dev/ubi_ctrl -m 3
   mount -t ubifs -o rw ubi0:rootfs /tmp/retail
   ```
7. Цель — `/tmp/retail/system/vendor/quasar/ca-certificates.crt`. Сделать бэкап
   `.orig`, заменить на наш бандл, `chmod 0644`, `chown 0:0`, `sync`.
   **Проверить:** 123 сертификата и sha256 = `5b62f443…68db`.
   **Хеш не совпал → НЕ перезагружать.**
8. Нормальная загрузка: `fw_setenv upgrade_step 1`; `fw_setenv boot_to_recovery 0`.
   Размонтировать, `adb reboot`.

## Закрепление (пока стенд ещё поднят)

- **Сетевой ADB после ребута** — маркеры в **`/data`** (не в `/data/quasar/`!),
  имена с подчёркиваниями:
  ```sh
  touch /data/quasar_activate_adb_quasmodrom /data/quasar_activate_network_adb
  chattr +i /data/quasar_activate_adb_quasmodrom /data/quasar_activate_network_adb
  ```
  (вики даёт другой путь — у Plum верный именно этот).
- **SSH (dropbear) на :2222, по ключу:**
  - положить `dropbear`/`dropbearkey` в персистентный `/data/opt/`;
  - сгенерировать host-key, положить свой публичный ключ в `authorized_keys`;
  - автозапуск скриптом в `/etc/init.d/` (напр. `S99zdropbear`), флаги `-s -g`
    (запрет пароля, только ключ);
  - флаг `-B` (пустой пароль) — **только** на время первичной настройки ключа,
    потом убрать;
  - **порты 2222/5555 наружу не выставлять.**
- **OTA off:** `sh yandex-noupdate.sh` (убирает `updatesd`, глушит applier,
  подменяет ota-key). Оригиналы бэкапит — заберите `adb pull`. Для Plum скрипт
  официально не заявлен — проверьте, что после ребута `maind --updatesd` не
  стартует. Откат: `sh yandex-noupdate.sh restore`.

## Финал

Проверить, что всё переживает чистый ребут: root-ADB поднимается по маркерам,
sha256 CA совпадает, SSH по ключу работает, updatesd не стартует. **Только
после этого** вернуть DNS роутера в исходные значения и погасить стенд.

Дальше — ставить [Quasar Bridge](https://github.com/skrashevich/quasar-bridge)
и наш сервер-«мозг» (см. [server/README.md](../server/README.md),
[bridge/README.md](../bridge/README.md)).

## Чего делать нельзя

- `dd`, `ubiformat`, `erase`, запись всего MTD — способа восстановления кирпича
  для Plum публично нет.
- Трогать `bkupgrade` (`mtd5`).
- Угадывать номер раздела `system` — сверяйте по `/proc/mtd`.
- Перезагружаться, если sha256 CA после замены не совпал.

## Источники

- [HackAlice — retail CA](https://hackalice.me/start/retail-ca/),
  [root](https://hackalice.me/start/root/), [ssh](https://hackalice.me/start/ssh/)
- [Marker284/yandex-station-binaries](https://github.com/Marker284/yandex-station-binaries)
  (CA-бандл, dropbear)
- [Marker284/yandex-station-extended](https://github.com/Marker284/yandex-station-extended)
  (`yandex-noupdate.sh`)
- [git.gay/iwakura/eQuasar](https://git.gay/iwakura/eQuasar) (стенд активации)
- [ветка «Взлом Яндекс станции» на 4PDA](https://4pda.to/forum/index.php?showtopic=1128279)
