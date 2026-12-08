# Размещение Caption Studio — 9 ноября 2026

Панель: https://panel.frienworld.space/server/9275048c

Сервер: Python 3.11.18, ghcr.io/parkervcp/yolks:python_3.11, порт 28516, 4 GiB RAM, CPU 400%, диск 50 GiB.

APP PY FILE: main.py. REQUIREMENTS FILE: bootstrap-requirements.txt. Установщик читает requirements.txt и размещает временные файлы в /home/container/.install-tmp, поскольку первая установка в стандартный /tmp завершилась с Errno 28. После переноса установка всех библиотек прошла.

Доступ по IP: http://135.125.188.210:28516

Проверки с внешнего компьютера: GET /api/health вернул {"ok":true,"ffmpeg":true,"ffprobe":true,"local":false}; главная страница без авторизации вернула 401. Вход admin; пароль создаётся на сервере в data/.access-password, не включён в архив и не выводится в журнал.

Реальный отчёт сервера data/installation-check.json прочитан в файловом менеджере:

```json
{
  "passed": true,
  "python": "3.11.18",
  "sample_project": "45ecbd829d5b4c15888f18a8f512b30e",
  "asr_words": 16,
  "preview_states": 16,
  "export": {"width":540,"height":960,"duration":19.267,"fps":30.0,"has_audio":true},
  "export_url":"/api/projects/45ecbd829d5b4c15888f18a8f512b30e/exports/export-ab4bba16.mp4"
}
```

До загрузки: 9 тестов субтитров и 4 теста защиты доступа прошли; разрешение зависимостей под Linux/Python 3.11 успешно. Локальный контейнер Docker не собирался: Docker Desktop daemon не был запущен. Основная проверка выполнена непосредственно на сервере.

Пользователь выбрал text-capcut.frienworld.space. На момент проверки имя отсутствует в DNS; HTTPS-прокси не настроен. В панели доступны подключение готового домена и автоматический сертификат, но нет создания DNS-поддомена FrienWorld. Требуется A-запись на 135.125.188.210, затем подключение домена к порту 28516.

Личные исходные проекты с компьютера не загружались; передан только синтетический тестовый ролик. Перед передачей собственных видео рекомендуется завершить HTTPS. Локальный исходный Windows-проект сохранён отдельно без изменений.
