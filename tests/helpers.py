from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, relative_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_service_package(alias: str, service_dir: str):
    if alias in sys.modules:
        return sys.modules[alias]
    package_dir = ROOT / service_dir / "app"
    spec = importlib.util.spec_from_file_location(
        alias,
        package_dir / "__init__.py",
        submodule_search_locations=[str(package_dir)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


def import_service_module(alias: str, service_dir: str, submodule: str):
    load_service_package(alias, service_dir)
    return importlib.import_module(f"{alias}.{submodule}")
