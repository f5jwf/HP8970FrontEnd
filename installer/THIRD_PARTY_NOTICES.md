# Bundled Runtime

The Windows installer includes dynamically loaded Qt 6.12.1, PySide6 6.12.1, and
Shiboken6 6.12.1 libraries under the LGPL v3. They are separate files under
`_internal` and can be replaced with compatible builds. The application does
not restrict debugging of library modifications.

- [Qt source packages, version 6.12.1](https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/)
- [Qt for Python and Shiboken sources, version 6.12.1](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/)
- [Qt for Python licensing and third-party attributions](https://doc.qt.io/qtforpython-6/licenses.html)

The CPython and pyqtgraph license texts are included alongside this notice.
NumPy's license and attribution files are under `_internal` in its installed
package metadata.
