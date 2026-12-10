import logging
from threading import Lock
from time import monotonic, sleep

import docker

logger = logging.getLogger(__name__)


_client = None
_client_lock = Lock()

def get_docker_client():
    global _client
    with _client_lock:
        if _client is None:
            try:
                _client = docker.from_env()
            except Exception as e:
                raise RuntimeError(f"Failed to connect to Docker. Make sure it is installed and running: {e}") from e
        return _client

def get_container(name):
    """Return a running or stopped container with the exact name, if present."""
    containers = get_docker_client().containers.list(all=True, filters={"name": name})
    for container in containers:
        if container.name == name:
            return container

    logger.info(f"Container with {name} not found.")
    return None

def wait_until_initialised(container, log_keyword, time_out=30, cancel_event=None):
    deadline = monotonic() + time_out
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Conversion cancelled")
        log = container.logs(tail=50).decode(errors="replace")
        if log_keyword in log:
            return
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Docker container did not log {log_keyword!r} within {time_out} seconds")
        logger.info("Waiting for container to be ready...")
        interval = min(1, remaining)
        if cancel_event is None:
            sleep(interval)
        elif cancel_event.wait(interval):
            raise InterruptedError("Conversion cancelled")

def remove_container(container):
    if container:
        container.remove(force=True)

def get_container_env_value(container, env_var):
    env = container.attrs['Config'].get('Env')
    for var in env or ():
        if "=" in var:
            name, value = var.split("=", 1)
            if name == env_var:
                return value
    return None

def is_env_var_equal(container, env_var_name, expected_value):
    value = get_container_env_value(container, env_var_name)
    return value is not None and value == expected_value
