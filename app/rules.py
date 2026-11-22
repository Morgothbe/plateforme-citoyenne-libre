"""Règles pures du cycle de délibération (aucun accès base de données).

Ce module traduit la spécification v1 : camps, camp prioritaire, unanimité, quorum.
"""
from math import ceil

ACCORD = "accord"
DESACCORD = "desaccord"
INDECIS = "indecis"
POSITIONS = (ACCORD, DESACCORD, INDECIS)

TOUS = "tous"  # tour ouvert : le camp prioritaire est vide, tout le monde peut argumenter


def repartition(positions):
    """positions : {membre_id: (valeur, decompte)} -> dict de compteurs.

    - accord / desaccord : participants décomptés
    - non_decomptes : refus constatés non décomptés (après clarification)
    - indecis : « pas encore décidé »
    - ont_pris_position : membres ayant pris position (accord ou désaccord), décomptés ou non
    """
    r = {ACCORD: 0, DESACCORD: 0, INDECIS: 0, "non_decomptes": 0, "ont_pris_position": 0}
    for valeur, decompte in positions.values():
        if valeur in (ACCORD, DESACCORD):
            r["ont_pris_position"] += 1
            if decompte:
                r[valeur] += 1
            else:
                r["non_decomptes"] += 1
        elif valeur == INDECIS:
            r[INDECIS] += 1
    return r


def camp_prioritaire(rep):
    """Le camp prioritaire est celui qui compte le moins de participants.

    En cas d'égalité, les opposants parlent d'abord : c'est la proposition qui doit convaincre.
    Si ce camp est vide, le tour est ouvert à tous.
    """
    a, d = rep[ACCORD], rep[DESACCORD]
    camp = DESACCORD if d <= a else ACCORD
    if rep[camp] == 0:
        return TOUS
    return camp


def quorum_atteint(rep, nb_membres, quorum_pct):
    requis = ceil(nb_membres * quorum_pct / 100)
    return rep["ont_pris_position"] >= requis


def unanimite(rep, nb_membres, quorum_pct):
    """Tous les participants décomptés sont dans le même camp, et le quorum est atteint."""
    a, d = rep[ACCORD], rep[DESACCORD]
    if a + d == 0:
        return False
    if a and d:
        return False
    return quorum_atteint(rep, nb_membres, quorum_pct)


def issue_unanimite(rep):
    """Issue d'un dernier appel resté unanime."""
    if rep[DESACCORD] == 0 and rep[ACCORD] > 0:
        return "adoptee"
    if rep[ACCORD] == 0 and rep[DESACCORD] > 0:
        return "rejetee"
    return None
