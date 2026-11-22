import json

import pytest
from fastapi.testclient import TestClient

from app import service as s
from app.main import app
from tests.conftest import heures, proposition_ouverte
from tests.test_api import connecter


def carte(m, pid, qui="d"):
    return s.carte_arguments(m.db, m.ids[qui], pid)["arguments"]


def debat(m):
    """Une proposition, un argument de b et une réponse de c."""
    pid = proposition_ouverte(m)
    s.prendre_position(m.db, m.ids["b"], pid, "accord", heures(1))
    aid = s.publier_argument(m.db, m.ids["b"], pid, "Premier texte", heures(1))
    rid = s.repondre(m.db, m.ids["c"], aid, "Une réponse de c", heures(2))
    return pid, aid, rid


@pytest.mark.parametrize("intrus", ["a", "c", "d", "e"])  # a : administrateur et animateur ; e : animateur
def test_personne_d_autre_que_l_auteur_ne_modifie_ni_ne_supprime(monde, intrus):
    m = monde
    pid, aid, rid = debat(m)
    for appel in (
        lambda: s.modifier_argument(m.db, m.ids[intrus], aid, "Texte falsifié", heures(3)),
        lambda: s.supprimer_argument(m.db, m.ids[intrus], aid, heures(3)),
    ):
        with pytest.raises(s.RegleError) as e:
            appel()
        assert e.value.http == 403 and "Seul l'auteur" in e.value.regle
    if intrus != "c":  # c est l'auteur de la réponse
        for appel in (
            lambda: s.modifier_reponse(m.db, m.ids[intrus], rid, "Réponse falsifiée", heures(3)),
            lambda: s.supprimer_reponse(m.db, m.ids[intrus], rid, heures(3)),
        ):
            with pytest.raises(s.RegleError) as e:
                appel()
            assert e.value.http == 403
    a = carte(m, pid)[0]
    assert a["texte"] == "Premier texte" and not a["supprime"] and not a["modifie_le"]
    if intrus != "c":
        assert a["reponses"][0]["texte"] == "Une réponse de c"


def test_l_auteur_modifie_et_l_ancien_texte_reste_lisible(monde):
    m = monde
    pid, aid, rid = debat(m)
    s.modifier_argument(m.db, m.ids["b"], aid, "Texte corrigé", heures(3))
    a = carte(m, pid)[0]
    assert a["texte"] == "Texte corrigé" and a["modifie_le"]
    assert [h["texte"] for h in a["historique"]] == ["Premier texte"]  # les réponses gardent leur sens
    s.modifier_argument(m.db, m.ids["b"], aid, "Texte corrigé deux fois", heures(4))
    assert [h["texte"] for h in carte(m, pid)[0]["historique"]] == ["Premier texte", "Texte corrigé"]
    assert any(e["type"] == "argument_modifie" and e["auteur"] for e in s.journal(m.db, m.ids["d"], m.eid, pid))
    # Le journal dit qu'il y a eu modification, sans recopier le texte.
    assert "Texte corrigé" not in json.dumps(s.journal(m.db, m.ids["d"], m.eid, pid))
    with pytest.raises(s.RegleError):
        s.modifier_argument(m.db, m.ids["b"], aid, "   ", heures(5))  # vide : il faut supprimer


def test_l_auteur_supprime_il_reste_une_mention_et_l_historique_disparait(monde):
    m = monde
    pid, aid, rid = debat(m)
    s.modifier_argument(m.db, m.ids["b"], aid, "Texte modifié", heures(3))
    s.supprimer_argument(m.db, m.ids["b"], aid, heures(4))
    a = carte(m, pid)[0]
    assert a["supprime"] and a["texte"] is None and a["historique"] == [] and a["auteur"] == "b"
    assert a["reponses"][0]["texte"] == "Une réponse de c"  # les réponses gardent leur contexte
    # Plus rien du texte nulle part en base, ni de ses anciennes versions.
    assert m.db.execute("SELECT texte FROM arguments WHERE id=?", (aid,)).fetchone()["texte"] == ""
    assert m.db.execute("SELECT COUNT(*) c FROM historique_textes").fetchone()["c"] == 0
    assert any(e["type"] == "argument_supprime" for e in s.journal(m.db, m.ids["d"], m.eid, pid))
    with pytest.raises(s.RegleError, match="supprimé"):
        s.repondre(m.db, m.ids["d"], aid, "Je réponds", heures(5))
    with pytest.raises(s.RegleError, match="supprimé"):
        s.rallier(m.db, m.ids["d"], aid, True, heures(5))
    with pytest.raises(s.RegleError, match="déjà supprimé"):
        s.supprimer_argument(m.db, m.ids["b"], aid, heures(6))
    # Sans réponse vivante, l'argument supprimé ne compte plus comme « répondu ».
    s.supprimer_reponse(m.db, m.ids["c"], rid, heures(6))
    assert carte(m, pid)[0]["reponses"][0]["supprime"] and carte(m, pid)[0]["statut"] == "sans_reponse"


def test_la_reponse_aussi_est_a_son_auteur(monde):
    m = monde
    pid, aid, rid = debat(m)
    s.modifier_reponse(m.db, m.ids["c"], rid, "Réponse corrigée", heures(3))
    r = carte(m, pid)[0]["reponses"][0]
    assert r["texte"] == "Réponse corrigée" and r["historique"][0]["texte"] == "Une réponse de c"
    s.supprimer_reponse(m.db, m.ids["c"], rid, heures(4))
    r = carte(m, pid)[0]["reponses"][0]
    assert r["supprime"] and r["texte"] is None and r["historique"] == []


def test_un_frein_argument_ne_copie_pas_le_texte_hors_de_l_argument(monde):
    m = monde
    pid = proposition_ouverte(m)
    for n in "bc":
        s.prendre_position(m.db, m.ids[n], pid, "accord", heures(1))
    s.tirer_frein(m.db, m.ids["d"], pid, "argument", "", heures(2), "Mon argument pour le frein")
    assert "Mon argument pour le frein" not in json.dumps(s.journal(m.db, m.ids["a"], m.eid, pid))
    assert s.vue_proposition(m.db, m.ids["a"], pid)["freins"][0]["motif"] == "Mon argument pour le frein"
    aid = carte(m, pid, "a")[0]["id"]
    s.modifier_argument(m.db, m.ids["d"], aid, "Argument reformulé", heures(3))
    assert s.vue_proposition(m.db, m.ids["a"], pid)["freins"][0]["motif"] == "Argument reformulé"
    s.supprimer_argument(m.db, m.ids["d"], aid, heures(4))
    assert s.vue_proposition(m.db, m.ids["a"], pid)["freins"][0]["motif"] == "(supprimé par son auteur)"


def test_l_effacement_du_compte_reste_possible_pour_son_proprietaire(monde):
    m = monde
    pid, aid, rid = debat(m)
    s.supprimer_compte(m.db, m.ids["b"], heures(3))
    assert carte(m, pid)[0]["auteur"] == "Ancien membre"
    with pytest.raises(s.RegleError):  # l'ancien membre n'a plus accès à l'espace
        s.modifier_argument(m.db, m.ids["b"], aid, "x", heures(4))


def test_parcours_par_l_api(monde):
    c = TestClient(app)
    hdr = {n: connecter(c, f"{n}@x.org") for n in "abce"}
    pid, aid, rid = debat(monde)
    monde.db.commit()
    assert c.put(f"/arguments/{aid}", headers=hdr["a"], json={"texte": "Falsifié"}).status_code == 403
    r = c.delete(f"/arguments/{aid}", headers=hdr["e"])
    assert r.status_code == 403 and "responsable de ses propos" in r.json()["regle"]
    assert c.put(f"/arguments/{aid}", headers=hdr["b"], json={"texte": "Corrigé"}).status_code == 200
    assert c.put(f"/reponses/{rid}", headers=hdr["b"], json={"texte": "x"}).status_code == 403
    assert c.delete(f"/reponses/{rid}", headers=hdr["c"]).status_code == 200
    arg = c.get(f"/propositions/{pid}/arguments", headers=hdr["a"]).json()["arguments"][0]
    assert arg["texte"] == "Corrigé" and arg["reponses"][0]["supprime"]
    assert c.delete(f"/arguments/{aid}", headers=hdr["b"]).status_code == 200
    assert c.delete(f"/arguments/{aid}/masquage", headers=hdr["e"]).status_code == 404  # rien à rétablir
