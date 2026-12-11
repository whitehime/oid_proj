"""Uruchomienie aplikacji: python start.py  (ustawienia w config.toml)."""
import logging

import uvicorn

from app.config import load_config

if __name__ == "__main__":
    cfg = load_config()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if cfg.host not in ("127.0.0.1", "localhost") and not cfg.ssl_certfile:
        logging.warning("UWAGA: aplikacja dostepna w sieci bez HTTPS - hasla ida otwartym tekstem! "
                        "Ustaw ssl_certfile/ssl_keyfile w config.toml.")
    uvicorn.run("app.main:app", host=cfg.host, port=cfg.port, workers=1,
                ssl_certfile=cfg.ssl_certfile or None, ssl_keyfile=cfg.ssl_keyfile or None,
                server_header=False, proxy_headers=False, access_log=False)
