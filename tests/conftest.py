"""Load the plugin package from the repository root without Hermes installed.

The plugin root is a package (``__init__.py`` + relative imports), so it is loaded under a
private name. Nothing here imports Hermes: the plugin only imports Hermes lazily inside the
functions that run in a live gateway, and the tests replace those with fakes.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PKG = "a2ui_slack_under_test"


def _load():
    if PKG in sys.modules:
        return sys.modules[PKG]
    spec = importlib.util.spec_from_file_location(PKG, PLUGIN_DIR / "__init__.py",
                                                  submodule_search_locations=[str(PLUGIN_DIR)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[PKG] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="session")
def plugin():
    return _load()


@pytest.fixture(scope="session")
def renderer(plugin):
    return importlib.import_module(PKG + ".renderer")


@pytest.fixture(scope="session")
def core(plugin):
    return importlib.import_module(PKG + ".core")


@pytest.fixture(scope="session")
def functions(plugin):
    return importlib.import_module(PKG + ".functions")


@pytest.fixture(scope="session")
def catalog(plugin):
    return importlib.import_module(PKG + ".catalog")
