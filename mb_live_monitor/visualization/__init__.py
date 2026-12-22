"""Figures from the smb files of a glacier's runs.

Everything here reads only the smb format (:mod:`mb_live_monitor.smb`),
so computed and imported runs look the same. ``series.py`` turns the smb
files into one tidy table (per run, historical and forecast, cumulative
per hydrological year); ``static.py`` draws PNG figures with matplotlib;
``interactive.py`` the same figures with Plotly as standalone HTML (plus
figure JSON and the data as CSV), suitable for embedding on a website.
"""
