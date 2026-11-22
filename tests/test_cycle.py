import json

import pytest

from app import service as s
from tests.conftest import heures, proposition_ouverte


def statut(m, pid):
    return s.proposition_de(m.db, pid)["statut"]


def prop(m, pid):
    return s.proposition_de(m.db, pid)


def test_adoption_sans_opposition(monde):
    m = monde
    pid = proposition_ouverte(m)
    assert statut(m, pid) == "deliberation"
    # L'auteur est d'accord par défaut ; le premier tour est ouvert à tous (le camp prioritaire est vide).
    assert s.tour_ouvert(m.db, pid)["camp_prioritaire"] == "tous"
    s.prendre_position(m.db, m.ids["b"], pid, "accord", heures(1))
    assert statut(m, pid) == "deliberation"  # quorum (3 sur 5) pas encore atteint
    s.prendre_position(m.db, m.ids["c"], pid, "accord", heures(2))
    assert statut(m, pid) == "dernier_appel"
    s.tick(m.db, heures(2 + 71))
    assert statut(m, pid) == "dernier_appel"
    s.tick(m.db, heures(2 + 73))
    assert statut(m, pid) == "adoptee"


def test_opposition_pendant_le_dernier_appel_relance_un_tour(monde):
    m = monde
    pid = proposition_ouverte(m)
    for n in "bc":
        s.prendre_position(m.db, m.ids[n], pid, "accord", heures(1))
    assert statut(m, pid) == "dernier_appel"
    s.prendre_position(m.db, m.ids["d"], pid, "desaccord", heures(5))
    assert statut(m, pid) == "deliberation"
    t = s.tour_ouvert(m.db, pid)
    assert t["camp_prioritaire"] == "desaccord"
    assert json.loads(t["membres_prioritaires"]) == [m.ids["d"]]


def test_seul_le_camp_prioritaire_ouvre_un_argument(monde):
    m = monde
    pid = proposition_ouverte(m)
    s.prendre_position(m.db, m.ids["b"], pid, "accord", heures(1))
    s.prendre_position(m.db, m.ids["c"], pid, "desaccord", heures(1))
    s.prendre_position(m.db, m.ids["d"], pid, "accord", heures(1))
    # Tour 1 : ouvert à tous. Il se termine, les camps sont recalculés : 3 accords contre 1 désaccord.
    s.tick(m.db, heures(24 * 8))
    t = s.tour_ouvert(m.db, pid)
    assert t["numero"] == 2 and t["camp_prioritaire"] == "desaccord"
    with pytest.raises(s.RegleError) as e:
        s.publier_argument(m.db, m.ids["b"], pid, "Je trouve que c'est bien", heures(24 * 8 + 1))
    assert e.value.http == 403 and "camp prioritaire" in e.value.regle
    aid = s.publier_argument(m.db, m.ids["c"], pid, "19h est trop tôt pour celles qui travaillent", heures(24 * 8 + 1))
    # L'autre camp répond mais n'ouvre pas d'argument.
    s.repondre(m.db, m.ids["b"], aid, "On peut prévoir un visio pour elles", heures(24 * 8 + 2))
    vue = s.carte_arguments(m.db, m.ids["b"], pid)["arguments"][0]
    assert vue["statut"] == "repondu" and vue["camp"] == "desaccord"
    # L'auteur de l'argument indique que la réponse ne le convainc pas.
    s.contester_reponse(m.db, m.ids["c"], vue["reponses"][0]["id"], True, heures(24 * 8 + 3))
    assert s.carte_arguments(m.db, m.ids["b"], pid)["arguments"][0]["statut"] == "reponse_contestee"


def test_le_tour_se_termine_quand_le_camp_prioritaire_a_dit_l_essentiel(monde):
    m = monde
    pid = proposition_ouverte(m)
    s.prendre_position(m.db, m.ids["b"], pid, "accord", heures(1))
    s.prendre_position(m.db, m.ids["c"], pid, "desaccord", heures(1))
    s.tick(m.db, heures(24 * 8))
    t1 = s.tour_ouvert(m.db, pid)["id"]
    s.publier_argument(m.db, m.ids["c"], pid, "Un argument", heures(24 * 8 + 1))
    with pytest.raises(s.RegleError):
        s.fin_de_parole(m.db, m.ids["b"], pid, heures(24 * 8 + 2))  # b n'est pas du camp prioritaire
    s.fin_de_parole(m.db, m.ids["c"], pid, heures(24 * 8 + 3))
    nouveau = s.tour_ouvert(m.db, pid)
    assert nouveau["id"] != t1 and nouveau["numero"] == 3


def test_tour_sans_rien_marque_a_clarifier_puis_constat_et_contestation(monde):
    m = monde
    pid = proposition_ouverte(m)
    for n, v in (("b", "accord"), ("c", "desaccord")):
        s.prendre_position(m.db, m.ids[n], pid, v, heures(1))
    s.tick(m.db, heures(24 * 8))  # tour 1 : des positions ont changé
    assert not prop(m, pid)["a_clarifier"]
    s.tick(m.db, heures(24 * 16))  # tour 2 : rien du tout
    assert prop(m, pid)["a_clarifier"]
    # Un animateur ne traite pas une clarification qui le concerne.
    with pytest.raises(s.RegleError) as e:
        s.ouvrir_clarification(m.db, m.ids["e"], pid, m.ids["e"], heures(24 * 16 + 1))
    assert e.value.http == 403
    cid = s.ouvrir_clarification(m.db, m.ids["e"], pid, m.ids["c"], heures(24 * 16 + 1))
    s.ajouter_note(m.db, m.ids["e"], cid, "note", "Échange téléphonique : c'est surtout l'horaire des enfants.", heures(24 * 16 + 2))
    # Sans reformulation soumise à la personne, aucun constat.
    with pytest.raises(s.RegleError) as e:
        s.enregistrer_constat(m.db, m.ids["e"], cid, "Motif", heures(24 * 16 + 3))
    assert "reformulation" in e.value.regle
    s.ajouter_note(m.db, m.ids["e"], cid, "reformulation", "Et si la réunion démarrait à 19h30 ?", heures(24 * 16 + 4))
    s.enregistrer_constat(m.db, m.ids["e"], cid, "Refus maintenu malgré deux reformulations, sans argument nouveau", heures(24 * 16 + 5))
    # Le refus n'est plus décompté : a, b d'accord + c non décompté, quorum atteint → dernier appel.
    assert statut(m, pid) == "dernier_appel"
    assert any(e["type"] == "constat" and e["cible"] for e in s.journal(m.db, m.ids["d"], m.eid))
    # c conteste en tirant un frein : sa position redevient décomptée et la délibération reprend.
    s.tirer_frein(m.db, m.ids["c"], pid, "argument", "", heures(24 * 16 + 6), "Le constat est prématuré, voici pourquoi…")
    assert statut(m, pid) == "deliberation"
    assert s.ma_position(m.db, m.ids["c"], prop(m, pid)) == ("desaccord", 1)


def test_frein_danger_suspend_une_decision_adoptee(monde):
    m = monde
    pid = proposition_ouverte(m)
    for n in "bc":
        s.prendre_position(m.db, m.ids[n], pid, "accord", heures(1))
    s.tick(m.db, heures(100))
    assert statut(m, pid) == "adoptee"
    s.tirer_frein(m.db, m.ids["d"], pid, "danger", "La salle de 19h n'est pas accessible aux personnes à mobilité réduite.", heures(101))
    p = prop(m, pid)
    assert p["statut"] == "deliberation" and p["suspendue"]
    types = [e["type"] for e in s.journal(m.db, m.ids["a"], m.eid, pid)]
    assert "decision_suspendue" in types and "frein_tire" in types
    # Le premier tour appartient à celui qui a tiré le frein.
    assert s.j_ai_la_parole(m.db, m.ids["d"], p)
    assert not s.j_ai_la_parole(m.db, m.ids["b"], p)
    with pytest.raises(s.RegleError):
        s.publier_argument(m.db, m.ids["b"], pid, "Autre chose", heures(102))
    # Et pas de dernier appel tant que la proposition est suspendue.
    s.prendre_position(m.db, m.ids["d"], pid, "accord", heures(103))
    assert statut(m, pid) == "deliberation"


def test_frein_ressenti_demande_des_soutiens(monde):
    m = monde
    pid = proposition_ouverte(m)
    for n in "bc":
        s.prendre_position(m.db, m.ids[n], pid, "accord", heures(1))
    assert statut(m, pid) == "dernier_appel"
    fid = s.tirer_frein(m.db, m.ids["d"], pid, "ressenti", "Je me sens mis devant le fait accompli.", heures(2))
    assert statut(m, pid) == "dernier_appel"  # pas encore effectif
    with pytest.raises(s.RegleError):
        s.soutenir_frein(m.db, m.ids["d"], fid, heures(3))  # pas son propre frein
    s.soutenir_frein(m.db, m.ids["b"], fid, heures(3))
    assert statut(m, pid) == "dernier_appel"
    s.soutenir_frein(m.db, m.ids["c"], fid, heures(4))  # 2 soutiens : effectif
    assert statut(m, pid) == "deliberation"
    assert s.j_ai_la_parole(m.db, m.ids["d"], prop(m, pid)) and s.j_ai_la_parole(m.db, m.ids["c"], prop(m, pid))


def test_nouvelle_version_remet_les_positions_a_confirmer(monde):
    m = monde
    pid = proposition_ouverte(m)
    s.prendre_position(m.db, m.ids["b"], pid, "accord", heures(1))
    with pytest.raises(s.RegleError) as e:
        s.nouvelle_version(m.db, m.ids["b"], pid, "Mon texte", heures(2))
    assert e.value.http == 403
    s.nouvelle_version(m.db, m.ids["a"], pid, "Réunions à 19h30.", heures(2))
    p = prop(m, pid)
    assert p["version_courante"] == 2
    assert s.ma_position(m.db, m.ids["b"], p) is None  # à confirmer
    assert s.ma_position(m.db, m.ids["a"], p)[0] == "accord"  # l'auteur reste d'accord
    assert s.vue_proposition(m.db, m.ids["b"], pid)["repartition"]["accord"] == 1


def test_qualification_par_un_animateur(monde):
    m = monde
    pid = s.creer_proposition(m.db, m.ids["b"], m.eid, "Titre", "Texte", heures(0))
    s.publier(m.db, m.ids["b"], pid, None, heures(0))
    assert statut(m, pid) == "a_qualifier"
    with pytest.raises(s.RegleError):
        s.qualifier(m.db, m.ids["c"], pid, "valeurs", heures(1))
    s.qualifier(m.db, m.ids["e"], pid, "valeurs", heures(1))
    assert statut(m, pid) == "deliberation"


def test_regroupement_demande_l_accord_des_deux_auteurs(monde):
    m = monde
    pid = proposition_ouverte(m)
    s.prendre_position(m.db, m.ids["b"], pid, "accord", heures(1))
    a1 = s.publier_argument(m.db, m.ids["a"], pid, "Plus tôt, c'est mieux", heures(1))
    a2 = s.publier_argument(m.db, m.ids["b"], pid, "Commencer plus tôt aide", heures(1))
    with pytest.raises(s.RegleError):
        s.proposer_regroupement(m.db, m.ids["b"], a2, a1, heures(2))  # pas animateur
    gid = s.proposer_regroupement(m.db, m.ids["e"], a2, a1, heures(2))
    s.accord_regroupement(m.db, m.ids["a"], gid, heures(3))
    assert len(s.carte_arguments(m.db, m.ids["a"], pid)["arguments"]) == 2  # pas encore
    s.accord_regroupement(m.db, m.ids["b"], gid, heures(4))
    assert len(s.carte_arguments(m.db, m.ids["a"], pid)["arguments"]) == 1


def test_journal_en_ajout_seul_et_positions_secretes(monde):
    m = monde
    pid = proposition_ouverte(m)
    s.prendre_position(m.db, m.ids["b"], pid, "desaccord", heures(1))
    ev = [e for e in s.journal(m.db, m.ids["c"], m.eid, pid) if e["type"] == "position"]
    assert ev and all(e["auteur"] is None and "valeur" not in e["donnees"] for e in ev)
    with pytest.raises(Exception, match="ajout seul"):
        m.db.execute("UPDATE evenements SET type='x'")
    with pytest.raises(Exception, match="ajout seul"):
        m.db.execute("DELETE FROM evenements")


def test_replier_un_message_ne_le_supprime_pas(monde):
    m = monde
    pid = proposition_ouverte(m)
    aid = s.publier_argument(m.db, m.ids["a"], pid, "Texte contraire à la charte", heures(1))
    s.masquer_argument(m.db, m.ids["e"], aid, "Attaque personnelle", heures(2))
    a = s.carte_arguments(m.db, m.ids["b"], pid)["arguments"][0]
    # Le message est replié avec son motif, mais son texte reste lisible : seul l'auteur peut le retirer.
    assert a["masque"] and a["motif_masque"] == "Attaque personnelle" and a["texte"] == "Texte contraire à la charte"
    s.lever_masquage(m.db, m.ids["e"], aid, heures(3))
    assert not s.carte_arguments(m.db, m.ids["b"], pid)["arguments"][0]["masque"]


def test_effacement_anonymise_et_garde_le_journal(monde):
    m = monde
    pid = proposition_ouverte(m)
    s.prendre_position(m.db, m.ids["b"], pid, "accord", heures(1))
    aid = s.publier_argument(m.db, m.ids["b"], pid, "Un argument", heures(1))
    s.supprimer_compte(m.db, m.ids["b"], heures(2))
    assert s.carte_arguments(m.db, m.ids["a"], pid)["arguments"][0]["auteur"] == "Ancien membre"
    assert m.db.execute("SELECT COUNT(*) c FROM evenements WHERE auteur_id=?", (m.ids["b"],)).fetchone()["c"] > 0
    assert "b@x.org" not in json.dumps(s.administration(m.db, m.ids["a"], m.eid))


def test_roles_et_droits(monde):
    m = monde
    with pytest.raises(s.RegleError):
        s.inviter(m.db, m.ids["b"], m.eid, "z@x.org", [], heures(0))
    with pytest.raises(s.RegleError):
        s.animation(m.db, m.ids["b"], m.eid)
    with pytest.raises(s.RegleError):
        s.changer_roles(m.db, m.ids["a"], m.eid, m.ids["a"], ["animateur"], heures(0))  # dernier administrateur
