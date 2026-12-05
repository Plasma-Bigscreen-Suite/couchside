"""The app's recent log lines, kept in memory for the Logs screen."""

import logging

from couchside.core.logbuffer import RingHandler


def test_keeps_the_last_lines_formatted():
    handler = RingHandler(maxlen=3)
    log = logging.getLogger("test.logbuffer")
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        for i in range(5):
            log.info("line %d", i)
        log.warning("careful")
    finally:
        log.removeHandler(handler)
    lines = handler.lines()
    assert len(lines) == 3
    assert lines[-1].endswith("WARNING test.logbuffer: careful")
    assert "line 4" in lines[-2] and "line 0" not in "\n".join(lines)


def test_a_line_that_cannot_be_formatted_is_reported_not_raised(capsys):
    handler = RingHandler()
    log = logging.getLogger("test.logbuffer.bad")
    log.addHandler(handler)
    log.propagate = False
    try:
        log.warning("%d songs", "many")          # the wrong kind of argument
        log.warning("fine")
    finally:
        log.removeHandler(handler)
    assert [line.split(": ", 1)[1] for line in handler.lines()] == ["fine"]
    assert "Logging error" in capsys.readouterr().err


def test_install_once_and_read_back(monkeypatch):
    from couchside.core import logbuffer
    monkeypatch.setattr(logbuffer, "_installed", None)
    assert logbuffer.recent() == []
    handler = logbuffer.install(maxlen=2)
    try:
        assert logbuffer.install() is handler      # the second call adds nothing
        assert logging.getLogger().handlers.count(handler) == 1
        logging.getLogger("test.logbuffer.root").error("shown on the Logs screen")
        assert logbuffer.recent()[-1].endswith("ERROR test.logbuffer.root: shown on the Logs screen")
    finally:
        logging.getLogger().removeHandler(handler)
