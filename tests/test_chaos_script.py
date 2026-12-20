from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_chaos_script():
    path = ROOT / "scripts" / "chaos_test.py"
    spec = importlib.util.spec_from_file_location("chaos_test_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _compose_services() -> set[str]:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    services_block = text.split("services:\n", 1)[1].split("\nvolumes:", 1)[0]
    return set(re.findall(r"^  ([a-zA-Z0-9_-]+):\s*$", services_block, re.MULTILINE))


def test_chaos_script_covers_every_compose_service():
    module = _load_chaos_script()
    assert set(module.ALL_CONTAINERS) == _compose_services()
    assert len(module.ALL_CONTAINERS) == 11


def test_chaos_script_has_scenario_functions_for_all_failures():
    module = _load_chaos_script()
    for name in module.ALL_CONTAINERS:
        scenario_name = "scenario_" + name.replace("-", "_") + "_failure"
        assert callable(getattr(module, scenario_name, None)), scenario_name
