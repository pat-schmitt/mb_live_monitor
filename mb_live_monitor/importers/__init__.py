"""Importers: finished model output provided by someone else.

An imported run (``kind: imported`` in ``glacier.yml``) computes nothing.
Its importer fetches output that another group produced (for example a
GloGEM or IGM run) and converts it into the smb format of
:mod:`mb_live_monitor.smb`; from there on figures and publishing treat it
like any computed run. Importers are the third plugin kind next to forcing
sources and models (``mblm importers list``).
"""
