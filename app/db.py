import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS membres (
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, nom TEXT NOT NULL, supprime INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, membre_id INTEGER NOT NULL, cree TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS liens_connexion (token TEXT PRIMARY KEY, email TEXT NOT NULL, expire TEXT NOT NULL, utilise INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS espaces (
  id INTEGER PRIMARY KEY, nom TEXT NOT NULL, charte TEXT NOT NULL DEFAULT '',
  duree_tour_h REAL NOT NULL DEFAULT 168, quorum_pct REAL NOT NULL DEFAULT 50,
  dernier_appel_h REAL NOT NULL DEFAULT 72, soutiens_ressenti INTEGER NOT NULL DEFAULT 2,
  description TEXT NOT NULL DEFAULT '', themes TEXT NOT NULL DEFAULT '', ouvert_aux_liens INTEGER NOT NULL DEFAULT 0
);
-- Liaison entre deux espaces : demandée par l'espace A, acceptée par l'espace B.
-- statut : demande, active, refusee, rompue (rompue = annulée par le demandeur ou terminée par l'un des deux).
CREATE TABLE IF NOT EXISTS liaisons (
  id INTEGER PRIMARY KEY, espace_a INTEGER NOT NULL, espace_b INTEGER NOT NULL, demandeur_id INTEGER NOT NULL,
  message TEXT NOT NULL DEFAULT '', statut TEXT NOT NULL, cree TEXT NOT NULL, decide TEXT
);
CREATE TABLE IF NOT EXISTS adhesions (
  id INTEGER PRIMARY KEY, espace_id INTEGER NOT NULL, membre_id INTEGER NOT NULL, role TEXT NOT NULL,
  UNIQUE (espace_id, membre_id)
);
CREATE TABLE IF NOT EXISTS propositions (
  id INTEGER PRIMARY KEY, espace_id INTEGER NOT NULL, auteur_id INTEGER NOT NULL, titre TEXT NOT NULL,
  statut TEXT NOT NULL, type_probleme TEXT, version_courante INTEGER NOT NULL DEFAULT 1,
  a_clarifier INTEGER NOT NULL DEFAULT 0, suspendue INTEGER NOT NULL DEFAULT 0,
  dernier_appel_fin TEXT, cree TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
  id INTEGER PRIMARY KEY, proposition_id INTEGER NOT NULL, numero INTEGER NOT NULL, texte TEXT NOT NULL, date TEXT NOT NULL
);
-- Les positions ne sont jamais modifiées : on ajoute une ligne à chaque changement.
CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY, proposition_id INTEGER NOT NULL, version_num INTEGER NOT NULL, membre_id INTEGER NOT NULL,
  valeur TEXT NOT NULL, decompte INTEGER NOT NULL DEFAULT 1, date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tours (
  id INTEGER PRIMARY KEY, proposition_id INTEGER NOT NULL, numero INTEGER NOT NULL, camp_prioritaire TEXT NOT NULL,
  membres_prioritaires TEXT NOT NULL DEFAULT '[]', debut TEXT NOT NULL, fin TEXT NOT NULL, clos INTEGER NOT NULL DEFAULT 0,
  nb_arguments INTEGER NOT NULL DEFAULT 0, nb_positions INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS essentiel (tour_id INTEGER NOT NULL, membre_id INTEGER NOT NULL, PRIMARY KEY (tour_id, membre_id));
CREATE TABLE IF NOT EXISTS arguments (
  id INTEGER PRIMARY KEY, proposition_id INTEGER NOT NULL, auteur_id INTEGER NOT NULL, camp TEXT NOT NULL,
  texte TEXT NOT NULL, masque INTEGER NOT NULL DEFAULT 0, motif_masque TEXT, regroupe_dans INTEGER,
  tour_id INTEGER, date TEXT NOT NULL, supprime INTEGER NOT NULL DEFAULT 0, modifie_le TEXT
);
CREATE TABLE IF NOT EXISTS reponses (
  id INTEGER PRIMARY KEY, argument_id INTEGER NOT NULL, auteur_id INTEGER NOT NULL, texte TEXT NOT NULL,
  contestee INTEGER NOT NULL DEFAULT 0, date TEXT NOT NULL, supprime INTEGER NOT NULL DEFAULT 0, modifie_le TEXT
);
-- Anciennes versions d'un message modifié par son auteur. Elles restent lisibles de tous, pour que les réponses
-- gardent leur sens ; elles sont effacées si l'auteur supprime son message.
CREATE TABLE IF NOT EXISTS historique_textes (
  id INTEGER PRIMARY KEY, type TEXT NOT NULL, cible_id INTEGER NOT NULL, texte TEXT NOT NULL, date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ralliements (argument_id INTEGER NOT NULL, membre_id INTEGER NOT NULL, PRIMARY KEY (argument_id, membre_id));
CREATE TABLE IF NOT EXISTS regroupements (
  id INTEGER PRIMARY KEY, argument_id INTEGER NOT NULL, dans_id INTEGER NOT NULL,
  accord_auteur INTEGER NOT NULL DEFAULT 0, accord_cible INTEGER NOT NULL DEFAULT 0, applique INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS freins (
  id INTEGER PRIMARY KEY, proposition_id INTEGER NOT NULL, auteur_id INTEGER NOT NULL, type TEXT NOT NULL,
  motif TEXT NOT NULL, argument_id INTEGER, statut TEXT NOT NULL, suite TEXT, date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS soutiens (frein_id INTEGER NOT NULL, membre_id INTEGER NOT NULL, PRIMARY KEY (frein_id, membre_id));
CREATE TABLE IF NOT EXISTS clarifications (
  id INTEGER PRIMARY KEY, proposition_id INTEGER NOT NULL, membre_id INTEGER NOT NULL, animateur_id INTEGER NOT NULL,
  issue TEXT, date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clarification_notes (
  id INTEGER PRIMARY KEY, clarification_id INTEGER NOT NULL, auteur_id INTEGER NOT NULL, type TEXT NOT NULL,
  texte TEXT NOT NULL, date TEXT NOT NULL
);
-- Journal en ajout seul : jamais de UPDATE ni de DELETE sur cette table.
CREATE TABLE IF NOT EXISTS evenements (
  id INTEGER PRIMARY KEY, espace_id INTEGER NOT NULL, proposition_id INTEGER, type TEXT NOT NULL,
  auteur_id INTEGER, cible TEXT, donnees TEXT NOT NULL DEFAULT '{}', date TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS journal_sans_update BEFORE UPDATE ON evenements BEGIN SELECT RAISE(ABORT, 'journal en ajout seul'); END;
CREATE TRIGGER IF NOT EXISTS journal_sans_delete BEFORE DELETE ON evenements BEGIN SELECT RAISE(ABORT, 'journal en ajout seul'); END;
CREATE TABLE IF NOT EXISTS courriels (
  id INTEGER PRIMARY KEY, destinataire TEXT NOT NULL, sujet TEXT NOT NULL, corps TEXT NOT NULL, date TEXT NOT NULL, envoye INTEGER NOT NULL DEFAULT 0
);
"""


def db_path():
    return os.environ.get("PCL_DB", "pcl.sqlite3")


def connect(path=None):
    conn = sqlite3.connect(path or db_path(), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init(path=None):
    conn = connect(path)
    conn.executescript(SCHEMA)
    # Bases créées avant l'annuaire ou avant la modification des propos : on ajoute les colonnes manquantes.
    ajouts = {
        "espaces": (("description", "TEXT NOT NULL DEFAULT ''"), ("themes", "TEXT NOT NULL DEFAULT ''"), ("ouvert_aux_liens", "INTEGER NOT NULL DEFAULT 0")),
        "arguments": (("supprime", "INTEGER NOT NULL DEFAULT 0"), ("modifie_le", "TEXT")),
        "reponses": (("supprime", "INTEGER NOT NULL DEFAULT 0"), ("modifie_le", "TEXT")),
    }
    for table, colonnes_voulues in ajouts.items():
        colonnes = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for nom, defn in colonnes_voulues:
            if nom not in colonnes:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {nom} {defn}")
    conn.commit()
    conn.close()
