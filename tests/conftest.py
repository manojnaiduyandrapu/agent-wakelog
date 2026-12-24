import threading

import pytest

from agent_wakelog import collect
from agent_wakelog.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "wakelog.db")
    yield s
    s.close()


@pytest.fixture
def collector(store):
    """The real receiver on a free port. Gives its address."""
    server = collect.server(store, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
