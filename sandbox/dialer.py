import json
from datetime import datetime
from pathlib import Path


CONFIG_PATH = Path(__file__).resolve().with_name("config.json")


def is_call_allowed(at: datetime, config_path: Path = CONFIG_PATH) -> bool:
    with config_path.open(encoding="utf-8") as config_file:
        config = json.load(config_file)
    return config["calling_start_hour"] <= at.hour < config["calling_end_hour"]
