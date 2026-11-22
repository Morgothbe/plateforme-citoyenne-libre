import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["PCL_DEV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from app import db as database
from app import service as s

T0 = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)


def heures(h):
    return T0 + timedelta(hours=h)


@pytest.fixture
def monde(tmp_path):
    """Un espace de 5 membres : a (admin + animateur), b, c, d, e (animateur)."""
    path = str(tmp_path / "test.sqlite3")
    os.environ["PCL_DB"] = path
    database.init(path)
    db = database.connect(path)
    ids = {n: s._membre_par_email(db, f"{n}@x.org", T0)["id"] for n in "abcde"}
    eid = s.creer_espace(db, ids["a"], "Association pilote", "Charte", T0)
    s.changer_roles(db, ids["a"], eid, ids["a"], ["administrateur", "animateur"], T0)
    for n in "bcd":
        s.inviter(db, ids["a"], eid, f"{n}@x.org", [], T0)
    s.inviter(db, ids["a"], eid, "e@x.org", ["animateur"], T0)
    db.commit()

    class Monde:
        pass

    m = Monde()
    m.db, m.ids, m.eid, m.path = db, ids, eid, path
    yield m
    db.close()


def proposition_ouverte(m, auteur="a", t=T0):
    """Crée et publie une proposition ; l'animateur e la qualifie."""
    pid = s.creer_proposition(m.db, m.ids[auteur], m.eid, "Changer l'horaire des réunions", "Réunions à 19h au lieu de 20h.", t)
    s.publier(m.db, m.ids[auteur], pid, None, t)
    s.qualifier(m.db, m.ids["e"], pid, "intérêts", t)
    return pid
