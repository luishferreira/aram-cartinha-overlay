"""Probable build of an ARAMKit path, for the launcher: the main route's core plus what follows it.

The route is the arsenal's own (largest-sample profile, then its largest-sample route holding
exactly that core; never maximum WR). "later" are that route's laterItems ranked by sample, not
by the source's rank. Each share is the part of the route's games that bought that item after
the core, individually: the source publishes no slot or joint six-item build for a path.
"""
import json

from tools.items.static_sets import LABELS, by_sample, item_id, items, main_route, path_profiles
from tools.live.source_cards import metric

LATER_LIMIT = 3
SCOPE = "aramkit_main_route; later=individual_share_of_route_games_not_joint_not_slot"


def _ids(option):
    return [int(item_id(e)) for e in option["item_ids"] if e]


def probable_build(profiles):
    chosen = main_route(profiles)
    if not chosen:
        return None
    profile, route = chosen
    core = [int(item_id(e)) for e in route["purchase_order"]]
    starters = by_sample(route["starters"])
    starter_items = items([e for e in starters[0]["item_ids"] if e]) if starters else []
    boots_options = by_sample(route["boots"])
    # Show the most common real boots; the no-boots option (item 0) is often larger, so its share
    # is kept beside it instead of hiding the boots that a third of the route still buys.
    real = [o for o in boots_options if _ids(o) and not o.get("no_item_option")]
    no_boots = next((o for o in boots_options if o.get("no_item_option")), None)
    boots = ({"id": _ids(real[0])[0], "pick_rate": metric(real[0], "pick_rate"),
              "sample_count": metric(real[0], "sample_count")} if real else None)
    excluded = set(core) | {i for option in boots_options for i in _ids(option)}
    later = []
    for option in by_sample(route["laterItems"]):
        for ident in _ids(option):
            if ident in excluded:
                continue
            excluded.add(ident)
            later.append({"id": ident, "pick_rate": metric(option, "pick_rate"),
                          "sample_count": metric(option, "sample_count")})
        if len(later) >= LATER_LIMIT:
            break
    return {"source": "aramkit", "scope": SCOPE, "patch": profile["patch"],
            "profile_id": profile["id"], "route_selector": route["selector"],
            "route_sample": metric(route, "sample_count"),
            "starters": [{"id": int(i["id"]), "count": i["count"]} for i in starter_items],
            "core": core, "boots": boots,
            "no_boots_rate": metric(no_boots, "pick_rate") if no_boots else None,
            "later": later[:LATER_LIMIT]}


def build_item_ids(build):
    return {*(i["id"] for i in build["starters"]), *build["core"],
            *([build["boots"]["id"]] if build["boots"] else []), *(i["id"] for i in build["later"])}


def registry_paths(root, run):
    path = root/f"data/recommendation/registries/build-paths-{run}.json"
    registry = json.loads(path.read_text("utf-8"))
    if registry["data_run"] != run:
        raise ValueError("Registry and data version differ")
    return registry["paths"]


def champion_builds(root, db, run):
    """{champion_id: {path label: build}} for every ARAMKit registry path with a coherent route."""
    result = {}
    for path in registry_paths(root, run):
        build = probable_build(path_profiles(db, path))
        if build:
            champion = path["champion_id"].rsplit(":", 1)[1]
            result.setdefault(champion, {})[LABELS.get(path["native_key"], path["native_key"])] = build
    return result
