"""Public tool discovery. Only the fields listed here may enter the catalog."""
from collections import defaultdict
from dataclasses import dataclass
import random

from .portal import FALLBACK_COLORS


FLOORS = {"B": "Basement", "1": "1st Floor", "2": "2nd Floor"}
FULL = (0, 0, 100, 100)
TOOL_FIELDS = ("name", "shop_id", "description", "open", "out_of_service", "requestor_annotation",
               "prerequisite_ids", "location_id")
SHOP_FIELDS = ("name", "floor_name", "color_id", "out_of_service", "requestor_annotation")
LOCATION_FIELDS = ("shop_id", "floor_name", "parent_id", "shape_points.x", "shape_points.y", "x_pct", "y_pct")


def geometry(row):
    def valid(value):
        return type(value) in (int, float) and 0 <= value <= 100

    points = tuple((p["x"], p["y"]) for p in row.get("shape_points") or ()
                   if isinstance(p, dict) and valid(p.get("x")) and valid(p.get("y")))
    if len(points) >= 3:
        return points
    if valid(row.get("x_pct")) and valid(row.get("y_pct")):
        return ((row["x_pct"], row["y_pct"]),)
    return ()


def bounds(points, minimum):
    # floorMapGeometry.withMinSpan(paddedBox(...)): shift at the edges, never crop.
    def axis(values):
        lo, hi = max(0, min(values) - 5), min(100, max(values) + 5)
        if hi - lo < minimum:
            lo = max(0, min(100 - minimum, (lo + hi - minimum) / 2))
            hi = lo + minimum
        return lo, hi

    (left, right), (top, bottom) = map(axis, zip(*points))
    return left, top, right, bottom


@dataclass(frozen=True)
class Place:
    floor: str
    areas: tuple = ()
    target: tuple = ()
    approximate: bool = False

    @property
    def shop_box(self):
        return bounds([point for area in self.areas for point in area], 30) if self.areas else FULL

    @property
    def box(self):
        return bounds(self.target, 15) if self.target else self.shop_box

    @property
    def marker(self):
        if self.target:
            return tuple(sum(axis) / len(axis) for axis in zip(*self.target))

    @property
    def status(self):
        if self.target:
            return "Approximate location" if self.approximate else "Tool location"
        return "Shop location only" if self.areas else "Location unavailable"


def locate(default, locations, location_id):
    # The locations dictionary is scoped to a single shop, even for broken parent links.
    floor = default or "1"
    key = str(location_id)
    visited = set()
    target = ()
    while key in locations and key not in visited:
        visited.add(key)
        row = locations[key]
        target = geometry(row)
        if target:
            floor = row.get("floor_name") or floor
            break
        key = str(row.get("parent_id"))
    areas = tuple(shape for row in locations.values() if not row.get("parent_id")
                  and (row.get("floor_name") or default or "1") == floor and (shape := geometry(row)))
    return Place(floor, areas, target, bool(target and len(visited) > 1))


@dataclass(frozen=True)
class Tool:
    key: str
    name: str
    shop: str
    color: str
    place: Place
    description: str = ""
    annotation: str = ""
    prerequisites: tuple = ()
    managers: tuple = ()
    approvers: tuple = ()
    assigned: bool = False
    open: bool = False
    tool_out: bool = False
    shop_out: bool = False

    @property
    def badge(self):
        return "No Checkout Required" if self.open else "Checkout Required"

    @property
    def outage(self):
        if self.tool_out and self.shop_out:
            return "Tool and shop out of service"
        if self.shop_out:
            return "Shop out of service"
        return "Tool out of service" if self.tool_out else ""


def contacts(db, now):
    managers, by_shop, by_tool = defaultdict(set), defaultdict(set), defaultdict(set)
    names = {}
    for row in db.members.find({"role": {"$in": ["admin", "board_member", "resource_manager"]},
                                "resource_manager_shop_ids.0": {"$exists": True}},
                               ["firstname", "lastname", "resource_manager_shop_ids"]):
        key = str(row["_id"])
        names[key] = (row.get("firstname") or "", row.get("lastname") or "")
        for shop in row["resource_manager_shop_ids"]:
            managers[str(shop)].add(key)

    assignments = list(db.checkout_approvers.find({}, ["member_id", "shop_ids", "tool_ids"]))
    # Rails expands tool groups into tool_ids on write. Check standing server-side
    # so neither membership details nor contract dates enter a public display.
    eligible = {}
    for row in db.members.find({"_id": {"$in": [a["member_id"] for a in assignments]},
                                "status": {"$in": ["activeMember", "pending"]},
                                "expirationTime": {"$gt": int(now.timestamp()) * 1000},
                                "member_contract_signed_date": {"$ne": None}}, ["firstname", "lastname"]):
        eligible[str(row["_id"])] = (row.get("firstname") or "", row.get("lastname") or "")
    names.update(eligible)
    for row in assignments:
        key = str(row["member_id"])
        if key in eligible:
            for shop in row.get("shop_ids") or ():
                by_shop[str(shop)].add(key)
            for tool in row.get("tool_ids") or ():
                by_tool[str(tool)].add(key)

    def people(ids):
        return tuple(sorted((names[k] for k in ids if any(names[k])),
                            key=lambda name: (name[1].casefold(), name[0].casefold())))

    def resolve(shop, tool):
        assigned = by_shop[shop] | by_tool[tool]
        return people(managers[shop]), people(assigned - managers[shop]), bool(assigned)

    return resolve


def catalog(db, now, palette):
    visible = {"disabled": {"$ne": True}}
    shops = {str(s["_id"]): s for s in db.shops.find(visible, SHOP_FIELDS)}
    tools = {str(t["_id"]): t for t in db.tools.find(visible, TOOL_FIELDS) if str(t.get("shop_id")) in shops}
    locations = defaultdict(dict)
    for location in db.locations.find({}, LOCATION_FIELDS):
        locations[str(location.get("shop_id"))][str(location["_id"])] = location
    resolve = contacts(db, now)
    rows = []
    for key, row in tools.items():
        shop_id = str(row["shop_id"])
        shop = shops[shop_id]
        prereqs = tuple(tools[str(i)]["name"] for i in row.get("prerequisite_ids") or () if str(i) in tools)
        color = palette.get(str(shop.get("color_id", "1")), FALLBACK_COLORS["1"])
        rows.append(Tool(key, row["name"], shop["name"], color,
                         locate(shop.get("floor_name"), locations[shop_id], row.get("location_id")),
                         row.get("description") or "", (row.get("requestor_annotation") or "").strip()
                         or shop.get("requestor_annotation") or "", prereqs, *resolve(shop_id, key),
                         bool(row.get("open")), bool(row.get("out_of_service")), bool(shop.get("out_of_service"))))
    return rows


def choose(catalog, seen):
    remaining = [t for t in catalog if t.key not in seen]
    if remaining:
        return random.choices(remaining, weights=[3 if t.assigned else 1 for t in remaining])[0]
