#!/bin/sh
# Launcher inside the Flatpak: no arguments opens the GUI; see `discdesign --help`.
export PYTHONPATH=/app/share/discdesign${PYTHONPATH:+:$PYTHONPATH}
exec python3 -m discdesign "$@"
