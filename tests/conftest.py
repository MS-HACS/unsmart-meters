"""Testumgebung: reine Logikmodule ohne Home Assistant importierbar machen.

Das Paket ``unsmart_meters`` wird als leeres Paket registriert, ohne seine
``__init__.py`` auszuführen (die Home Assistant benötigt). Dadurch
funktionieren die relativen Imports zwischen den reinen Logikmodulen
(z. B. ``ecas_import`` -> ``formula``), und die Tests brauchen nur pytest.
"""

from pathlib import Path
import sys
import types

PACKAGE_DIR = Path(__file__).parents[1] / "custom_components" / "unsmart_meters"

package = types.ModuleType("unsmart_meters")
package.__path__ = [str(PACKAGE_DIR)]
sys.modules.setdefault("unsmart_meters", package)
