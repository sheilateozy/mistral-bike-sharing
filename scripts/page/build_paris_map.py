"""Build the activity page's map of Paris: arrondissement outlines and water, as SVG paths.

Usage: uv run python scripts/page/build_paris_map.py

It downloads two open datasets of the City of Paris (licence ODbL, credit
"Ville de Paris"), projects them onto a 1,000-unit-wide drawing and writes
`frontend/src/hour/map/paris.json`. The page projects each station's latitude and
longitude with the same numbers (`projection` in the file), so dots land in the
right streets. Run it again only to refresh the shapes; the output is committed.

- Arrondissements: https://opendata.paris.fr/explore/dataset/arrondissements/
- Water (the Seine, the canals, the lakes): plan de voirie, voies d'eau,
  https://opendata.paris.fr/explore/dataset/plan-de-voirie-voies-deau/
"""

import json
import logging
import math
import pathlib
from typing import Any, Final

import httpx2

logger = logging.getLogger(__name__)

EXPORT: Final = "https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/{}/exports/geojson"
ARRONDISSEMENTS: Final = "arrondissements"
WATER: Final = "plan-de-voirie-voies-deau"
OUT: Final = pathlib.Path(__file__).resolve().parents[2] / "frontend/src/hour/map/paris.json"
# The drawing is this many units wide; its height follows from the shape of Paris.
WIDTH: Final = 1000
# Points closer than this to the line between their neighbours are dropped, in
# drawing units: about 12 metres, far below what the eye sees at full width.
TOLERANCE: Final = 0.6
# Water polygons smaller than this many square metres (fountains, basins) are left out.
MIN_WATER_M2: Final = 2_000

type Point = tuple[float, float]


def fetch(dataset: str) -> dict[str, Any]:
    """One dataset of opendata.paris.fr as GeoJSON."""
    response = httpx2.get(EXPORT.format(dataset), timeout=60, follow_redirects=True)
    response.raise_for_status()
    return response.json()


def rings(geometry: dict[str, Any]) -> list[list[Point]]:
    """Every ring of a Polygon or MultiPolygon, as (longitude, latitude) points."""
    if geometry["type"] == "Polygon":
        return [[(x, y) for x, y in ring] for ring in geometry["coordinates"]]
    return [[(x, y) for x, y in ring] for polygon in geometry["coordinates"] for ring in polygon]


def simplify(points: list[Point], tolerance: float) -> list[Point]:
    """The Douglas-Peucker simplification of a line: fewer points, same shape."""
    if len(points) < 3:
        return points
    (ax, ay), (bx, by) = points[0], points[-1]
    length = math.hypot(bx - ax, by - ay) or 1e-9
    distances = [abs((bx - ax) * (ay - py) - (ax - px) * (by - ay)) / length for px, py in points]
    far = max(range(1, len(points) - 1), key=distances.__getitem__)
    if distances[far] <= tolerance:
        return [points[0], points[-1]]
    return simplify(points[: far + 1], tolerance)[:-1] + simplify(points[far:], tolerance)


def main() -> None:
    """Download, project, simplify and write the map file."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    districts = fetch(ARRONDISSEMENTS)["features"]
    water = [
        feature
        for feature in fetch(WATER)["features"]
        if (feature["properties"].get("st_area_shape") or 0) >= MIN_WATER_M2
    ]
    corners = [point for f in districts for ring in rings(f["geometry"]) for point in ring]
    west = min(x for x, _ in corners)
    east = max(x for x, _ in corners)
    south = min(y for _, y in corners)
    north = max(y for _, y in corners)
    # An equirectangular projection, true to scale at the middle of Paris: plenty
    # for a city 12 km across.
    shrink = math.cos(math.radians((north + south) / 2))
    scale = WIDTH / ((east - west) * shrink)

    def path(geometry: dict[str, Any]) -> str:
        """An SVG path of a geometry, in drawing units."""
        parts = []
        for ring in rings(geometry):
            drawn = [((x - west) * shrink * scale, (north - y) * scale) for x, y in ring]
            # A ring starts and ends on the same point, which leaves Douglas-Peucker no
            # line to measure from, so each half is simplified on its own.
            start = drawn[0]
            far = max(range(len(drawn)), key=lambda i: math.dist(start, drawn[i]))
            kept = simplify(drawn[: far + 1], TOLERANCE)[:-1] + simplify(drawn[far:], TOLERANCE)
            if len(kept) >= 3:
                parts.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in kept) + "Z")
        return "".join(parts)

    result = {
        "credit": "Map data: Ville de Paris, ODbL",
        "width": WIDTH,
        "height": round((north - south) * scale, 1),
        "projection": {"west": west, "north": north, "shrink": shrink, "scale": scale},
        "districts": [
            {"number": int(f["properties"]["c_ar"]), "path": path(f["geometry"])}
            for f in sorted(districts, key=lambda f: int(f["properties"]["c_ar"]))
        ],
        "water": [path(f["geometry"]) for f in water],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, separators=(",", ":")) + "\n")
    logger.info("Wrote %s: %d bytes", OUT, OUT.stat().st_size)


if __name__ == "__main__":
    main()
