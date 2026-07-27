from pathlib import Path

from app.diagnostics import DiagnosticsStore


def test_diagnostics_records_session_and_redacted_response(tmp_path: Path):
    store = DiagnosticsStore(tmp_path)
    store.start_session("session-1", "192.168.1.20", "test-client")
    store.record_utterance("session-1", 32000, 456)
    store.finish_session("session-1")

    overview = store.overview()
    assert overview["total_sessions"] == 1
    assert overview["active_sessions"] == 0
    assert overview["total_utterances"] == 1
    assert overview["total_audio_bytes"] == 32000

    session = store.sessions()[0]
    assert session["last_latency_ms"] == 456
    assert session["source"] == "esp"
    assert session["message_count"] == 0
    response = next(event for event in store.events() if event["category"] == "response")
    assert response["details"] == {"audio_bytes": 32000, "latency_ms": 456}
    store.close()


def test_diagnostics_persists_esp_and_simulator_conversations(tmp_path: Path):
    store = DiagnosticsStore(tmp_path)
    store.start_session("esp-1", source="esp", display_name="BOX-3 客厅")
    store.record_message(
        "esp-1",
        "user",
        "打开客厅灯",
        metadata={"input": "voice"},
    )
    store.record_message("esp-1", "assistant", "已经为你打开客厅灯。")
    store.start_session(
        "sim-1",
        source="admin_simulator",
        display_name="后台调试",
    )
    store.record_message("sim-1", "user", "现在几点？")

    sessions = store.sessions()
    assert sessions[0]["id"] == "sim-1"
    assert sessions[0]["source"] == "admin_simulator"
    assert sessions[1]["message_count"] == 2
    assert sessions[1]["last_message"] == "已经为你打开客厅灯。"
    messages = store.messages("esp-1")
    assert [item["role"] for item in messages] == ["user", "assistant"]
    assert messages[0]["metadata"] == {"input": "voice"}
    assert store.session("esp-1")["display_name"] == "BOX-3 客厅"

    store.close()


def test_diagnostics_filters_errors(tmp_path: Path):
    store = DiagnosticsStore(tmp_path)
    store.start_session("session-2")
    store.record_error("session-2", "provider timeout")
    errors = store.events(level="error")
    assert len(errors) == 1
    assert errors[0]["message"] == "provider timeout"
    assert store.overview()["total_errors"] == 1
    store.close()
