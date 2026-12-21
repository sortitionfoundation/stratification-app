# noqa: INP001
# ABOUTME: Integration tests running a full CSV selection through script.py's CSVHandler.
# ABOUTME: Uses the real sortition-algorithms library and solver; only the browser side of eel is replaced.

import csv
import io
from collections import Counter, defaultdict
from pathlib import Path

import eel
import pytest

import script

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FEATURES_CSV = (FIXTURES_DIR / "features.csv").read_text(encoding="utf-8")
CANDIDATES_CSV = (FIXTURES_DIR / "candidates.csv").read_text(encoding="utf-8")

# These match the columns in fixtures/candidates.csv
SETTINGS_TOML = """
id_column = "nationbuilder_id"
check_same_address = true
check_same_address_columns = ["primary_address1", "primary_zip"]
max_attempts = 100
columns_to_keep = [
    "first_name",
    "last_name",
    "mobile_number",
    "email",
    "primary_address1",
    "primary_address2",
    "primary_city",
    "primary_zip",
]
selection_algorithm = "maximin"
solver_backend = "highspy"
random_number_seed = 42
"""

# The functions script.py calls on the JavaScript side. eel only creates these
# once eel.init() has scanned the web folder and a browser is connected.
EEL_JS_FUNCTIONS = [
    "disable_csv_run_button",
    "enable_csv_remaining_download",
    "enable_csv_run_button",
    "enable_csv_selected_download",
    "enable_csv_selection_content",
    "set_csv_panel_size",
    "update_csv_features_output_area",
    "update_csv_selection_output_area",
    "update_csv_selection_range",
    "update_detailed_log_messages_area",
]


@pytest.fixture
def js_calls(monkeypatch):
    """Record every call script.py makes to the browser, keyed by function name."""
    calls: dict[str, list[tuple]] = defaultdict(list)

    def recorder(name):
        def record(*args):
            calls[name].append(args)

        return record

    for name in EEL_JS_FUNCTIONS:
        monkeypatch.setattr(eel, name, recorder(name), raising=False)
    return calls


@pytest.fixture
def settings_path(tmp_path, monkeypatch):
    path = tmp_path / "sf_stratification_settings.toml"
    path.write_text(SETTINGS_TOML, encoding="utf-8")
    monkeypatch.setattr(script, "DEFAULT_SETTINGS_PATH", path)
    return path


@pytest.fixture
def gui_log(monkeypatch):
    log = script.GuiLog()
    monkeypatch.setattr(script, "gui_log", log)
    return log


@pytest.fixture
def handler(monkeypatch, js_calls, settings_path, gui_log):
    """A CSVHandler with fresh global state, so tests do not leak into each other."""
    monkeypatch.setattr(script, "settings_holder", script.SettingsHolder())
    return script.CSVHandler()


def read_csv(contents: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(contents)))


def log_text(gui_log, section) -> str:
    return "\n".join(gui_log.lines[section])


def load_everything(handler, panel_size: str) -> None:
    handler.add_feature_content(FEATURES_CSV)
    handler.add_people_content(CANDIDATES_CSV)
    handler.update_panel_size(panel_size)


def test_loading_features_reports_the_selection_range(handler, js_calls):
    handler.add_feature_content(FEATURES_CSV)

    assert handler.features is not None
    assert js_calls["enable_csv_selection_content"] == [()]
    # the binding constraint is geo_bucket, whose minimums sum to 22, and Gender, whose maximums sum to 24
    assert js_calls["update_csv_selection_range"] == [(22, 24)]


def test_loading_people_enables_the_run_button_once_panel_size_is_set(
    handler,
    js_calls,
    gui_log,
):
    handler.add_feature_content(FEATURES_CSV)
    handler.add_people_content(CANDIDATES_CSV)

    assert handler.people is not None
    assert handler.people.count == 150
    assert "Loaded 150 people." in log_text(gui_log, script.LogType.CSV_SELECTION)
    assert js_calls["disable_csv_run_button"]
    assert not js_calls["enable_csv_run_button"]

    handler.update_panel_size("22")

    assert js_calls["enable_csv_run_button"] == [()]


@pytest.mark.parametrize("test_selection", [False, True])
def test_selection_produces_a_panel_that_meets_the_targets(
    handler,
    js_calls,
    gui_log,
    test_selection,
):
    load_everything(handler, "22")

    handler.run_selection(test_selection=test_selection)

    detailed_log = log_text(gui_log, script.LogType.DETAILED_LOG)
    assert "Unexpected error" not in detailed_log
    assert "No panels written" not in detailed_log

    [(selected_contents, selected_name)] = js_calls["enable_csv_selected_download"]
    [(remaining_contents, remaining_name)] = js_calls["enable_csv_remaining_download"]
    assert selected_name == "selected.csv"
    assert remaining_name == "remaining.csv"

    selected = read_csv(selected_contents)
    remaining = read_csv(remaining_contents)
    assert len(selected) == 22

    selected_ids = {row["nationbuilder_id"] for row in selected}
    remaining_ids = {row["nationbuilder_id"] for row in remaining}
    assert len(selected_ids) == 22
    assert selected_ids.isdisjoint(remaining_ids)
    # every candidate has a unique address, so nobody is dropped from remaining
    assert len(selected_ids | remaining_ids) == 150

    # every selected row is the candidate's real data, not just their id
    candidates = {row["nationbuilder_id"]: row for row in read_csv(CANDIDATES_CSV)}
    for row in selected:
        assert row["email"] == candidates[row["nationbuilder_id"]]["email"]

    for feature_row in read_csv(FEATURES_CSV):
        feature, value = feature_row["feature"], feature_row["value"]
        count = Counter(row[feature] for row in selected)[value]
        assert int(feature_row["min"]) <= count <= int(feature_row["max"]), (feature, value, count)


def test_impossible_panel_size_writes_no_panel(handler, js_calls, gui_log):
    # more than the 24 the Gender maximums allow
    load_everything(handler, "30")

    handler.run_selection(test_selection=False)

    assert not js_calls["enable_csv_selected_download"]
    assert not js_calls["enable_csv_remaining_download"]
    detailed_log = log_text(gui_log, script.LogType.DETAILED_LOG)
    assert "The number of people to select (30) is out of the range" in detailed_log
    assert "No panels written to CSV, process ended." in detailed_log


def test_missing_settings_file_is_created_with_defaults(handler, settings_path, gui_log):
    settings_path.unlink()

    handler.add_feature_content(FEATURES_CSV)

    assert settings_path.is_file()
    assert 'id_column = "nationbuilder_id"' in settings_path.read_text(encoding="utf-8")
    assert str(settings_path) in log_text(gui_log, script.LogType.CSV_FEATURES)
    assert handler.features is not None
