"""Запуск JanAna CRM как программы на компьютере.

1. Обновляет базу (миграции) и делает бэкап.
2. Поднимает локальный сервер на 127.0.0.1 (только этот компьютер).
3. Открывает окно программы (pywebview / Edge WebView2).
   Если окно открыть нельзя — открывает браузер и маленькое окно «Закрыть программу».
4. При закрытии делает ещё один бэкап и останавливает сервер.

Параметры:
  --server   только сервер, без окна (для проверки и для работы по сети)
  --lan      слушать всю локальную сеть (0.0.0.0), а не только этот компьютер
  --port N   порт (по умолчанию 8765)
"""
import argparse
import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

APP_TITLE = "JanAna CRM"


def _setup_logging():
    from django.conf import settings

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(settings.DATA_DIR / "janana.log", encoding="utf-8"),
                  logging.StreamHandler(sys.stderr) if sys.stderr else logging.NullHandler()],
    )


def _port_free(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _already_running(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/login/", timeout=1) as r:
            return b"JanAna" in r.read()
    except Exception:
        return False


def _wait_until_up(port, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/login/", timeout=1)
            return True
        except Exception:
            time.sleep(0.2)
    return False


def prepare():
    """Миграции и бэкап при запуске."""
    import django
    from django.core.management import call_command

    django.setup()
    _setup_logging()
    log = logging.getLogger("janana")
    from django.conf import settings

    db_exists = settings.DATABASES["default"]["NAME"].exists()
    if db_exists:
        from clinic.backup import make_backup

        try:
            make_backup("start")
        except Exception:
            log.exception("Бэкап при запуске не удался")
    call_command("migrate", interactive=False, verbosity=0)
    log.info("База готова: %s", settings.DATABASES["default"]["NAME"])
    return log


def start_server(host, port):
    from waitress import create_server

    from config.wsgi import application

    server = create_server(application, host=host, port=port, threads=6)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server


def on_exit(server, log):
    from clinic.backup import make_backup

    try:
        make_backup("close")
        log.info("Бэкап при закрытии сделан")
    except Exception:
        log.exception("Бэкап при закрытии не удался")
    try:
        server.close()
    except Exception:
        pass


def unblock_own_files():
    """Снять с файлов программы метку «скачано из интернета» (как «Разблокировать» в свойствах файла).

    Windows ставит её на всё, что распаковано из скачанного zip. .NET отказывается
    грузить такие DLL (pythonnet), окно WebView2 не открывается — программа уходит в браузер.
    Трогаем только папку самой программы и только DLL/PYD/EXE.
    """
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return 0
    from pathlib import Path

    roots = {Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)), Path(sys.executable).parent}
    removed = 0
    for root in roots:
        for path in root.rglob("*"):
            if path.suffix.lower() not in (".dll", ".pyd", ".exe"):
                continue
            try:
                os.remove(str(path) + ":Zone.Identifier")
                removed += 1
            except OSError:  # метки нет или нет прав (Program Files) — ничего страшного
                pass
    if removed:
        logging.getLogger("janana").info("Снята метка «из интернета» с файлов программы: %s", removed)
    return removed


def open_window(url):
    """Окно программы. Возвращает False, если окно открыть не удалось."""
    unblock_own_files()
    try:
        import webview
    except Exception:
        return False
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True  # выгрузка отчётов в Excel
    except Exception:
        pass
    try:
        from django.conf import settings

        icon = settings.BASE_DIR / "clinic" / "static" / "clinic" / "icon.ico"
        webview.create_window(APP_TITLE, url, width=1440, height=900, min_size=(1100, 700),
                              text_select=True)
        kwargs = {"private_mode": True}
        if sys.platform == "win32":
            kwargs["gui"] = "edgechromium"
            if icon.exists():
                kwargs["icon"] = str(icon)
        try:
            webview.start(**kwargs)
        except TypeError:  # старый pywebview без параметра icon
            kwargs.pop("icon", None)
            webview.start(**kwargs)
        return True
    except Exception:
        logging.getLogger("janana").exception("Окно не открылось, работаю через браузер")
        return False


def browser_fallback(url):
    """Открыть браузер и показать маленькое окно, которое держит программу запущенной."""
    webbrowser.open(url)
    try:
        import tkinter as tk

        root = tk.Tk()
        root.title(APP_TITLE)
        root.geometry("360x140")
        tk.Label(root, text="JanAna CRM работает.\nОна открыта в браузере:\n" + url,
                 justify="center", pady=12).pack()
        tk.Button(root, text="Открыть ещё раз", command=lambda: webbrowser.open(url)).pack(side="left", padx=20)
        tk.Button(root, text="Закрыть программу", command=root.destroy).pack(side="right", padx=20)
        root.mainloop()
    except Exception:
        print(f"JanAna CRM работает: {url}\nЧтобы закрыть, нажмите Ctrl+C.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


def main():
    # Консоль Windows может быть в cp1252/cp866 — русский текст в print() ронял --server.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument("--server", action="store_true", help="только сервер, без окна")
    parser.add_argument("--lan", action="store_true", help="доступ из локальной сети")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    url = f"http://127.0.0.1:{args.port}/"
    if not args.server and _already_running(args.port):
        # Программа уже открыта — просто показываем ещё одно окно.
        if not open_window(url):
            webbrowser.open(url)
        return

    if args.lan:
        # Без HTTPS пароли и данные пациентов шли бы по Wi-Fi открытым текстом,
        # а ALLOWED_HOSTS="*" снимает защиту от DNS-rebinding. Включим вместе с HTTPS.
        print("Сетевой режим (--lan) отключён до появления HTTPS: данные пациентов нельзя "
              "передавать по сети открытым текстом.")
        sys.exit(2)
    host = "127.0.0.1"
    if not _port_free(host, args.port):
        print(f"Порт {args.port} занят другой программой. Запустите с --port 8766.")
        sys.exit(1)

    log = prepare()
    server = start_server(host, args.port)
    if not _wait_until_up(args.port):
        log.error("Сервер не запустился")
        sys.exit(1)
    log.info("JanAna CRM запущена: %s", url)

    try:
        if args.server:
            import signal

            def _stop(*_):
                raise KeyboardInterrupt

            signal.signal(signal.SIGTERM, _stop)
            print(f"Сервер работает: {url} (Ctrl+C — остановить)")
            while True:
                time.sleep(1)
        elif not open_window(url):
            browser_fallback(url)
    except KeyboardInterrupt:
        pass
    finally:
        on_exit(server, log)


if __name__ == "__main__":
    main()
