"""Mayhem debug overlay: local API, native-screen OCR and explicit inferred picks."""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes as W
import hashlib
import json
import os
import shutil
from pathlib import Path
import sys
import threading
import time
import traceback
from datetime import datetime, timezone

SOURCE_ROOT = Path(__file__).resolve().parents[2]
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))
from tools.app_paths import app_root,local_root
from tools.app_identity import set_app_id,apply_icon
ROOT = app_root()

from tools.live.offer_reader import load_names, read_offer
from tools.live.probe import capture, fetch_local, identify_champion
from tools.live.tracking import DebugTracker
from tools.live.windows_host import WindowsHost
from tools.live.session_history import load_history, process_key
from tools.live.source_cards import SourceCards, combo_rows
from tools.live.compact_overlay import CompactCards
from tools.live.offer_layouts import FOUR, MAX_SLOTS, card_layout, centers
from tools.recommendation.build_groups import infer as infer_group
from tools.live.hotkeys import OverlayHotkeys
from tools.live.data_paths import active_pack, resource
from tools.ui import theme
# App shell seam: Arena lives in tools/arena; only its mode check and panel are used here.
from tools.arena.mode import is_arena_live

LEGEND = "AK ARAMKit · BL Blitz\nOP OP.GG · AM ARAM Mayhem"
LEGEND_MATCHES = 3  # the legend lives in the launcher; in game it only helps the first matches
CONFIRMED = ("visual_name", "visual_icon")


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


class DebugApp:
    def __init__(self, args):
        self.args = args
        self.host = WindowsHost(exclude_from_capture=not args.demo)
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.tracker = DebugTracker()
        self.enabled = True
        self.offer_tags = [None]*MAX_SLOTS
        self.last_game = None
        self.read_status = "Aguardando API local e janela do LoL"
        self.started = time.monotonic()
        self.started_wall = time.time()
        self.persisted = None
        self.last_acquisition = None
        self.last_failure_sample = None
        self.failure_sample_count = 0
        self.first_offer_saved = False
        self.panel_width = 300
        self.panel_height = 180
        self.local = local_root(ROOT)/'debug-overlay'
        self.local.mkdir(parents=True, exist_ok=True)
        (self.local / "matches").mkdir(exist_ok=True)
        run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        self.run = self.local / "runs" / run
        self.run.mkdir(parents=True)
        self.events = (self.run / "events.jsonl").open("a", encoding="utf-8", buffering=1)
        self.source_cards = SourceCards(ROOT,log=self.log)
        catalog = json.loads(resource(ROOT,'champions.json','research/champion-snapshots/champion-catalog.json').read_text(encoding="utf-8"))
        self.catalog = catalog["champions"]
        rows = json.loads(resource(ROOT,'augments-ptbr.json','research/public-snapshots/opgg-augments-ptbr.json').read_text(encoding="utf-8"))["data"]
        self.labels = {row["id"]: row["name"] for row in rows}
        self.names = load_names(ROOT)
        import tkinter as tk
        set_app_id()
        self.root = tk.Tk()
        apply_icon(self.root)
        self.root.withdraw()
        self.root.title("Mayhem Debug")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", theme.OVERLAY_ALPHA)
        self.root.configure(bg=theme.BG)
        self.root.geometry(f"{self.panel_width}x{self.panel_height}+{args.x}+{args.y}")
        frame = tk.Frame(self.root, bg=theme.BG, padx=12, pady=8)
        self.frame_widget = frame
        frame.pack(fill="both", expand=True)
        self.widgets = {}
        # Chosen cards: confirmed ones in plain text, uncertain ones muted with "?".
        specs = [("champion", theme.TEXT, 16, "bold"),
                 ("selected", theme.TEXT, 10, "normal"),
                 ("uncertain", theme.MUTED, 10, "normal"),
                 ("pending", theme.MUTED, 9, "normal"),
                 ("legend", theme.MUTED, 9, "normal")]
        for key, color, size, weight in specs:
            label = tk.Label(frame, text="", fg=color, bg=theme.BG, font=(theme.TEXT_FONT, size, weight),
                             anchor="w", justify="left", wraplength=self.panel_width - 24)
            self.widgets[key] = label
        self.legend_seen = self.load_legend_seen()
        self.root.update_idletasks()
        self.hwnd = self.host.make_overlay(self.root.winfo_id(), show=False)
        self.compact = CompactCards(self.root, self.host, demo=args.demo, log=self.log, on_close=self.close)
        self.compact.on_group = self.choose_group
        self.group_choice = {"champion": None, "manual": None}
        self.arena = None
        self.arena_panel = None
        self.arena_failed = False
        self.arena_offer = None
        self.arena_name_index = False   # not loaded yet; None means no Arena pack
        self.arena_updates, self.arena_applied = None, 0
        self.arena_item_sets = None
        self.arena_names_epoch = 0   # bumped when the Arena pack changes; a late old index is dropped
        if not args.demo:
            self.log("overlay_capture_exclusion", windows=self.host.capture_exclusions,
                     all_excluded=all(self.host.capture_exclusions.values()))
        self.card_windows = self.compact.headers
        self.tag_drawn = [None]*MAX_SLOTS
        self.source_drawn = [None]*MAX_SLOTS
        atomic_json(self.run / "window.json", {"pid": os.getpid(), "hwnd": int(self.hwnd), "demo": args.demo,
                                              "layout": "compact-v2", **self.compact.metadata()})
        self.hotkeys = OverlayHotkeys()
        self.launcher = None
        if not args.demo:
            from tools.launcher.window import Launcher
            self.launcher = Launcher(self.root,self.stop,self.close,root=ROOT,on_data=self.reload_data,log=self.log)
            try:   # Arena's own data channel: a failure here never touches the Mayhem data
                from tools.arena.overlay import start_data_updates
                self.arena_updates = start_data_updates(self.stop, self.log)
            except Exception as error:
                self.log("arena_data_updates_error", error_type=type(error).__name__)
            try:   # Arena item sets: own UIDs, only during Arena games; the Mayhem importer is untouched
                from tools.arena.overlay import start_item_sets
                self.arena_item_sets = start_item_sets(self.stop, self.log)
            except Exception as error:
                self.log("arena_item_sets_error", error_type=type(error).__name__)
        self.hotkey_retry_at = time.monotonic()+2
        self.hotkey_error = len(self.hotkeys.registered) != 2
        if self.hotkey_error:
            self.log("hotkey_unavailable", registered=sorted(self.hotkeys.registered), errors=self.hotkeys.errors)
        else:
            self.log("hotkeys_ready", target="owned_message_window")
        if args.demo:
            self.seed_demo()
        else:
            threading.Thread(target=self.worker, daemon=True, name="mayhem-collector").start()
            from tools.items.watcher import ItemSetWatcher
            self.item_sets = ItemSetWatcher(self.stop, ROOT, log=self.log)
            threading.Thread(target=self.item_sets.run, daemon=True, name="mayhem-item-sets").start()
        self.root.after(20, self.tick)

    def log(self, kind, **values):
        if self.events.closed:
            return
        if "at" in values:
            values["monotonic_at"] = values.pop("at")
        self.events.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "kind": kind, **values}, ensure_ascii=False) + "\n")

    def seed_demo(self):
        now = time.monotonic()
        self.tracker.set_match("demo", {"name": "Ashe", "champion_id": 22, "level": 12, "item_ids": [3115, 3006]}, now)
        # One confirmed and one uncertain card, so the preview shows both states.
        self.tracker.selected = [{"id": key, "catalog_name": self.labels[key], "confidence": confidence}
                                 for key, confidence in ((2141, "visual_name"), (1029, "demo"))]
        # --demo-four previews the four-card panel (the cards of the real 07/12 screenshot).
        keys, extra = ((2123, 1392, 1006, 1329), {"layout": FOUR}) if getattr(self.args, "demo_four", False) else ((2087, 1081, 1105), {})
        self.tracker.offer = [{"id": key, "catalog_name": self.labels[key], "slot": slot, **extra}
                              for slot, key in enumerate(keys)]
        self.tracker.offer_seen_at = now
        self.offer_tags = [{**card,"generation":0,"observed_at":now,"detected_at":now,
                            "sampled_at":now,"panel_seen_at":now} for card in self.tracker.offer]
        self.offer_tags += [None]*(MAX_SLOTS-len(self.offer_tags))
        self.tracker.status = "SIMULAÇÃO — não são dados da partida atual"
        self.read_status = "Preview visual; coletor desligado"

    def worker(self):
        try:
            from tools.live.visual_collector import VisualCollector
            self.collector = VisualCollector(self)
            self.collector.run()
        except Exception:
            self.log("collector_start_error", detail=traceback.format_exc())

    def record_acquisition(self, screen, reading, api_status, game_time):
        diagnostic = {"api": api_status, "game_time": game_time,
                      "screen": screen.get("status"), "panel": screen.get("panel_visibility"),
                      "reading": reading, "ocr_region": screen.get("ocr_region")}
        fingerprint = json.dumps({k: v for k, v in diagnostic.items() if k != "game_time"}, sort_keys=True)
        if fingerprint != self.last_acquisition:
            self.log("acquisition", **diagnostic)
            self.last_acquisition = fingerprint
        source = self.run / "latest-frame.png"
        if screen.get("status") != "captured" or not source.exists():
            return
        if reading.get("status") == "observed" and not self.first_offer_saved:
            shutil.copyfile(source, self.run / "first-offer.png")
            atomic_json(self.run / "first-offer.json", diagnostic)
            self.first_offer_saved = True
        if reading.get("status") != "observed" and screen.get("panel_visibility") == "present":
            signature = hashlib.sha256(fingerprint.encode()).hexdigest()
            if signature != self.last_failure_sample:
                slot = self.failure_sample_count % 8
                shutil.copyfile(source, self.run / f"failed-offer-{slot}.png")
                atomic_json(self.run / f"failed-offer-{slot}.json", diagnostic)
                self.failure_sample_count += 1
                self.last_failure_sample = signature

    def persist(self):
        state = self.tracker.export()
        fingerprint = json.dumps(state, ensure_ascii=False, sort_keys=True)
        if fingerprint == self.persisted:
            return
        atomic_json(self.local / "state.json", state)
        if state["match_key"]:
            atomic_json(self.local / "matches" / f"{state['match_key']}.json", state)
        self.persisted = fingerprint

    def note_live(self, key, payload, champion):
        """Called by the collector on each local API reading: is this an Arena (CHERRY) match?"""
        with self.lock:
            if is_arena_live(payload):
                # Arena even when the champion is not resolved: the Mayhem panel must stay hidden.
                resolved = champion.get("status") == "resolved"
                if (self.arena or {}).get("key") != key:
                    self.log("arena_match", champion_id=champion.get("champion_id") if resolved else None)
                    self.arena_failed = False
                self.arena = {"key": key, "champion_id": champion["champion_id"] if resolved else None,
                              "name": champion["name"] if resolved else None, "at": time.monotonic()}
            elif payload:
                self.arena = None

    def is_arena_payload(self, payload):
        return is_arena_live(payload)

    def arena_active(self, key):
        """This match was seen as Arena in the last 15 s (kept through a local API gap)."""
        with self.lock:
            arena = getattr(self, "arena", None)
            return bool(arena and arena["key"] == key and time.monotonic() - arena["at"] < 15)

    def arena_names(self):
        """OCR names restricted to Arena cards (collector thread); loaded once, None without a pack."""
        with self.lock:
            index, epoch = self.arena_name_index, getattr(self, "arena_names_epoch", 0)
        if index is not False:
            return index
        from tools.arena.overlay import offer_names
        from tools.live.common import normalized
        try:
            index = offer_names(normalized)
        except Exception as error:   # e.g. a damaged pack: no Arena reading, logged once
            index = None
            self.log("arena_names_error", error_type=type(error).__name__, detail=str(error))
        with self.lock:
            # A data reload or a new Arena pack meanwhile wins over this (older) index.
            if self.arena_name_index is False and getattr(self, "arena_names_epoch", 0) == epoch:
                self.arena_name_index = index
        self.log("arena_names", loaded=index is not None, names=len(index or {}))
        return index

    def note_arena_offer(self, key, reading, layout):
        """Called by the collector with the lock held: the Arena offer on screen, kept briefly.

        A partial reading that still agrees with the current offer (hover, reroll animation)
        keeps it on screen; anything else waits for a full reading.
        """
        if reading.get("status") != "observed":
            current = getattr(self, "arena_offer", None)
            seen = {(c["slot"], c["id"]) for c in reading.get("recognized_slots") or []}
            if current and current["key"] == key and seen and seen <= {(c["slot"], c["id"]) for c in current["cards"]}:
                current["at"] = time.monotonic()
            return
        cards = [{"slot": c["slot"], "id": c["id"]} for c in reading["cards"]]
        signature = tuple(c["id"] for c in cards)
        if (self.arena_offer or {}).get("signature") != signature or (self.arena_offer or {}).get("key") != key:
            self.log("arena_offer", cards=list(signature), layout=layout)
        self.arena_offer = {"key": key, "cards": cards, "layout": layout, "signature": signature,
                            "at": time.monotonic()}

    def arena_view(self, now):
        with self.lock:
            arena = dict(self.arena) if self.arena else None
            offer = getattr(self, "arena_offer", None)
            offer = dict(offer) if offer else None
        if not arena or now - arena["at"] >= 15:
            return None
        # The offer tags follow the screen: shown while readings keep confirming it.
        fresh = offer and offer["key"] == arena["key"] and now - offer["at"] < 1.5
        arena["offer"] = offer if fresh else None
        return arena

    def show_arena(self, arena, game, visible):
        """Arena panel in its own guard: a failure is logged once and disables the panel for the match."""
        if self.arena_failed:
            if arena is None and self.arena_panel is not None:
                try:
                    self.arena_panel.hide()
                    self.arena_panel.hide_offer()
                except Exception:
                    pass
            return
        try:
            if arena is None:
                self.arena_panel.hide()
                self.arena_panel.hide_offer()
                return
            if self.arena_panel is None:
                from tools.arena.overlay import ArenaPanel
                self.arena_panel = ArenaPanel(self.root, self.host, log=self.log)
            self.arena_panel.update(arena["champion_id"], arena["name"], game, visible)
            offer = arena.get("offer")
            # Mutually exclusive: the TAB panel (left, may cross a four-card slot 0) or the card tags.
            if offer and self.enabled and not visible and arena["champion_id"] is not None:
                self.arena_panel.update_offer(arena["champion_id"], offer["cards"], centers(offer["layout"]), game)
            else:
                self.arena_panel.hide_offer()
        except Exception:
            self.arena_failed = True
            self.log("arena_panel_error", detail=traceback.format_exc())
            try:
                if self.arena_panel is not None:
                    self.arena_panel.hide()
                    self.arena_panel.hide_offer()
            except Exception:
                pass

    def tick(self):
        if self.stop.is_set():
            return
        try:
            for action in self.hotkeys.drain():
                if action == 1:
                    self.enabled = not self.enabled
                    self.log("hotkey_toggle", enabled=self.enabled)
                elif action == 2:
                    self.log("hotkey_exit")
                    self.close()
                    return
            if self.hotkey_error and time.monotonic()>=self.hotkey_retry_at:
                self.hotkeys.retry()
                self.hotkey_retry_at=time.monotonic()+2
                self.hotkey_error=len(self.hotkeys.registered)!=2
                if not self.hotkey_error:
                    self.log("hotkeys_ready", target="owned_message_window", recovered=True)
            game = self.host.foreground_game()
            now = time.monotonic()
            stop_request = self.local / "stop.request"
            if stop_request.exists() and stop_request.stat().st_mtime >= self.started_wall:
                self.close()
                return
            show_request = self.local/'show.request'
            if self.launcher and show_request.exists() and show_request.stat().st_mtime>=self.started_wall:
                show_request.unlink()
                self.launcher.show()
            if self.launcher:
                self.launcher.overlay_active = self.enabled
            with self.lock:
                view = self.tracker.view(now)
                tags = [dict(t) if t else None for t in self.offer_tags]
            show = self.enabled and (self.args.demo or (bool(game) and self.host.tab_pressed()))
            try:   # an Arena failure never stops the Mayhem tick
                self.reload_arena_if_applied()
            except Exception as error:
                self.log("arena_reload_error", error_type=type(error).__name__)
            arena = None if self.args.demo else self.arena_view(now)
            if arena:
                self.show_arena(arena, game, show)
                show = False   # the Mayhem panel stays hidden during Arena
                tags = [None]*MAX_SLOTS   # and so do the Mayhem card tags
            elif self.arena_panel is not None:
                self.show_arena(None, game, False)
            if show:
                if self.root.state() == "withdrawn":
                    self.root.deiconify()
                    self.host.make_overlay(self.root.winfo_id())
                if game:
                    # Right edge stays left of native title regions, preventing OCR feedback.
                    x = game["x"] + min(max(0, self.args.x), 20)
                    self.root.geometry(f"{self.panel_width}x{self.panel_height}{x:+d}{game['y'] + self.args.y:+d}")
                self.render(view)
            elif self.root.state() != "withdrawn":
                self.root.withdraw()
            self.render_card_tags(tags,game,self.enabled,now,view)
            if self.args.seconds and now - self.started >= self.args.seconds:
                self.close()
                return
        except Exception:
            self.log("ui_error", detail=traceback.format_exc())
        self.root.after(20, self.tick)

    def choose_group(self, group):
        self.group_choice["manual"] = group
        self.log("build_group_selected", group=group, champion_id=self.group_choice["champion"], demo=self.args.demo)

    def active_group(self, champion_id, owned):
        """Manual choice for this champion, else the group of bought items, else the most common one.

        The third value says why: True for the player's choice, "items" or "common" when automatic.
        """
        if self.group_choice["champion"] != champion_id:
            self.group_choice = {"champion": champion_id, "manual": None}
        data = self.source_cards.champion_groups(champion_id)
        options = data["options"] if data else []
        groups = [o["group"] for o in options]
        if not groups:
            return options, None, False
        if self.group_choice["manual"] in groups:
            return options, self.group_choice["manual"], True
        inferred = infer_group(data, owned)
        if inferred in groups:
            return options, inferred, "items"
        return options, groups[0], "common"

    def render_card_tags(self, tags, game, enabled, now, view):
        tags = list(tags)+[None]*(MAX_SLOTS-len(tags))  # Three-card offers leave the fourth slot empty.
        for drawn in (self.tag_drawn, self.source_drawn):
            drawn.extend([None]*(MAX_SLOTS-len(drawn)))
        champion=view.get("champion") or {}
        champion_id=champion.get("champion_id")
        selected=tuple(sorted({c["id"] for c in view.get("selected",[])}))
        owned=champion.get("item_ids") or ()
        options,group,manual=self.active_group(champion_id,owned)
        shown=[]
        for tag in tags:
            visible = enabled and (game is not None or self.args.demo) and tag is not None
            if visible and not self.args.demo:
                # CardTags already drops labels when the panel closes or a card changes; this is
                # only a safety net, long enough that a slow re-read never hides a valid label.
                visible = now-tag.get("observed_at",0) <= 20
            shown.append(visible)
        cards=[self.source_cards.get(champion_id, tag["id"], selected) if visible else None
               for tag,visible in zip(tags,shown)]
        # All the cards first, so every strip in this frame gets the same height.
        self.compact.prepare(cards, card_layout([tag for tag, visible in zip(tags, shown) if visible]))
        for slot,(window,widgets,handle) in enumerate(self.card_windows):
            tag = tags[slot]
            if not shown[slot]:
                self.compact.hide_slot(slot)
                self.tag_drawn[slot] = None
                self.source_drawn[slot] = None
                continue
            text = self.labels.get(tag["id"], tag["catalog_name"])
            card = cards[slot]
            self.compact.render_slot(slot, text, card, game, owned, group)
            contextual = combo_rows(card)
            signature = (tag["id"],tag["generation"])
            if self.tag_drawn[slot] != signature:
                window.update_idletasks()
                displayed_at = time.monotonic()
                self.log("offer_tag_visible",slot=slot,card_id=tag["id"],generation=tag["generation"],
                         panel_to_display_ms=round((displayed_at-tag["panel_seen_at"])*1000),
                         capture_to_display_ms=round((displayed_at-tag["sampled_at"])*1000),
                         detection_to_display_ms=round((displayed_at-tag["detected_at"])*1000),demo=self.args.demo)
                self.tag_drawn[slot] = signature
            source_signature=(champion_id,tag["id"],selected,card.get("data_run")) if card else None
            if card and not card.get("error") and self.source_drawn[slot] != source_signature:
                self.source_drawn[slot]=source_signature
                self.log("source_card_visible",card_id=tag["id"],champion_id=champion_id,
                         selected_ids=list(selected),data_run=card["data_run"],load_ms=card.get("loaded_ms"),
                         layout="compact-v2", contextual_rows=contextual,demo=self.args.demo)
                path=self.run/f"source-card-{champion_id}-{tag['id']}.json"
                atomic_json(path,card)

        controls = enabled and (game is not None or self.args.demo)
        self.compact.render_controls(controls, game,
                                     self.root.winfo_x(), self.root.winfo_y(), self.panel_height)
        self.compact.render_groups(controls and any(name != "—" for name in self.compact.names), options, group,
                                   manual, self.root.winfo_x(), self.root.winfo_y()+self.panel_height+39)

    def load_legend_seen(self):
        try:
            seen = json.loads((self.local / "legend-hint.json").read_text(encoding="utf-8")).get("matches", [])
            return [str(key) for key in seen][:LEGEND_MATCHES]
        except (OSError, ValueError, AttributeError):
            return []

    def legend_visible(self, match_key):
        """The source legend shows in the first matches only; the launcher keeps it for good."""
        if self.args.demo:
            return True
        if not match_key:
            return False
        if match_key in self.legend_seen:
            return True
        if len(self.legend_seen) >= LEGEND_MATCHES:
            return False
        self.legend_seen.append(match_key)
        try:
            atomic_json(self.local / "legend-hint.json", {"matches": self.legend_seen})
        except OSError as error:
            self.log("legend_hint_unsaved", error_type=type(error).__name__)
        return True

    def render(self, view):
        champion = view["champion"]
        name = lambda card: self.labels.get(card["id"], card.get("catalog_name", str(card["id"])))
        confirmed = [name(c) for c in view["selected"] if c.get("confidence") in CONFIRMED]
        uncertain = [name(c)+" ?" for c in view["selected"] if c.get("confidence") not in CONFIRMED]
        values = {
            "champion": ((champion["name"] + (" ?" if view["api_stale"] and not self.args.demo else "")) if champion else "—") + (" · SIMULAÇÃO" if self.args.demo else ""),
            "selected": "\n".join(confirmed),
            "uncertain": "\n".join(uncertain),
            "pending": "Confira as cartas com TAB e o mouse" if view.get("validation_pending") and view.get("panel") != "present" else "",
            "legend": LEGEND if self.legend_visible(view.get("match_key")) else "",
        }
        if any(self.widgets[key].cget("text") != value for key, value in values.items()) or \
                not self.widgets["champion"].winfo_manager():
            # Empty lines leave the panel instead of holding blank space; repack keeps the order.
            for key, value in values.items():
                self.widgets[key].configure(text=value)
                self.widgets[key].pack_forget()
            for key, value in values.items():
                if value or key == "champion":
                    self.widgets[key].pack(fill="x", pady=(0, 3))
        self.root.update_idletasks()
        height = min(max(100, self.frame_widget.winfo_reqheight()), max(100, self.root.winfo_screenheight() - 60))
        if height != self.panel_height:
            self.panel_height = height
            self.root.geometry(f"{self.panel_width}x{height}{self.root.winfo_x():+d}{self.root.winfo_y():+d}")

    def reload_arena_if_applied(self):
        """A new Arena pack was switched in (only with League closed): re-open it on next use."""
        updates = self.arena_updates
        if updates is None or updates.applied == self.arena_applied:
            return
        self.arena_applied = updates.applied
        panel, self.arena_panel = self.arena_panel, None
        with self.lock:
            self.arena_name_index = False
            self.arena_names_epoch = getattr(self, "arena_names_epoch", 0) + 1
        self.arena_failed = False
        if panel is not None:
            try:
                panel.close()
            except Exception:
                pass

    def reload_data(self):
        """Launcher switched to a new data pack between matches: re-read what the overlay shows."""
        old = self.source_cards
        self.source_cards = SourceCards(ROOT,log=self.log)
        old.close()
        self.catalog = json.loads(resource(ROOT,'champions.json','research/champion-snapshots/champion-catalog.json').read_text(encoding="utf-8"))["champions"]
        rows = json.loads(resource(ROOT,'augments-ptbr.json','research/public-snapshots/opgg-augments-ptbr.json').read_text(encoding="utf-8"))["data"]
        self.labels = {row["id"]: row["name"] for row in rows}
        self.names = load_names(ROOT)
        with self.lock:
            self.arena_name_index = False
            self.arena_names_epoch = getattr(self, "arena_names_epoch", 0) + 1
        self.source_drawn = [None]*MAX_SLOTS
        pack = active_pack(ROOT, verify_files=False)
        self.log("data_pack_applied", generation=pack[1]["generation"] if pack else None)

    def close(self):
        self.stop.set()
        self.source_cards.close()
        collector = getattr(self,"collector",None)
        if collector is not None:
            collector.ocr_session.close()
        self.hotkeys.close()
        try:
            if self.arena_panel is not None:
                self.arena_panel.close()
        finally:
            self.root.destroy()

    def run_loop(self):
        try:
            self.root.mainloop()
        finally:
            self.stop.set()
            self.events.close()


def main():
    set_app_id()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Clearly labeled visual preview; no game reads")
    parser.add_argument("--demo-four", action="store_true", help="With --demo: preview the four-card panel")
    parser.add_argument("--launcher-demo", action="store_true", help="Preview pre-game with simulated selection; no game reads")
    parser.add_argument("--stop", action="store_true", help="Request that existing debug windows exit")
    parser.add_argument("--seconds", type=float, default=0, help="Optional auto-exit duration")
    parser.add_argument("--x", type=int, default=15)
    parser.add_argument("--y", type=int, default=30)
    args = parser.parse_args()
    if args.launcher_demo:
        from tools.launcher.window import preview
        preview()
        return
    local = local_root(ROOT)/'debug-overlay'
    local.mkdir(parents=True, exist_ok=True)
    if args.stop:
        (local / "stop.request").touch()
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes, kernel.CreateMutexW.restype = [W.LPVOID, W.BOOL, W.LPCWSTR], W.HANDLE
    ctypes.set_last_error(0)
    mutex = kernel.CreateMutexW(None, False, "Local\\MayhemDebugOverlay" + ("Preview" if args.demo else ""))
    if ctypes.get_last_error() == 183:
        if not args.demo:
            (local/'show.request').touch()
        kernel.CloseHandle.argtypes = [W.HANDLE]
        kernel.CloseHandle(mutex)
        return
    try:
        DebugApp(args).run_loop()
    except Exception:
        with (local / "startup-error.log").open("a", encoding="utf-8") as log:
            traceback.print_exc(file=log)
        raise
    finally:
        kernel.CloseHandle.argtypes = [W.HANDLE]
        kernel.CloseHandle(mutex)


if __name__ == "__main__":
    main()
