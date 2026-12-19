import json

import structlog

from app.log import configure_logging


def test_prod_logs_are_one_json_object_per_line_with_level_and_time(capsys):
    configure_logging(env="prod", level="info")
    structlog.get_logger().info("run_finished", thread_id="t-1")
    structlog.get_logger().debug("hidden_below_level")
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["event"] == "run_finished" and rec["thread_id"] == "t-1"
    assert rec["level"] == "info" and "timestamp" in rec
    structlog.reset_defaults()
