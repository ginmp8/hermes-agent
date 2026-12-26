from cli import HermesCLI
from hermes_cli.active_sessions import (
    active_session_registry_snapshot,
    try_acquire_active_session,
)
from hermes_cli.gateway_session_store import GatewaySessionStore
from gateway.run_busy import GatewayBusySessionMixin


def test_cli_claim_active_session_respects_global_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    cfg = {"max_concurrent_sessions": 1}
    held, message = try_acquire_active_session(
        session_id="held-session",
        surface="tui",
        config=cfg,
    )
    assert message is None
    assert held is not None

    cli = object.__new__(HermesCLI)
    cli.session_id = "new-cli-session"
    cli.config = cfg
    cli._active_session_lease = None
    printed: list[str] = []
    cli._console_print = lambda text: printed.append(text)

    try:
        assert cli._claim_active_session("cli") is False
        assert len(printed) == 1
        # Names the holding surface ("tui"), not the blocked one.
        assert "tui" in printed[0]

        held.release()

        assert cli._claim_active_session("cli") is True
        assert [entry["session_id"] for entry in active_session_registry_snapshot()] == [
            "new-cli-session"
        ]
    finally:
        held.release()
        cli._release_active_session()


def test_gateway_backed_cli_claim_owns_session_without_consuming_capacity(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    cfg = {"max_concurrent_sessions": 1}

    class Connection:
        final = False

    cli = object.__new__(HermesCLI)
    cli.session_id = "proxy-session"
    cli.config = cfg
    cli._active_session_lease = None
    cli._session_db = GatewaySessionStore(Connection())
    cli._console_print = lambda _text: None
    assert cli._claim_active_session("cli") is True
    assert active_session_registry_snapshot()[0]["capacity_active"] is False

    class Runner(GatewayBusySessionMixin):
        config = cfg

        @staticmethod
        def _is_session_running(_session_key):
            return False

        @staticmethod
        def _running_agent_count():
            return 0

    source = type("Source", (), {"platform": type("Platform", (), {"value": "local"})(),
                                 "chat_id": "", "user_id": ""})()
    backend, refusal = GatewayBusySessionMixin._claim_active_session_slot(
        Runner(), "backend-session", source,
    )
    assert refusal is None and backend is not None
    denied, refusal = GatewayBusySessionMixin._claim_active_session_slot(
        Runner(), "second-backend", source,
    )
    assert denied is None and refusal.reason == "MAX_CONCURRENT_SESSIONS"
    cli._release_active_session()
    assert active_session_registry_snapshot()[0]["session_id"] == "backend-session"
    backend.release()


def test_unavailable_gateway_store_does_not_get_ownership_only_claim(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    cfg = {"max_concurrent_sessions": 1}

    class Connection:
        final = True

    cli = object.__new__(HermesCLI)
    cli.session_id = "local-session"
    cli.config = cfg
    cli._active_session_lease = None
    cli._session_db = GatewaySessionStore(Connection())
    cli._console_print = lambda _text: None
    assert cli._claim_active_session("cli") is True
    assert active_session_registry_snapshot()[0]["capacity_active"] is True
    cli._release_active_session()


def test_gateway_coordination_exception_refuses_dispatch(monkeypatch):
    import hermes_cli.active_sessions as active_sessions

    def broken(**_kwargs):
        raise OSError('synthetic registry failure')

    monkeypatch.setattr(active_sessions, 'try_acquire_active_session', broken)

    class Runner:
        def _is_session_running(self, _key):
            return False

        def _active_session_limit_message(self, _key):
            return None

        config = {'max_concurrent_sessions': 1}

    lease, refusal = GatewayBusySessionMixin._claim_active_session_slot(Runner(), 'task', None)
    assert lease is None and refusal.reason == active_sessions.SESSION_COORDINATION_UNAVAILABLE
