"""Static glacier data: elevation bands and where they come from.

``elevation_bands.py`` holds the band computation (fixed-height bins over
the glacier DEM, following OGGM's elevation-band method) and the file
format under ``static/``. Fetching outline and DEM from the OGGM data
server, and the optional use of OGGM's own bands, come in a later PR.
"""
