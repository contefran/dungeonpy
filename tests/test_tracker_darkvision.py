"""The tracker's Darkvision controls, without opening a window: the form
elements are stand-ins that remember what they were last told."""

import pytest

from Core.combatant import Combatant
from Core.server import GameServer
from Core.tracker import Tracker


class FakeElement:
    def __init__(self):
        self.value = None
        self.disabled = None

    def update(self, value=None, disabled=None, **_):
        if value is not None:
            self.value = value
        if disabled is not None:
            self.disabled = disabled

    def get(self):
        return self.value


class FakeWindow(dict):
    def __missing__(self, key):
        self[key] = FakeElement()
        return self[key]

    def refresh(self):
        pass


@pytest.fixture
def tracker():
    server = GameServer(snapshot_interval=0)
    server.combatants = [
        Combatant("Elf", 10, darkvision=True, sight_radius=24),
        Combatant("Human", 9),
    ]
    sent = []
    t = Tracker(server, submit=sent.append)
    t.window = FakeWindow()
    t.refresh_table = lambda *args, **kwargs: None  # needs the real table widget
    t.sent = sent
    return t


def form(tracker):
    w = tracker.window
    return {
        "darkvision": w["-DARKVISION-"].value,
        "range": w["-CHAR_SIGHT-"].value,
        "range_greyed": w["-CHAR_SIGHT-"].disabled,
        "default": w["-CHAR_SIGHT_DEFAULT-"].value,
        "default_greyed": w["-CHAR_SIGHT_DEFAULT-"].disabled,
    }


def test_form_shows_a_character_with_darkvision_and_its_own_range(tracker):
    tracker._show_combatant(tracker.server.combatants[0])
    assert form(tracker) == {
        "darkvision": True, "range": 24, "range_greyed": False,
        "default": False, "default_greyed": False,
    }


def test_form_greys_the_range_out_for_a_character_without_darkvision(tracker):
    tracker._show_combatant(tracker.server.combatants[1])
    assert form(tracker) == {
        "darkvision": False, "range": 12, "range_greyed": True,
        "default": True, "default_greyed": True,
    }


def test_with_darkvision_and_the_default_range_only_the_slider_is_greyed(tracker):
    tracker._show_char_sight(None, True)
    assert form(tracker)["range_greyed"] is True  # it mirrors the default
    assert form(tracker)["default_greyed"] is False
    assert form(tracker)["range"] == tracker.server.visibility_radius


def test_clearing_the_form_unticks_darkvision(tracker):
    tracker._show_combatant(tracker.server.combatants[0])
    tracker._clear_form()
    assert form(tracker)["darkvision"] is False


def test_ticking_darkvision_applies_at_once_to_the_selected_combatant(tracker):
    tracker._selected_index = 1
    tracker._show_combatant(tracker.server.combatants[1])
    values = {"-DARKVISION-": True, "-CHAR_SIGHT_DEFAULT-": True, "-CHAR_SIGHT-": 12}
    tracker.handle_event("-DARKVISION-", values, "")
    assert tracker.sent == [
        {"action": "update_combatant", "name": "Human", "fields": {"darkvision": True}}
    ]
    assert form(tracker)["default_greyed"] is False  # the range can now be set

    tracker.sent.clear()
    values["-DARKVISION-"] = False
    tracker.handle_event("-DARKVISION-", values, "")
    assert tracker.sent[0]["fields"] == {"darkvision": False}
    assert form(tracker)["range_greyed"] is True


def test_ticking_darkvision_with_nobody_selected_only_changes_the_form(tracker):
    values = {"-DARKVISION-": True, "-CHAR_SIGHT_DEFAULT-": True, "-CHAR_SIGHT-": 12}
    tracker.handle_event("-DARKVISION-", values, "")
    assert tracker.sent == []
    assert form(tracker)["darkvision"] is True


def test_the_default_range_moving_does_not_untick_darkvision(tracker):
    tracker._show_char_sight(None, True)
    tracker.server.visibility_radius = 7
    tracker._sync_default_sight_ui()
    assert form(tracker)["darkvision"] is True
    assert form(tracker)["range"] == 7


# ----------------------------------------------------- True Sight range


def ts_slider(tracker):
    slider = tracker.window["-TRUE_SIGHT_RANGE-"]
    return slider.value, slider.disabled


def test_true_sight_slider_is_in_use_only_with_the_condition(tracker):
    elf, human = tracker.server.combatants
    elf.conditions = ["True Sight"]
    elf.true_sight_radius = 9
    tracker._show_combatant(elf)
    assert ts_slider(tracker) == (9, False)
    tracker._show_combatant(human)
    assert ts_slider(tracker) == (24, True)  # the standard range, greyed out


def test_ticking_true_sight_brings_the_slider_to_life(tracker):
    tracker._selected_index = 1
    tracker._show_combatant(tracker.server.combatants[1])
    values = {f"-COND_{c}-": False for c in tracker.condition_list}
    values["-COND_True Sight-"] = False  # unticking: no duration is asked
    tracker.window["-TRUE_SIGHT_RANGE-"].disabled = False
    tracker.handle_event("-COND_True Sight-", values, "")
    assert ts_slider(tracker)[1] is True
    assert tracker.sent[0]["fields"]["conditions"] == []


def test_moving_the_true_sight_slider_applies_at_once(tracker):
    tracker._selected_index = 0
    tracker.handle_event("-TRUE_SIGHT_RANGE-", {"-TRUE_SIGHT_RANGE-": 15.0}, "")
    assert tracker.sent == [
        {"action": "update_combatant", "name": "Elf", "fields": {"true_sight_radius": 15}}
    ]


def test_with_nobody_selected_the_true_sight_controls_only_change_the_form(tracker):
    tracker.handle_event("-COND_True Sight-", {"-COND_True Sight-": True}, "")
    assert ts_slider(tracker)[1] is False
    tracker.handle_event("-TRUE_SIGHT_RANGE-", {"-TRUE_SIGHT_RANGE-": 15.0}, "")
    assert tracker.sent == []


def test_a_condition_that_ends_on_its_own_is_unticked_in_the_form(tracker):
    elf = tracker.server.combatants[0]
    elf.conditions = ["True Sight", "Prone"]
    tracker._selected_index = 0
    tracker._show_combatant(elf)
    assert tracker.window["-COND_True Sight-"].value is True

    elf.conditions = ["Prone"]  # the server ended it: its duration ran out
    tracker._apply_server_event(
        {"type": "event", "action": "combatant_updated", "combatant": elf.to_dict()}
    )
    assert tracker.window["-COND_True Sight-"].value is False
    assert tracker.window["-COND_Prone-"].value is True
    assert ts_slider(tracker)[1] is True  # and its range is greyed out again


def test_an_update_to_another_combatant_leaves_the_form_alone(tracker):
    elf, human = tracker.server.combatants
    tracker._selected_index = 0
    tracker._show_combatant(elf)
    tracker.window["-COND_Prone-"].value = "typed by the DM"
    tracker._apply_server_event(
        {"type": "event", "action": "combatant_updated", "combatant": human.to_dict()}
    )
    assert tracker.window["-COND_Prone-"].value == "typed by the DM"


# --------------------------------------------------------- carried light


def test_the_form_shows_the_light_a_combatant_carries(tracker):
    elf, human = tracker.server.combatants
    elf.carried_light = 8
    tracker._show_combatant(elf)
    assert tracker.window["-CARRIED_LIGHT-"].value == 8
    tracker._show_combatant(human)
    assert tracker.window["-CARRIED_LIGHT-"].value == 0
    tracker._show_combatant(elf)
    tracker._clear_form()
    assert tracker.window["-CARRIED_LIGHT-"].value == 0


def test_moving_the_carried_light_slider_applies_at_once(tracker):
    tracker._selected_index = 1
    tracker.handle_event("-CARRIED_LIGHT-", {"-CARRIED_LIGHT-": 12.0}, "")
    assert tracker.sent == [
        {"action": "update_combatant", "name": "Human", "fields": {"carried_light": 12}}
    ]
    tracker.sent.clear()
    tracker._selected_index = None
    tracker.handle_event("-CARRIED_LIGHT-", {"-CARRIED_LIGHT-": 12.0}, "")
    assert tracker.sent == []  # nobody selected: it waits for "Add New"
