from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest

from app.modules.functions.ontology_sdk import OntologyEditBuilder


def edits(*, minutes=20, proposed="C", seen=None, direct_open=True, via_open=True):
    bus = {"position": "M", "junction": "M", "terminus": "B", "via_stop": "C",
           "direct_minutes": minutes, "via_first": 2, "via_remaining": 2,
           "direct_lane": "开放" if direct_open else "封闭", "via_open": "开放" if via_open else "封闭"}
    sdk = SimpleNamespace(get_object=lambda kind, key: bus, edit=OntologyEditBuilder())
    source = Path(__file__).resolve().parents[1] / "seeds/examples/park_junction/verify_choice.py"
    verify = run_path(str(source), init_globals={"ont": sdk})["verify_park_bus_junction"]
    proposal = {"at": "M", "nextStop": proposed, "directMinutes": minutes if seen is None else seen,
                "viaMinutes": 4, "directOpen": direct_open, "viaOpen": via_open}
    batch = verify("TEST-BUS", proposal)["edits"]
    assert len(batch) == 1 and batch[0]["target"] == "TEST-BUS" and batch[0]["obj"] == "ParkSimBus"
    return batch[0]["values"]


@pytest.mark.parametrize(("minutes", "candidate"), [(1, "B"), (20, "C"), (4, "B"), (4, "C")])
def test_current_minimum_can_move(minutes, candidate):
    values = edits(minutes=minutes, proposed=candidate)
    assert (values["position"], values["decision_state"], values["gap_minutes"]) == (candidate, "已核验", 0)


@pytest.mark.parametrize("args", [{"seen": 1}, {"via_open": False}, {"proposed": "D"},
                                   {"direct_open": False, "via_open": False}, {"proposed": "B"}])
def test_stale_closed_unknown_and_more_expensive_choices_cannot_move(args):
    values = edits(**args)
    assert "position" not in values
    assert values["decision_state"] != "已核验"
