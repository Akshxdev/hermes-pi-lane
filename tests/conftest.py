"""Load the plugin package by path and expose it to the tests.

The repository directory is named ``Hermes-Pi-Lane``, which is not a Python
identifier, so the package is loaded under a fixed module name instead of
being imported from the directory name.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG = "hermes_pi_lane_plugin"


def _load_package():
    existing = sys.modules.get(PKG)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(
        PKG, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[PKG] = module
    spec.loader.exec_module(module)
    return module


_load_package()


def load(submodule: str):
    """Import one module from the plugin's inner package."""
    if not submodule:
        return importlib.import_module(PKG)
    return importlib.import_module(f"{PKG}.hermes_pi_lane.{submodule}")


@pytest.fixture(scope="session")
def pkg():
    return load("")


@pytest.fixture(scope="session")
def root():
    return ROOT


@pytest.fixture(scope="session")
def protocol():
    return load("protocol")


@pytest.fixture(scope="session")
def capabilities():
    return load("capabilities")


@pytest.fixture(scope="session")
def engine():
    return load("engine")


@pytest.fixture(scope="session")
def store_module():
    return load("store")


@pytest.fixture(scope="session")
def tools_module():
    return load("tools")


@pytest.fixture
def fake_pi(tmp_path, monkeypatch):
    """Return the path to an executable fake pi.

    Sets the operator setting, because pi_path is no longer a tool argument:
    the model may only repeat the binary the operator already chose.
    """
    source = ROOT / "tests" / "fake_pi.py"
    target = tmp_path / "pi"
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    target.chmod(0o755)
    monkeypatch.setenv("HERMES_PI_LANE_PI", str(target))
    return str(target)
