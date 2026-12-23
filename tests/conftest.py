"""Import from a checkout even if the GitHub source ZIP added a suffix."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "astrbot_plugin_ptz_vision"
spec = importlib.util.spec_from_file_location(
    PLUGIN, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
assert spec is not None and spec.loader is not None
package = importlib.util.module_from_spec(spec)
sys.modules[PLUGIN] = package
spec.loader.exec_module(package)
