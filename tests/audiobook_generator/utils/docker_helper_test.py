import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from audiobook_generator.utils import docker_helper


class TestDockerHelper(unittest.TestCase):
    def test_client_connection_error_is_recoverable(self):
        failure = OSError("Docker socket unavailable")
        client = object()
        with (
            patch.object(docker_helper, "_client", None),
            patch.object(docker_helper.docker, "from_env", side_effect=[failure, client]) as from_env,
        ):
            with self.assertRaisesRegex(RuntimeError, "Failed to connect to Docker") as error:
                docker_helper.get_docker_client()
            self.assertIs(error.exception.__cause__, failure)
            self.assertIs(docker_helper.get_docker_client(), client)
            self.assertIs(docker_helper.get_docker_client(), client)
        self.assertEqual(from_env.call_count, 2)

    def test_client_is_initialized_once_when_workers_start_together(self):
        initializing = Event()
        release = Event()
        second_call = Event()
        client = object()

        def connect():
            if initializing.is_set():
                second_call.set()
            initializing.set()
            self.assertTrue(release.wait(5))
            return client

        with (
            patch.object(docker_helper, "_client", None),
            patch.object(docker_helper.docker, "from_env", side_effect=connect) as from_env,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(docker_helper.get_docker_client)
            try:
                self.assertTrue(initializing.wait(5))
                second = pool.submit(docker_helper.get_docker_client)
                self.assertFalse(second_call.wait(0.15))
            finally:
                release.set()
            self.assertIs(first.result(timeout=5), client)
            self.assertIs(second.result(timeout=5), client)
        from_env.assert_called_once()

    def test_readiness_matches_keyword_before_last_log_line(self):
        container = Mock()
        container.logs.return_value = b"loading\ndone.\nnext message\n"
        docker_helper.wait_until_initialised(container, "done.")
        container.logs.assert_called_once_with(tail=50)

    def test_readiness_raises_on_timeout(self):
        container = Mock()
        container.logs.return_value = b"loading"
        with (
            patch.object(docker_helper, "monotonic", side_effect=[0, 0, 1]),
            patch.object(docker_helper, "sleep") as sleep,
            self.assertRaisesRegex(TimeoutError, "did not log 'done.'"),
        ):
            docker_helper.wait_until_initialised(container, "done.", time_out=1)
        sleep.assert_called_once_with(1)
        self.assertEqual(container.logs.call_count, 2)

    def test_readiness_wait_is_interruptible(self):
        container = Mock()
        container.logs.return_value = b"loading"
        cancel = Mock(spec=Event)
        cancel.is_set.return_value = False
        cancel.wait.return_value = True
        with (
            patch.object(docker_helper, "sleep") as sleep,
            self.assertRaisesRegex(InterruptedError, "Conversion cancelled"),
        ):
            docker_helper.wait_until_initialised(container, "done.", cancel_event=cancel)
        cancel.wait.assert_called_once_with(1)
        container.logs.assert_called_once()
        sleep.assert_not_called()

    def test_environment_values_keep_equals_and_support_missing_lists(self):
        container = SimpleNamespace(attrs={"Config": {"Env": ["INVALID", "TOKEN=part=other", "EMPTY="]}})
        self.assertEqual(docker_helper.get_container_env_value(container, "TOKEN"), "part=other")
        self.assertTrue(docker_helper.is_env_var_equal(container, "TOKEN", "part=other"))
        self.assertFalse(docker_helper.is_env_var_equal(container, "TOKEN", "part"))
        self.assertTrue(docker_helper.is_env_var_equal(container, "EMPTY", ""))
        self.assertIsNone(docker_helper.get_container_env_value(container, "INVALID"))
        container.attrs["Config"]["Env"] = None
        self.assertIsNone(docker_helper.get_container_env_value(container, "TOKEN"))
        self.assertFalse(docker_helper.is_env_var_equal(container, "TOKEN", "part=other"))
