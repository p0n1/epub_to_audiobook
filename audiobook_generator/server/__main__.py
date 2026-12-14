import argparse

import uvicorn

from .app import create_app
from .config import ServerConfig


def main():
    defaults = ServerConfig()
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=defaults.host)
    parser.add_argument("--port", default=defaults.port, type=int)
    args = parser.parse_args()
    config = ServerConfig(**vars(args))
    uvicorn.run(
        create_app(config),
        host=config.host,
        port=config.port,
        access_log=False,
        proxy_headers=config.trust_proxy_headers,
        forwarded_allow_ips="127.0.0.1,::1",
        ws="none",
    )


if __name__ == "__main__":
    main()
