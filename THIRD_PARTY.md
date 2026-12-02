# Сторонние компоненты

Эти компоненты входят в исходный код или в готовые сборки dno-tool и распространяются на условиях своих лицензий. Лицензия dno-tool (файл LICENSE) на них не распространяется и не ограничивает прав, которые дают их лицензии.

## Программа

| Компонент | Лицензия |
|---|---|
| Python | PSF License |
| PySide6 и Qt 6 | LGPL-3.0 |
| pyqtgraph | MIT |
| Paramiko | LGPL-2.1 |
| PyAV | BSD-3-Clause |
| FFmpeg (внутри колеса PyAV и плагина Qt Multimedia) | LGPL-2.1+ (состав зависит от сборки) |
| Requests | Apache-2.0 |
| urllib3 | MIT |
| certifi | MPL-2.0 |
| icmplib | LGPL-3.0 |
| FastAPI | MIT |
| Pydantic | MIT |
| Uvicorn | BSD-3-Clause |
| python-multipart | Apache-2.0 |
| cryptography | Apache-2.0 или BSD-3-Clause |
| psutil | BSD-3-Clause |
| PyYAML | MIT |
| Pygments | BSD-2-Clause |
| ldap3 | LGPL-3.0 |
| Загрузчик PyInstaller | GPL-2.0 с исключением для собранных программ |
| Музыка «Vibes from past», автор flz (`assets/music/about.xm`) | условия автора |

## Веб-интерфейс

| Компонент | Лицензия | Где |
|---|---|---|
| noVNC (изменённая сборка) | MPL-2.0 | `src/web/static/lib/novnc.bundle.min.js` |
| xterm.js и addon-fit | MIT | `src/web/static/lib` |

## Устанавливается на хосты

| Компонент | Лицензия | Где |
|---|---|---|
| kmsvnc (форк), libvncserver | GPL-3.0, GPL-2.0+ | `assets/remote/kmsvnc-*.rpm` |

Исходный код kmsvnc и патч libvncserver предоставляются по запросу через https://github.com/xp9k.
