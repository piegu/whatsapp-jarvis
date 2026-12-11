# TOOLS.md - Travel Agent

## OpenStreetMap (Maps)

- **Service:** OpenStreetMap (free, open source)
- **Action:** `action_maps` (from `tasks/catalog.json`)
- **Geocoding:** Nominatim API (free)
- **Routing:** OSRM API (free)
- **Usage:** compute routes, get directions, geocode addresses

## Open-Meteo (Weather)

- **Service:** Open-Meteo (free, no API key required)
- **Action:** `action_weather` (from `tasks/catalog.json`)
- **Usage:** get current weather, forecasts, precipitation, wind

## Python libraries

- `geopy`: geocoding (Nominatim)
- `openmeteo-requests`: Open-Meteo API client
- `requests`: HTTP requests

## Conventions

- Use the user's timezone (see `USER.md` in the shared workspace) for all time-related queries.
- Provide concise, useful travel information.
