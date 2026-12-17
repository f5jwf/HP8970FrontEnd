# HP8970 Frontend

A Windows desktop application by F5JWF for measuring noise figure (NF) and gain with an HP 8970A or HP 8970B. It uses Python, PySide6, and a Prologix GPIB-Ethernet controller. A built-in simulation mode lets you try the workflow without an instrument.

## Features

- **NF and gain sweeps:** run a single sweep or continuous measurements in direct mode or with an external downconverter and a fixed local oscillator. A guided receiver calibration supports a separate instrument averaging setting.
- **Live results:** view NF and gain on separate axes, select points in the results table, and smooth the displayed traces without changing the raw readings. Export CSV, PNG, or PDF.
- **Results memory:** save a sweep to a text file and reload it as an overlay without replacing the current measurement.
- **NF LineUp:** calculate cumulative gain and noise figure for up to ten amplifier or attenuator stages. Passive losses use the 290 K reference temperature.
- **NF mismatch estimate:** enter the noise source output and DUT input return losses to show a tolerance band on the NF plot and a numerical value in the table. This estimates input mismatch only; it is not the total measurement uncertainty.
- **ENR tables and calibration:** edit and import noise source tables, upload and verify them on the HP 8970A, or compare a reference noise source with a source under test. The comparative workflow supports path-loss corrections, an optional reference drift check, and CSV and JSON campaign exports.

## Get Started

Download **HP8970Frontend-Setup.exe** from [GitHub Releases](https://github.com/f5jwf/HP8970FrontEnd/releases) and run it on 64-bit Windows 10 (1809 or later) or 11. The installer includes Python and Qt and does not require administrator rights. Start **HP8970 Frontend** from the Start menu. Installed settings and logs are stored separately from the program in `%LOCALAPPDATA%\F5JWF\HP8970 Frontend`.

To run from source instead, install Python 3.12 and run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

After setup, you can also double-click `HP8970 Frontend.cmd`. For real measurements, configure the Prologix IP address and the HP 8970 GPIB address in the **Instrument** menu, check the active ENR table, and run **Calibrate** before starting a sweep.

**Hardware notes:** Automated ENR upload and readback are available only on the HP 8970A. On the HP 8970B, check the active ENR table manually. Downconverter measurements require an external LO and a setup that rejects the image frequency. The application does not control an HP 8566B.

See the [V4.0.13 user guide](doc/HP8970FrontEnd_User_Guide_V4.0.13.docx) for bench procedures and troubleshooting. Historical specifications are in [doc/](doc/).

## Build the Installer

On Windows, install 64-bit Python 3.12 and Inno Setup 6.7. Create the virtual environment above, install the build dependencies, and run:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\installer\build.ps1
```

The result is `dist\installer\HP8970Frontend-Setup.exe`. To compile with an Inno Setup instance outside the usual install locations, pass `-InnoCompiler` with its `ISCC.exe` path.
