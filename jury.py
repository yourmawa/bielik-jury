import json
import os
import shutil
import subprocess
import time
from urllib.error import URLError
from urllib.request import urlopen

from server import Handler, ThreadingHTTPServer, ollama_models

def start():
    if not any("bielik" in name.lower() for name in ollama_models()):
        raise RuntimeError("Uruchom lokalny model Bielik w Ollama.")
    if not shutil.which("ngrok"):
        raise RuntimeError("Сначала установи ngrok и подключи бесплатный аккаунт по инструкции в README.")
    # Refuse an existing inspection API so a different tunnel cannot be selected.
    try:
        with urlopen("http://127.0.0.1:4040/api/tunnels", timeout=1):
            raise RuntimeError("Закрой предыдущий ngrok и повтори запуск.")
    except URLError:
        pass
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as app:
        origin = "http://127.0.0.1:" + str(app.server_port)
        tunnel = subprocess.Popen(["ngrok","http",origin,"--inspect=false","--log=stderr"])
        try:
            for _ in range(90):
                if tunnel.poll() is not None:
                    raise RuntimeError("ngrok завершился. Проверь подключение аккаунта.")
                try:
                    with urlopen("http://127.0.0.1:4040/api/tunnels", timeout=1) as r:
                        entries = json.load(r)["tunnels"]
                    for entry in entries:
                        url = entry["public_url"]
                        if url.startswith("https://") and entry["config"]["addr"].rstrip("/") == origin:
                            os.environ["PUBLIC_ORIGIN"] = url
                            print("\nССЫЛКА ДЛЯ ЖЮРИ  " + url + "\nДля остановки нажми Ctrl+C.", flush=True)
                            app.serve_forever()
                            return
                except URLError:
                    pass
                time.sleep(.5)
            raise RuntimeError("Не удалось получить HTTPS-ссылку от ngrok.")
        finally:
            tunnel.terminate()
            tunnel.wait()

if __name__ == "__main__":
    try:
        start()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        raise SystemExit(str(error))
