import pytest
from fastapi.testclient import TestClient

from app import service as s
from app.main import app
from tests.conftest import T0, heures
from tests.test_api import connecter


@pytest.fixture
def deux_groupes(monde):
    """Le groupe de test (admin : a) et un second groupe « Collectif voisins » (admin : x)."""
    m = monde
    m.ids["x"] = s._membre_par_email(m.db, "x@y.org", T0)["id"]
    m.eid2 = s.creer_espace(m.db, m.ids["x"], "Collectif voisins", "", T0)
    s.regler_parametres(m.db, m.ids["a"], m.eid, {"description": "Association de quartier", "themes": "Quartier, Mobilité ; quartier", "ouvert_aux_liens": True}, T0)
    s.regler_parametres(m.db, m.ids["x"], m.eid2, {"description": "Voisins qui s'organisent", "themes": "mobilité, logement", "ouvert_aux_liens": True}, T0)
    m.db.commit()
    return m


def test_l_annuaire_ne_montre_que_les_groupes_volontaires(monde):
    m = monde
    assert s.annuaire(m.db, m.ids["a"]) == []  # personne ne s'est inscrit
    with pytest.raises(s.RegleError) as e:
        s.regler_parametres(m.db, m.ids["a"], m.eid, {"ouvert_aux_liens": True}, T0)  # sans description
    assert "Décrivez" in e.value.regle
    s.regler_parametres(m.db, m.ids["a"], m.eid, {"description": "Association de quartier", "ouvert_aux_liens": True}, T0)
    assert [g["nom"] for g in s.annuaire(m.db, m.ids["b"])] == ["Association pilote"]
    s.regler_parametres(m.db, m.ids["a"], m.eid, {"ouvert_aux_liens": False}, T0)
    assert s.annuaire(m.db, m.ids["b"]) == []


def test_recherche_par_texte_et_par_theme_sans_voir_les_personnes(deux_groupes):
    m = deux_groupes
    tous = s.annuaire(m.db, m.ids["a"], espace_id=m.eid)
    assert [g["nom"] for g in tous] == ["Collectif voisins"]  # pas son propre groupe
    assert tous[0]["themes"] == ["mobilité", "logement"] and tous[0]["nb_membres"] == 1
    assert "x@y.org" not in str(tous)
    assert s.annuaire(m.db, m.ids["a"], m.eid, q="VOISINS")
    assert s.annuaire(m.db, m.ids["a"], m.eid, theme="logement")
    assert s.annuaire(m.db, m.ids["a"], m.eid, theme="musique") == []
    assert {t["theme"]: t["groupes"] for t in s.themes_annuaire(m.db)}["mobilité"] == 2
    # Les thèmes sont normalisés : doublons et majuscules disparaissent.
    assert s.espace_de(m.db, m.eid)["themes"] == "quartier,mobilité"


def test_demande_acceptation_et_journal_des_deux_groupes(deux_groupes):
    m = deux_groupes
    with pytest.raises(s.RegleError) as e:
        s.demander_liaison(m.db, m.ids["b"], m.eid, m.eid2, "Bonjour", heures(1))  # b n'est pas administrateur
    assert e.value.http == 403
    lid = s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid2, "Nous aimerions échanger sur la mobilité.", heures(1))
    assert s.annuaire(m.db, m.ids["a"], m.eid)[0]["etat"] == "demande_envoyee"
    assert s.annuaire(m.db, m.ids["x"], m.eid2)[0]["etat"] == "demande_recue"
    # Le message n'est lu que par les administrateurs du groupe sollicité.
    assert s.liaisons(m.db, m.ids["x"], m.eid2)["demandes_recues"][0]["message"].startswith("Nous aimerions")
    assert s.liaisons(m.db, m.ids["b"], m.eid)["demandes_envoyees"] == []  # un simple membre ne voit pas les demandes
    mails = [c["destinataire"] for c in m.db.execute("SELECT destinataire FROM courriels WHERE sujet LIKE 'Demande de lien%'")]
    assert mails == ["x@y.org"]
    # Seul le groupe sollicité répond.
    with pytest.raises(s.RegleError) as e:
        s.repondre_liaison(m.db, m.ids["a"], lid, True, heures(2))
    assert e.value.http == 403
    s.repondre_liaison(m.db, m.ids["x"], lid, True, heures(2))
    assert [l["groupe"]["nom"] for l in s.liaisons(m.db, m.ids["c"], m.eid)["liees"]] == ["Collectif voisins"]  # tout membre voit les liens
    assert [l["groupe"]["nom"] for l in s.liaisons(m.db, m.ids["x"], m.eid2)["liees"]] == ["Association pilote"]
    for membre, eid in ((m.ids["d"], m.eid), (m.ids["x"], m.eid2)):
        types = [e["type"] for e in s.journal(m.db, membre, eid)]
        assert "liaison_acceptee" in types


def test_refus_doublons_et_demande_inverse(deux_groupes):
    m = deux_groupes
    lid = s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid2, "", heures(1))
    with pytest.raises(s.RegleError, match="déjà en attente"):
        s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid2, "", heures(2))
    with pytest.raises(s.RegleError, match="acceptez sa demande"):
        s.demander_liaison(m.db, m.ids["x"], m.eid2, m.eid, "", heures(2))
    s.repondre_liaison(m.db, m.ids["x"], lid, False, heures(3))
    assert s.liaisons(m.db, m.ids["a"], m.eid)["liees"] == []
    with pytest.raises(s.RegleError, match="déjà reçu une réponse"):
        s.repondre_liaison(m.db, m.ids["x"], lid, True, heures(4))
    # Après un refus, une nouvelle demande reste possible.
    s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid2, "On réessaie ?", heures(5))


def test_on_ne_demande_pas_un_lien_a_un_groupe_ferme_ou_a_soi(deux_groupes):
    m = deux_groupes
    with pytest.raises(s.RegleError):
        s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid, "", heures(1))
    s.regler_parametres(m.db, m.ids["x"], m.eid2, {"ouvert_aux_liens": False}, heures(1))
    with pytest.raises(s.RegleError, match="pas ouvert"):
        s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid2, "", heures(2))


def test_l_un_ou_l_autre_groupe_peut_rompre_et_on_peut_se_relier(deux_groupes):
    m = deux_groupes
    lid = s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid2, "", heures(1))
    with pytest.raises(s.RegleError, match="se refuse"):
        s.rompre_liaison(m.db, m.ids["x"], lid, heures(2))  # la demande reçue se refuse, elle ne s'annule pas
    s.repondre_liaison(m.db, m.ids["x"], lid, True, heures(2))
    with pytest.raises(s.RegleError) as e:
        s.rompre_liaison(m.db, m.ids["b"], lid, heures(3))  # simple membre
    assert e.value.http == 403
    s.rompre_liaison(m.db, m.ids["x"], lid, heures(3))  # le groupe sollicité met fin au lien
    assert s.liaisons(m.db, m.ids["a"], m.eid)["liees"] == []
    assert any(e["type"] == "liaison_rompue" for e in s.journal(m.db, m.ids["a"], m.eid))
    s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid2, "", heures(4))  # on peut se relier


def test_annulation_d_une_demande_par_le_demandeur(deux_groupes):
    m = deux_groupes
    lid = s.demander_liaison(m.db, m.ids["a"], m.eid, m.eid2, "", heures(1))
    s.rompre_liaison(m.db, m.ids["a"], lid, heures(2))
    assert s.liaisons(m.db, m.ids["x"], m.eid2)["demandes_recues"] == []
    assert any(e["type"] == "liaison_annulee" for e in s.journal(m.db, m.ids["x"], m.eid2))


def test_parcours_par_l_api(deux_groupes):
    m = deux_groupes
    c = TestClient(app)
    a, x, b = connecter(c, "a@x.org"), connecter(c, "x@y.org"), connecter(c, "b@x.org")
    r = c.get(f"/annuaire?espace_id={m.eid}&q=voisins", headers=b)
    assert r.status_code == 200 and r.json()[0]["id"] == m.eid2
    assert c.get("/annuaire").status_code == 401
    r = c.post(f"/espaces/{m.eid}/liaisons", headers=b, json={"cible_id": m.eid2})
    assert r.status_code == 403 and "administrateur" in r.json()["regle"]
    lid = c.post(f"/espaces/{m.eid}/liaisons", headers=a, json={"cible_id": m.eid2, "message": "Bonjour"}).json()["id"]
    assert c.post(f"/liaisons/{lid}/reponse", headers=x, json={"accepter": True}).status_code == 200
    assert c.get(f"/espaces/{m.eid}/liaisons", headers=b).json()["liees"][0]["groupe"]["nom"] == "Collectif voisins"
    assert c.delete(f"/liaisons/{lid}", headers=a).status_code == 200
    assert c.get(f"/espaces/{m.eid}/liaisons", headers=b).json()["liees"] == []
    assert c.get("/annuaire/themes", headers=b).json()[0]["theme"] == "mobilité"
