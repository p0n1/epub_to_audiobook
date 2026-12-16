"""Run the production SPA with isolated storage and a paid WAV fake for Playwright."""

import socket
import sys
from pathlib import Path

import uvicorn

from audiobook_generator.server.app import create_app
from audiobook_generator.server.config import ServerConfig
from tests.audiobook_generator.server.test_jobs import Fake, synthetic


class PaidFake(Fake):
    def text_to_speech(self, text, path, tags):
        super().text_to_speech(text, path, tags)
        # Hold the staged WAV inside the provider until the UI cancels this job.
        gate = self.root / "block2"
        if tags.idx == 2 and gate.exists():
            gate.rename(self.root / "blocked2")
            if not self.config._cancel_event.wait(30):
                raise AssertionError("Expected cancellation during chapter 2")


class SmokeServer(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            print(f"http://127.0.0.1:{self.config.port}", flush=True)


def main(root: Path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        config = ServerConfig(
            host=host,
            port=port,
            output_root=root,
            data_dir=root / ".eta_server",
            auth_token=None,
            provider_factory_path="tests.e2e_server:PaidFake",
        )
        if not (config.static_dir / "index.html").is_file():
            raise RuntimeError("Build the SPA with npm --prefix frontend run build")
        (root / "sample.epub").write_bytes(synthetic())
        config.data_dir.mkdir(mode=0o700)
        (config.data_dir / "paid").touch()
        # Keep even a fast conversion active until Chromium connects to SSE.
        (config.data_dir / "hold").touch()
        server = SmokeServer(
            uvicorn.Config(
                create_app(config),
                host=host,
                port=port,
                access_log=False,
                timeout_graceful_shutdown=2,
            )
        )
        server.run(sockets=[sock])


if __name__ == "__main__":
    main(Path(sys.argv[1]))
