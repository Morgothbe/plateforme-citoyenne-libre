from app import rules


def rep(a, d, indecis=0, non=0):
    return {"accord": a, "desaccord": d, "indecis": indecis, "non_decomptes": non, "ont_pris_position": a + d + non}


def test_camp_prioritaire_est_le_moins_nombreux():
    assert rules.camp_prioritaire(rep(5, 2)) == "desaccord"
    assert rules.camp_prioritaire(rep(2, 5)) == "accord"


def test_egalite_les_opposants_parlent_d_abord():
    assert rules.camp_prioritaire(rep(3, 3)) == "desaccord"


def test_camp_vide_tour_ouvert_a_tous():
    assert rules.camp_prioritaire(rep(4, 0)) == "tous"
    assert rules.camp_prioritaire(rep(0, 0)) == "tous"


def test_unanimite_demande_un_seul_camp_et_le_quorum():
    assert rules.unanimite(rep(3, 0), nb_membres=5, quorum_pct=50)
    assert not rules.unanimite(rep(2, 0), nb_membres=5, quorum_pct=50)  # quorum = 3
    assert not rules.unanimite(rep(3, 1), nb_membres=5, quorum_pct=50)
    assert not rules.unanimite(rep(0, 0), nb_membres=5, quorum_pct=0)


def test_refus_non_decomptes_sont_exclus_mais_comptent_pour_le_quorum():
    r = rules.repartition({1: ("accord", 1), 2: ("accord", 1), 3: ("desaccord", 0)})
    assert r["desaccord"] == 0 and r["non_decomptes"] == 1 and r["ont_pris_position"] == 3
    assert rules.unanimite(r, nb_membres=5, quorum_pct=50)


def test_issue_unanimite():
    assert rules.issue_unanimite(rep(3, 0)) == "adoptee"
    assert rules.issue_unanimite(rep(0, 3)) == "rejetee"
    assert rules.issue_unanimite(rep(2, 1)) is None
