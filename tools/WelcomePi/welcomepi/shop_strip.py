"""Select bundled shop tiles and assemble a single in-memory SVG for the occupancy renderer."""
from dataclasses import dataclass
from pathlib import Path
import xml.etree.ElementTree as ET

from .logs import FLOORPLAN_ART_LOG


SVG = "{http://www.w3.org/2000/svg}"
LABEL = "{http://www.inkscape.org/namespaces/inkscape}label"
TILE_DIR = Path(__file__).with_name("shop_tiles")
# ViewBox of the default 13-shop strip, including the gaps between tiles.
STANDARD_RATIO = 499.75328 / 32.969305


@dataclass(frozen=True)
class Shop:
    name: str
    code: str
    sensors: tuple[str, ...]


# Keep the default strip's XML matching order, then the three additional shops.
# The first sensor is the stable key. Codes and display names are for configuration only.
SHOPS = (
    Shop("Vestibule", "V", ("front", "hamshack")),
    Shop("Lobby", "Li", ("lobby", "kitchen", "library")),
    Shop("Classroom", "Cl", ("class",)),
    Shop("Electronics", "Es", ("electronics",)),
    Shop("Lockers", "Lr", ("lockers",)),
    Shop("Metalshop", "Mt", ("metal", "weld", "grind", "machineshop")),
    Shop("Backlot", "Bk", ("backlot", "general")),
    Shop("Paint", "Pa", ("paint",)),
    Shop("Podcast", "Pd", ("podcast",)),
    Shop("Pool", "Po", ("pool",)),
    Shop("Textiles", "Ti", ("textile", "leather")),
    Shop("Autobay", "Au", ("garage", "auto")),
    Shop("Woodshop", "W", ("wood",)),
    Shop("Laser", "La", ("laser",)),
    Shop("Hall", "H", ("hall",)),
    Shop("Ramp", "Ra", ("ramp",)),
)


def select_shops(value):
    identifiers = {key.casefold(): shop for shop in SHOPS for key in (shop.name, shop.code, *shop.sensors)}
    selected = []
    for part in value.split(","):
        key = part.strip()
        if not key:
            continue
        shop = identifiers.get(key.casefold())
        if shop is None:
            FLOORPLAN_ART_LOG.warning("FLOORPLAN_TILES: unknown shop %r, skipping", key)
        elif shop in selected:
            FLOORPLAN_ART_LOG.warning("FLOORPLAN_TILES: %r repeats %s, skipping", key, shop.name)
        else:
            selected.append(shop)
    return selected


def height_limit(width):
    return max(1, round(width / STANDARD_RATIO) * 3 // 2)


def is_plate(rect):
    fill = rect.get("fill", "")
    for declaration in rect.get("style", "").split(";"):
        name, _, value = declaration.partition(":")
        if name.strip().lower() == "fill":
            fill = value.strip()
    return rect.get("rx") and fill.lower() in ("white", "#fff", "#ffffff")


def plate_for(group, name):
    # The rounded white background can be nested, transformed or drawn after other artwork.
    plates = [rect for rect in group.iter(SVG + "rect") if is_plate(rect)]
    if len(plates) != 1:
        raise ValueError(f"Expected one white tile background for {name}")
    return plates[0]


def placeholder(shop, reason):
    FLOORPLAN_ART_LOG.warning("FLOORPLAN_TILES: using placeholder for %s.svg: %s", shop.name, reason)
    tile = ET.Element(SVG + "svg", viewBox="0 0 100 100")
    ET.SubElement(tile, SVG + "rect", x="2.5", y="2.5", width="95", height="95", rx="6",
                  fill="white", stroke="black", attrib={"stroke-width": "2.8"})
    for label, size, y in ((shop.code, "38", "52"), (shop.name, "12", "77")):
        ET.SubElement(tile, SVG + "text", x="50", y=y, fill="black", stroke="white",
                      attrib={"font-size": size, "font-family": "sans-serif", "font-weight": "bold",
                              "text-anchor": "middle", "stroke-width": "0.6"}).text = label
    return tile


def read_tile(shop):
    path = TILE_DIR / f"{shop.name}.svg"
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("missing or not a regular file")
        tile = ET.parse(path).getroot()
        box = tuple(map(float, tile.get("viewBox", "").replace(",", " ").split()))
        if tile.tag != SVG + "svg" or box != (0, 0, 100, 100):
            raise ValueError("expected a 100 by 100 tile")
        group, = tile.findall(SVG + "g/" + SVG + "g")
        if group.get(LABEL) != "|".join(shop.sensors):
            raise ValueError("wrong shop label")
        plate_for(tile, shop.name)
    except (OSError, ValueError, LookupError, ET.ParseError) as error:
        return placeholder(shop, error)

    # Standalone SVGs reuse IDs (e.g. Lobby and Laser). Scope references to the tile.
    prefix = shop.name + "-"
    for node in tile.iter():
        if "id" in node.attrib:
            node.set("id", prefix + node.get("id"))
        for key, value in node.items():
            if key in ("href", "{http://www.w3.org/1999/xlink}href") and value.startswith("#"):
                node.set(key, "#" + prefix + value[1:])
            elif "url(#" in value:
                node.set(key, value.replace("url(#", "url(#" + prefix))
            elif key == "aria-labelledby":
                node.set(key, " ".join(prefix + part for part in value.split()))
    return tile


def compose(shops):
    # Use a nested viewport per tile to preserve transforms and clip to its own slot.
    pitch = 100 * 7 / 6
    width = 100 + pitch * (len(shops) - 1)
    root = ET.Element(SVG + "svg", viewBox=f"0 0 {width} 100")
    main = ET.SubElement(root, SVG + "g")
    for i, shop in enumerate(shops):
        group = ET.SubElement(main, SVG + "g", {LABEL: "|".join(shop.sensors)})
        tile = read_tile(shop)
        tile.attrib.update(x=str(i * pitch), y="0", width="100", height="100", overflow="hidden")
        group.append(tile)
    return root
