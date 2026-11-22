"""Cœur métier : toutes les règles de la spécification v1 sont appliquées ici, côté serveur.

Chaque action écrit un événement dans le journal (en ajout seul) et met à jour l'état courant.
Les fonctions lèvent `RegleError` avec la règle qui explique le refus.
"""
import json
import os
import secrets
import smtplib
from math import ceil
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from . import rules
from .rules import ACCORD, DESACCORD, INDECIS, TOUS

ROLES = ("membre", "animateur", "administrateur")
TYPES_FREIN = ("danger", "argument", "ressenti")
STATUTS_FREINABLES = ("deliberation", "dernier_appel", "adoptee", "rejetee")


class RegleError(Exception):
    def __init__(self, regle, http=409):
        super().__init__(regle)
        self.regle = regle
        self.http = http


def refus(regle):
    return RegleError(regle, 403)


def introuvable(quoi):
    return RegleError(f"{quoi} introuvable.", 404)


# ---------------------------------------------------------------- utilitaires

def maintenant():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.isoformat(timespec="seconds")


def lire_date(s):
    return datetime.fromisoformat(s)


def nom_membre(db, membre_id):
    r = db.execute("SELECT nom FROM membres WHERE id=?", (membre_id,)).fetchone()
    return r["nom"] if r else "Ancien membre"


def roles_de(db, espace_id, membre_id):
    r = db.execute("SELECT role FROM adhesions WHERE espace_id=? AND membre_id=?", (espace_id, membre_id)).fetchone()
    return set(r["role"].split(",")) if r else set()


def exiger_membre(db, espace_id, membre_id):
    roles = roles_de(db, espace_id, membre_id)
    if not roles:
        raise refus("Seuls les membres de l'espace peuvent faire cela.")
    return roles


def exiger_role(db, espace_id, membre_id, role, regle):
    if role not in exiger_membre(db, espace_id, membre_id):
        raise refus(regle)


def ids_membres(db, espace_id):
    return [r["membre_id"] for r in db.execute("SELECT membre_id FROM adhesions WHERE espace_id=?", (espace_id,))]


def espace_de(db, espace_id):
    e = db.execute("SELECT * FROM espaces WHERE id=?", (espace_id,)).fetchone()
    if not e:
        raise introuvable("Espace")
    return e


def proposition_de(db, pid):
    p = db.execute("SELECT * FROM propositions WHERE id=?", (pid,)).fetchone()
    if not p:
        raise introuvable("Proposition")
    return p


def recharger(db, pid):
    return proposition_de(db, pid)


def journaliser(db, espace_id, pid, type_, auteur=None, cible=None, donnees=None, now=None):
    db.execute(
        "INSERT INTO evenements (espace_id, proposition_id, type, auteur_id, cible, donnees, date) VALUES (?,?,?,?,?,?,?)",
        (espace_id, pid, type_, auteur, cible, json.dumps(donnees or {}, ensure_ascii=False), iso(now or maintenant())),
    )


def courriel(db, membre_ids, sujet, corps, now):
    for mid in set(membre_ids):
        m = db.execute("SELECT email, supprime FROM membres WHERE id=?", (mid,)).fetchone()
        if m and not m["supprime"]:
            db.execute("INSERT INTO courriels (destinataire, sujet, corps, date) VALUES (?,?,?,?)", (m["email"], sujet, corps, iso(now)))


def envoyer_courriels(db):
    """Envoie les courriels en attente par SMTP si configuré ; sinon ils restent dans la boîte d'envoi."""
    hote = os.environ.get("SMTP_HOST")
    if not hote:
        return 0
    n = 0
    with smtplib.SMTP(hote, int(os.environ.get("SMTP_PORT", "587"))) as s:
        if os.environ.get("SMTP_USER"):
            s.starttls()
            s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
        for c in db.execute("SELECT * FROM courriels WHERE envoye=0").fetchall():
            msg = EmailMessage()
            msg["From"] = os.environ.get("SMTP_FROM", "plateforme@localhost")
            msg["To"], msg["Subject"] = c["destinataire"], c["sujet"]
            msg.set_content(c["corps"])
            s.send_message(msg)
            db.execute("UPDATE courriels SET envoye=1 WHERE id=?", (c["id"],))
            n += 1
    return n


def lien_site(chemin=""):
    return os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/") + "/" + chemin


# ---------------------------------------------------------------- identité

def _membre_par_email(db, email, now):
    email = email.strip().lower()
    m = db.execute("SELECT * FROM membres WHERE email=?", (email,)).fetchone()
    if m:
        return m
    cur = db.execute("INSERT INTO membres (email, nom) VALUES (?,?)", (email, email.split("@")[0]))
    return db.execute("SELECT * FROM membres WHERE id=?", (cur.lastrowid,)).fetchone()


def demander_lien(db, email, now):
    """Envoie un lien de connexion à l'adresse : c'est la confirmation de l'e-mail."""
    email = (email or "").strip().lower()
    if "@" not in email or len(email) > 200:
        raise RegleError("Adresse e-mail invalide.", 422)
    token = secrets.token_urlsafe(24)
    db.execute("INSERT INTO liens_connexion (token, email, expire) VALUES (?,?,?)", (token, email, iso(now + timedelta(minutes=30))))
    lien = lien_site(f"#/connexion/{token}")
    m = db.execute("SELECT id FROM membres WHERE email=?", (email,)).fetchone()
    # Courriel mis dans la boîte d'envoi même pour une adresse inconnue.
    db.execute(
        "INSERT INTO courriels (destinataire, sujet, corps, date) VALUES (?,?,?,?)",
        (email, "Votre lien de connexion", f"Pour vous connecter (valable 30 minutes) : {lien}", iso(now)),
    )
    return token


def ouvrir_session(db, token, now):
    l = db.execute("SELECT * FROM liens_connexion WHERE token=?", (token,)).fetchone()
    if not l or l["utilise"] or lire_date(l["expire"]) < now:
        raise RegleError("Ce lien de connexion est invalide ou expiré.", 401)
    db.execute("UPDATE liens_connexion SET utilise=1 WHERE token=?", (token,))
    m = _membre_par_email(db, l["email"], now)
    if m["supprime"]:
        raise RegleError("Ce compte a été supprimé.", 401)
    st = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions (token, membre_id, cree) VALUES (?,?,?)", (st, m["id"], iso(now)))
    return st, m


def membre_de_session(db, token):
    r = db.execute("SELECT m.* FROM sessions s JOIN membres m ON m.id=s.membre_id WHERE s.token=? AND m.supprime=0", (token,)).fetchone()
    if not r:
        raise RegleError("Connexion requise.", 401)
    return r


def renommer(db, membre_id, nom):
    nom = (nom or "").strip()
    if not nom or len(nom) > 80:
        raise RegleError("Le nom affiché doit faire entre 1 et 80 caractères.", 422)
    db.execute("UPDATE membres SET nom=? WHERE id=?", (nom, membre_id))


def exporter_donnees(db, membre_id):
    m = db.execute("SELECT id, email, nom FROM membres WHERE id=?", (membre_id,)).fetchone()
    q = lambda sql: [dict(r) for r in db.execute(sql, (membre_id,)).fetchall()]
    return {
        "membre": dict(m),
        "adhesions": q("SELECT espace_id, role FROM adhesions WHERE membre_id=?"),
        "propositions": q("SELECT id, titre, statut, cree FROM propositions WHERE auteur_id=?"),
        "positions": q("SELECT proposition_id, version_num, valeur, decompte, date FROM positions WHERE membre_id=?"),
        "arguments": q("SELECT id, proposition_id, camp, texte, date FROM arguments WHERE auteur_id=?"),
        "reponses": q("SELECT id, argument_id, texte, date FROM reponses WHERE auteur_id=?"),
        "freins": q("SELECT id, proposition_id, type, motif, date FROM freins WHERE auteur_id=?"),
    }


def supprimer_compte(db, membre_id, now):
    """Effacement : données personnelles supprimées, messages anonymisés, trace des événements conservée."""
    db.execute("UPDATE membres SET nom='Ancien membre', email=?, supprime=1 WHERE id=?", (f"supprime-{membre_id}@invalide.local", membre_id))
    db.execute("DELETE FROM sessions WHERE membre_id=?", (membre_id,))
    db.execute("DELETE FROM adhesions WHERE membre_id=?", (membre_id,))


# ---------------------------------------------------------------- espaces et administration

def creer_espace(db, membre_id, nom, charte, now):
    nom = (nom or "").strip()
    if not nom:
        raise RegleError("Un espace doit avoir un nom.", 422)
    cur = db.execute("INSERT INTO espaces (nom, charte) VALUES (?,?)", (nom, charte or ""))
    eid = cur.lastrowid
    db.execute("INSERT INTO adhesions (espace_id, membre_id, role) VALUES (?,?,?)", (eid, membre_id, "membre,administrateur"))
    journaliser(db, eid, None, "espace_cree", membre_id, donnees={"nom": nom}, now=now)
    return eid


def definir_roles(roles):
    roles = {r for r in roles if r}
    if not roles <= set(ROLES):
        raise RegleError("Rôles possibles : membre, animateur, administrateur.", 422)
    roles.add("membre")
    return ",".join(sorted(roles))


def inviter(db, admin_id, espace_id, email, roles, now):
    exiger_role(db, espace_id, admin_id, "administrateur", "Seul un administrateur peut inviter des membres.")
    m = _membre_par_email(db, email, now)
    if db.execute("SELECT 1 FROM adhesions WHERE espace_id=? AND membre_id=?", (espace_id, m["id"])).fetchone():
        raise RegleError("Cette personne est déjà membre de l'espace.")
    db.execute("INSERT INTO adhesions (espace_id, membre_id, role) VALUES (?,?,?)", (espace_id, m["id"], definir_roles(roles)))
    esp = espace_de(db, espace_id)
    courriel(db, [m["id"]], f"Invitation à l'espace « {esp['nom']} »",
             f"Vous êtes invité·e à rejoindre l'espace « {esp['nom']} ». Connectez-vous avec cette adresse : {lien_site()}", now)
    journaliser(db, espace_id, None, "membre_invite", admin_id, cible=str(m["id"]), now=now)
    return m["id"]


def changer_roles(db, admin_id, espace_id, membre_id, roles, now):
    exiger_role(db, espace_id, admin_id, "administrateur", "Seul un administrateur peut désigner les animateurs.")
    if not roles_de(db, espace_id, membre_id):
        raise introuvable("Membre")
    nouveaux = definir_roles(roles)
    if "administrateur" not in nouveaux.split(",") and membre_id == admin_id:
        autres = db.execute("SELECT COUNT(*) c FROM adhesions WHERE espace_id=? AND role LIKE '%administrateur%' AND membre_id<>?", (espace_id, admin_id)).fetchone()["c"]
        if not autres:
            raise RegleError("Un espace doit garder au moins un administrateur.")
    db.execute("UPDATE adhesions SET role=? WHERE espace_id=? AND membre_id=?", (nouveaux, espace_id, membre_id))
    journaliser(db, espace_id, None, "roles_changes", admin_id, cible=str(membre_id), donnees={"roles": nouveaux}, now=now)


def retirer_membre(db, admin_id, espace_id, membre_id, now):
    exiger_role(db, espace_id, admin_id, "administrateur", "Seul un administrateur peut retirer des membres.")
    if "administrateur" in roles_de(db, espace_id, membre_id):
        autres = db.execute("SELECT COUNT(*) c FROM adhesions WHERE espace_id=? AND role LIKE '%administrateur%' AND membre_id<>?", (espace_id, membre_id)).fetchone()["c"]
        if not autres:
            raise RegleError("Un espace doit garder au moins un administrateur.")
    db.execute("DELETE FROM adhesions WHERE espace_id=? AND membre_id=?", (espace_id, membre_id))
    journaliser(db, espace_id, None, "membre_retire", admin_id, cible=str(membre_id), now=now)


def regler_parametres(db, admin_id, espace_id, p, now):
    exiger_role(db, espace_id, admin_id, "administrateur", "Seul un administrateur peut régler les paramètres de l'espace.")
    bornes = {"duree_tour_h": (0.01, 24 * 60), "quorum_pct": (0, 100), "dernier_appel_h": (0.01, 24 * 30), "soutiens_ressenti": (1, 50)}
    for cle, (lo, hi) in bornes.items():
        if p.get(cle) is not None:
            if not lo <= p[cle] <= hi:
                raise RegleError(f"{cle} doit être compris entre {lo} et {hi}.", 422)
            db.execute(f"UPDATE espaces SET {cle}=? WHERE id=?", (p[cle], espace_id))
    if p.get("nom"):
        db.execute("UPDATE espaces SET nom=? WHERE id=?", (p["nom"], espace_id))
    if p.get("charte") is not None:
        db.execute("UPDATE espaces SET charte=? WHERE id=?", (p["charte"], espace_id))
    if p.get("description") is not None:
        if len(p["description"]) > 500:
            raise RegleError("La description d'un groupe fait 500 caractères au plus.", 422)
        db.execute("UPDATE espaces SET description=? WHERE id=?", (p["description"].strip(), espace_id))
    if p.get("themes") is not None:
        db.execute("UPDATE espaces SET themes=? WHERE id=?", (normaliser_themes(p["themes"]), espace_id))
    if p.get("ouvert_aux_liens") is not None:
        if p["ouvert_aux_liens"] and not espace_de(db, espace_id)["description"].strip():
            raise RegleError("Décrivez votre groupe avant de le rendre visible dans l'annuaire : les autres groupes ne verront que son nom, sa description et ses thèmes.", 422)
        db.execute("UPDATE espaces SET ouvert_aux_liens=? WHERE id=?", (1 if p["ouvert_aux_liens"] else 0, espace_id))
    journaliser(db, espace_id, None, "parametres_changes", admin_id, donnees={k: v for k, v in p.items() if k not in ("charte", "description") and v is not None}, now=now)


# ---------------------------------------------------------------- positions, camps, tours

def positions_courantes(db, prop):
    """{membre_id: (valeur, decompte)} pour la version en cours, membres actuels de l'espace seulement."""
    actuels = set(ids_membres(db, prop["espace_id"]))
    pos = {}
    for r in db.execute("SELECT membre_id, valeur, decompte FROM positions WHERE proposition_id=? AND version_num=? ORDER BY id",
                        (prop["id"], prop["version_courante"])):
        if r["membre_id"] in actuels:
            pos[r["membre_id"]] = (r["valeur"], r["decompte"])
    return pos


def repartition_de(db, prop):
    return rules.repartition(positions_courantes(db, prop))


def tour_ouvert(db, pid):
    return db.execute("SELECT * FROM tours WHERE proposition_id=? AND clos=0 ORDER BY id DESC LIMIT 1", (pid,)).fetchone()


def ouvrir_tour(db, prop, now, prioritaires=None):
    esp = espace_de(db, prop["espace_id"])
    pos = positions_courantes(db, prop)
    if prioritaires:
        camp, membres = "frein", list(prioritaires)
    else:
        camp = rules.camp_prioritaire(rules.repartition(pos))
        membres = [m for m, (v, d) in pos.items() if v == camp and d] if camp != TOUS else []
    numero = db.execute("SELECT COUNT(*) c FROM tours WHERE proposition_id=?", (prop["id"],)).fetchone()["c"] + 1
    fin = now + timedelta(hours=esp["duree_tour_h"])
    cur = db.execute("INSERT INTO tours (proposition_id, numero, camp_prioritaire, membres_prioritaires, debut, fin) VALUES (?,?,?,?,?,?)",
                     (prop["id"], numero, camp, json.dumps(membres), iso(now), iso(fin)))
    journaliser(db, prop["espace_id"], prop["id"], "tour_ouvert", donnees={"numero": numero, "camp": camp}, now=now)
    destinataires = membres if membres else ids_membres(db, prop["espace_id"])
    sujet = "Vous avez la parole" if membres else "Un tour est ouvert à tous"
    courriel(db, destinataires, f"{sujet} : {prop['titre']}", f"{sujet} sur « {prop['titre']} » jusqu'au {iso(fin)}. {lien_site(f'#/proposition/{prop['id']}')}", now)
    return cur.lastrowid


def clore_tour_sans_suite(db, prop, now):
    t = tour_ouvert(db, prop["id"])
    if t:
        db.execute("UPDATE tours SET clos=1 WHERE id=?", (t["id"],))
        journaliser(db, prop["espace_id"], prop["id"], "tour_clos", donnees={"numero": t["numero"], "raison": "changement d'état"}, now=now)


def fermer_tour(db, prop, tour, now):
    db.execute("UPDATE tours SET clos=1 WHERE id=?", (tour["id"],))
    journaliser(db, prop["espace_id"], prop["id"], "tour_clos", donnees={"numero": tour["numero"]}, now=now)
    courriel(db, ids_membres(db, prop["espace_id"]), f"Fin de tour : {prop['titre']}",
             f"Le tour {tour['numero']} est terminé. {lien_site(f'#/proposition/{prop['id']}')}", now)
    db.execute("UPDATE propositions SET suspendue=0 WHERE id=?", (prop["id"],))
    # Un tour sans argument nouveau ni changement de position marque la proposition « à clarifier ».
    if tour["nb_arguments"] == 0 and tour["nb_positions"] == 0:
        db.execute("UPDATE propositions SET a_clarifier=1 WHERE id=?", (prop["id"],))
        journaliser(db, prop["espace_id"], prop["id"], "a_clarifier", donnees={"raison": "tour sans argument ni changement de position"}, now=now)
    evaluer(db, recharger(db, prop["id"]), now)


def unanimite_de(db, prop):
    esp = espace_de(db, prop["espace_id"])
    rep = repartition_de(db, prop)
    return rules.unanimite(rep, len(ids_membres(db, prop["espace_id"])), esp["quorum_pct"]), rep


def entrer_dernier_appel(db, prop, now):
    esp = espace_de(db, prop["espace_id"])
    clore_tour_sans_suite(db, prop, now)
    fin = now + timedelta(hours=esp["dernier_appel_h"])
    db.execute("UPDATE propositions SET statut='dernier_appel', dernier_appel_fin=? WHERE id=?", (iso(fin), prop["id"]))
    journaliser(db, prop["espace_id"], prop["id"], "dernier_appel", donnees={"fin": iso(fin)}, now=now)
    courriel(db, ids_membres(db, prop["espace_id"]), f"Dernier appel : {prop['titre']}",
             f"L'unanimité est atteinte. Sans opposition ni frein avant le {iso(fin)}, la proposition sera conclue. {lien_site(f'#/proposition/{prop['id']}')}", now)


def sortir_dernier_appel(db, prop, now, raison):
    db.execute("UPDATE propositions SET statut='deliberation', dernier_appel_fin=NULL WHERE id=?", (prop["id"],))
    journaliser(db, prop["espace_id"], prop["id"], "dernier_appel_interrompu", donnees={"raison": raison}, now=now)
    ouvrir_tour(db, recharger(db, prop["id"]), now)


def evaluer(db, prop, now):
    """Après un changement : unanimité → dernier appel ; sinon un tour est ouvert si aucun ne l'est."""
    if prop["statut"] != "deliberation" or prop["suspendue"]:
        return
    ok, _ = unanimite_de(db, prop)
    if ok:
        entrer_dernier_appel(db, prop, now)
    elif not tour_ouvert(db, prop["id"]):
        ouvrir_tour(db, prop, now)


def tick(db, now=None, espace_id=None):
    """Fait avancer les délais : fin des tours et fins de dernier appel. Appelé régulièrement."""
    now = now or maintenant()
    sql = "SELECT id FROM propositions WHERE statut IN ('deliberation','dernier_appel')"
    args = ()
    if espace_id is not None:
        sql, args = sql + " AND espace_id=?", (espace_id,)
    n = 0
    for r in db.execute(sql, args).fetchall():
        prop = recharger(db, r["id"])
        if prop["statut"] == "deliberation":
            t = tour_ouvert(db, prop["id"])
            if not t:
                evaluer(db, prop, now)
                continue
            membres = json.loads(t["membres_prioritaires"])
            dit = {x["membre_id"] for x in db.execute("SELECT membre_id FROM essentiel WHERE tour_id=?", (t["id"],))}
            if now >= lire_date(t["fin"]) or (membres and set(membres) <= dit):
                fermer_tour(db, prop, t, now)
                n += 1
        elif prop["statut"] == "dernier_appel" and now >= lire_date(prop["dernier_appel_fin"]):
            ok, rep = unanimite_de(db, prop)
            issue = rules.issue_unanimite(rep) if ok else None
            if issue:
                db.execute("UPDATE propositions SET statut=?, dernier_appel_fin=NULL WHERE id=?", (issue, prop["id"]))
                journaliser(db, prop["espace_id"], prop["id"], issue, donnees={"repartition": rep}, now=now)
                courriel(db, ids_membres(db, prop["espace_id"]), f"Proposition {'adoptée' if issue == 'adoptee' else 'rejetée'} : {prop['titre']}",
                         f"Le dernier appel s'est terminé sans opposition. {lien_site(f'#/proposition/{prop['id']}')}", now)
            else:
                sortir_dernier_appel(db, prop, now, "plus d'unanimité à la fin du délai")
            n += 1
    return n


# ---------------------------------------------------------------- propositions

def creer_proposition(db, membre_id, espace_id, titre, texte, now):
    exiger_membre(db, espace_id, membre_id)
    titre, texte = (titre or "").strip(), (texte or "").strip()
    if not titre or not texte:
        raise RegleError("Une proposition a besoin d'un titre et d'un texte.", 422)
    cur = db.execute("INSERT INTO propositions (espace_id, auteur_id, titre, statut, cree) VALUES (?,?,?,?,?)",
                     (espace_id, membre_id, titre, "brouillon", iso(now)))
    pid = cur.lastrowid
    db.execute("INSERT INTO versions (proposition_id, numero, texte, date) VALUES (?,?,?,?)", (pid, 1, texte, iso(now)))
    journaliser(db, espace_id, pid, "brouillon_cree", membre_id, now=now)
    return pid


def publier(db, membre_id, pid, type_probleme, now):
    prop = proposition_de(db, pid)
    if prop["auteur_id"] != membre_id:
        raise refus("Seul l'auteur peut publier sa proposition.")
    if prop["statut"] != "brouillon":
        raise RegleError("Seul un brouillon peut être publié.")
    roles = roles_de(db, prop["espace_id"], membre_id)
    journaliser(db, prop["espace_id"], pid, "publiee", membre_id, now=now)
    if "animateur" in roles and type_probleme:
        db.execute("UPDATE propositions SET statut='a_qualifier' WHERE id=?", (pid,))
        qualifier(db, membre_id, pid, type_probleme, now)
    else:
        db.execute("UPDATE propositions SET statut='a_qualifier' WHERE id=?", (pid,))
        anim = [r["membre_id"] for r in db.execute("SELECT membre_id FROM adhesions WHERE espace_id=? AND role LIKE '%animateur%'", (prop["espace_id"],))]
        courriel(db, anim, f"À qualifier : {prop['titre']}", f"Une proposition attend d'être qualifiée. {lien_site('#/animation')}", now)


def qualifier(db, membre_id, pid, type_probleme, now):
    prop = proposition_de(db, pid)
    exiger_role(db, prop["espace_id"], membre_id, "animateur", "Seul un animateur peut qualifier un problème à l'ouverture.")
    if prop["statut"] != "a_qualifier":
        raise RegleError("Cette proposition n'attend pas de qualification.")
    type_probleme = (type_probleme or "").strip()
    if not type_probleme:
        raise RegleError("Indiquez le type de problème.", 422)
    db.execute("UPDATE propositions SET statut='deliberation', type_probleme=? WHERE id=?", (type_probleme, pid))
    journaliser(db, prop["espace_id"], pid, "qualifiee", membre_id, donnees={"type_probleme": type_probleme}, now=now)
    # L'auteur est d'accord par défaut, sur la version en cours.
    db.execute("INSERT INTO positions (proposition_id, version_num, membre_id, valeur, date) VALUES (?,?,?,?,?)",
               (pid, prop["version_courante"], prop["auteur_id"], ACCORD, iso(now)))
    courriel(db, ids_membres(db, prop["espace_id"]), f"Nouvelle proposition : {prop['titre']}",
             f"La délibération est ouverte. Prenez position. {lien_site(f'#/proposition/{pid}')}", now)
    evaluer(db, recharger(db, pid), now)


def nouvelle_version(db, membre_id, pid, texte, now):
    prop = proposition_de(db, pid)
    if prop["auteur_id"] != membre_id:
        raise refus("Seul l'auteur publie une nouvelle version ; les autres membres proposent des changements sous forme d'arguments.")
    if prop["statut"] not in ("brouillon", "a_qualifier", "deliberation", "dernier_appel"):
        raise RegleError("Cette proposition est conclue : un frein est nécessaire pour la rouvrir.")
    texte = (texte or "").strip()
    if not texte:
        raise RegleError("Le texte de la version ne peut pas être vide.", 422)
    numero = prop["version_courante"] + 1
    db.execute("INSERT INTO versions (proposition_id, numero, texte, date) VALUES (?,?,?,?)", (pid, numero, texte, iso(now)))
    db.execute("UPDATE propositions SET version_courante=? WHERE id=?", (numero, pid))
    journaliser(db, prop["espace_id"], pid, "version", membre_id, donnees={"numero": numero}, now=now)
    if prop["statut"] in ("deliberation", "dernier_appel"):
        # Toutes les positions repartent « à confirmer » ; l'auteur reste d'accord par défaut.
        db.execute("INSERT INTO positions (proposition_id, version_num, membre_id, valeur, date) VALUES (?,?,?,?,?)",
                   (pid, numero, membre_id, ACCORD, iso(now)))
        courriel(db, ids_membres(db, prop["espace_id"]), f"Confirmez votre position : {prop['titre']}",
                 f"Une nouvelle version est publiée. {lien_site(f'#/proposition/{pid}')}", now)
        clore_tour_sans_suite(db, prop, now)
        db.execute("UPDATE propositions SET dernier_appel_fin=NULL, statut='deliberation', a_clarifier=0 WHERE id=?", (pid,))
        evaluer(db, recharger(db, pid), now)
    return numero


def retirer_proposition(db, membre_id, pid, now):
    prop = proposition_de(db, pid)
    if prop["auteur_id"] != membre_id:
        raise refus("Seul l'auteur peut retirer sa proposition.")
    if prop["statut"] not in ("brouillon", "a_qualifier", "deliberation", "dernier_appel"):
        raise RegleError("Cette proposition est déjà conclue.")
    clore_tour_sans_suite(db, prop, now)
    db.execute("UPDATE propositions SET statut='retiree', dernier_appel_fin=NULL WHERE id=?", (pid,))
    journaliser(db, prop["espace_id"], pid, "retiree", membre_id, now=now)


def prendre_position(db, membre_id, pid, valeur, now):
    prop = proposition_de(db, pid)
    exiger_membre(db, prop["espace_id"], membre_id)
    if valeur not in rules.POSITIONS:
        raise RegleError("Positions possibles : accord, desaccord, indecis.", 422)
    if prop["statut"] not in ("deliberation", "dernier_appel"):
        raise RegleError("On ne peut prendre position que pendant la délibération ou le dernier appel ; ensuite, tirez le frein.")
    avant = positions_courantes(db, prop).get(membre_id)
    if avant and avant[0] == valeur:
        return
    db.execute("INSERT INTO positions (proposition_id, version_num, membre_id, valeur, date) VALUES (?,?,?,?,?)",
               (pid, prop["version_courante"], membre_id, valeur, iso(now)))
    journaliser(db, prop["espace_id"], pid, "position", membre_id, donnees={"version": prop["version_courante"]}, now=now)
    t = tour_ouvert(db, pid)
    if t:
        db.execute("UPDATE tours SET nb_positions=nb_positions+1 WHERE id=?", (t["id"],))
    prop = recharger(db, pid)
    if prop["suspendue"]:
        return
    if prop["statut"] == "dernier_appel":
        ok, _ = unanimite_de(db, prop)
        if not ok:
            sortir_dernier_appel(db, prop, now, "une opposition est apparue pendant le dernier appel")
    else:
        evaluer(db, prop, now)


def ma_position(db, membre_id, prop):
    return positions_courantes(db, prop).get(membre_id)


def j_ai_la_parole(db, membre_id, prop, tour=None):
    tour = tour or tour_ouvert(db, prop["id"])
    if not tour or prop["statut"] != "deliberation":
        return False
    if tour["camp_prioritaire"] == TOUS:
        p = ma_position(db, membre_id, prop)
        return bool(p and p[0] in (ACCORD, DESACCORD))
    return membre_id in json.loads(tour["membres_prioritaires"])


def fin_de_parole(db, membre_id, pid, now):
    prop = proposition_de(db, pid)
    t = tour_ouvert(db, pid)
    if not t or prop["statut"] != "deliberation":
        raise RegleError("Aucun tour n'est en cours sur cette proposition.")
    if membre_id not in json.loads(t["membres_prioritaires"]):
        raise refus("Seuls les membres du camp prioritaire peuvent indiquer « J'ai dit l'essentiel ».")
    db.execute("INSERT OR IGNORE INTO essentiel (tour_id, membre_id) VALUES (?,?)", (t["id"], membre_id))
    journaliser(db, prop["espace_id"], pid, "essentiel", membre_id, now=now)
    tick(db, now, prop["espace_id"])


# ---------------------------------------------------------------- arguments

def publier_argument(db, membre_id, pid, texte, now):
    prop = proposition_de(db, pid)
    exiger_membre(db, prop["espace_id"], membre_id)
    texte = (texte or "").strip()
    if not texte:
        raise RegleError("Un argument ne peut pas être vide.", 422)
    if prop["statut"] != "deliberation":
        raise RegleError("On ne publie un argument que pendant la délibération ; pendant le dernier appel ou après, utilisez le frein ou changez de position.")
    t = tour_ouvert(db, pid)
    pos = ma_position(db, membre_id, prop)
    camp = pos[0] if pos and pos[0] in (ACCORD, DESACCORD) else None
    if t and t["camp_prioritaire"] == "frein":
        if membre_id not in json.loads(t["membres_prioritaires"]):
            raise refus("Seul le camp prioritaire peut ouvrir un argument pendant ce tour : ce tour appartient à la personne ou au groupe qui a tiré le frein.")
    elif t and t["camp_prioritaire"] != TOUS:
        if camp is None:
            raise RegleError("Prenez d'abord position (d'accord ou pas d'accord) pour ouvrir un argument.")
        if camp != t["camp_prioritaire"]:
            raise refus("Seul le camp prioritaire peut ouvrir un argument pendant ce tour ; vous pouvez répondre aux arguments existants ou poser des questions.")
    elif camp is None:
        raise RegleError("Prenez d'abord position (d'accord ou pas d'accord) pour ouvrir un argument.")
    return _creer_argument(db, prop, membre_id, camp or "neutre", texte, t, now)


def _creer_argument(db, prop, membre_id, camp, texte, tour, now):
    cur = db.execute("INSERT INTO arguments (proposition_id, auteur_id, camp, texte, tour_id, date) VALUES (?,?,?,?,?,?)",
                     (prop["id"], membre_id, camp, texte, tour["id"] if tour else None, iso(now)))
    if tour:
        db.execute("UPDATE tours SET nb_arguments=nb_arguments+1 WHERE id=?", (tour["id"],))
    journaliser(db, prop["espace_id"], prop["id"], "argument", membre_id, cible=str(cur.lastrowid), donnees={"camp": camp}, now=now)
    return cur.lastrowid


def repondre(db, membre_id, argument_id, texte, now):
    a = db.execute("SELECT * FROM arguments WHERE id=?", (argument_id,)).fetchone()
    if not a:
        raise introuvable("Argument")
    prop = proposition_de(db, a["proposition_id"])
    exiger_membre(db, prop["espace_id"], membre_id)
    if a["supprime"]:
        raise RegleError("Ce message a été supprimé par son auteur.")
    if a["masque"]:
        raise RegleError("Cet argument est replié par un animateur : on ne peut plus y répondre.")
    if prop["statut"] not in ("deliberation", "dernier_appel"):
        raise RegleError("On répond aux arguments pendant la délibération ou le dernier appel.")
    texte = (texte or "").strip()
    if not texte:
        raise RegleError("Une réponse ne peut pas être vide.", 422)
    cur = db.execute("INSERT INTO reponses (argument_id, auteur_id, texte, date) VALUES (?,?,?,?)", (argument_id, membre_id, texte, iso(now)))
    journaliser(db, prop["espace_id"], prop["id"], "reponse", membre_id, cible=str(argument_id), now=now)
    return cur.lastrowid


def contester_reponse(db, membre_id, reponse_id, contestee, now):
    r = db.execute("SELECT r.*, a.auteur_id AS auteur_argument, a.proposition_id FROM reponses r JOIN arguments a ON a.id=r.argument_id WHERE r.id=?", (reponse_id,)).fetchone()
    if not r:
        raise introuvable("Réponse")
    if r["auteur_argument"] != membre_id:
        raise refus("Seul l'auteur de l'argument peut indiquer que la réponse ne le convainc pas.")
    prop = proposition_de(db, r["proposition_id"])
    db.execute("UPDATE reponses SET contestee=? WHERE id=?", (1 if contestee else 0, reponse_id))
    journaliser(db, prop["espace_id"], prop["id"], "reponse_contestee" if contestee else "reponse_acceptee", membre_id, cible=str(reponse_id), now=now)


def rallier(db, membre_id, argument_id, actif, now):
    a = db.execute("SELECT * FROM arguments WHERE id=?", (argument_id,)).fetchone()
    if not a:
        raise introuvable("Argument")
    prop = proposition_de(db, a["proposition_id"])
    exiger_membre(db, prop["espace_id"], membre_id)
    if a["supprime"]:
        raise RegleError("Ce message a été supprimé par son auteur.")
    if a["auteur_id"] == membre_id:
        raise RegleError("Vous êtes déjà l'auteur de cet argument.")
    if actif:
        db.execute("INSERT OR IGNORE INTO ralliements (argument_id, membre_id) VALUES (?,?)", (argument_id, membre_id))
    else:
        db.execute("DELETE FROM ralliements WHERE argument_id=? AND membre_id=?", (argument_id, membre_id))
    journaliser(db, prop["espace_id"], prop["id"], "ralliement" if actif else "ralliement_retire", membre_id, cible=str(argument_id), now=now)


def masquer_argument(db, membre_id, argument_id, motif, now):
    a = db.execute("SELECT * FROM arguments WHERE id=?", (argument_id,)).fetchone()
    if not a:
        raise introuvable("Argument")
    prop = proposition_de(db, a["proposition_id"])
    exiger_role(db, prop["espace_id"], membre_id, "animateur", "Seul un animateur peut replier un message contraire à la charte.")
    motif = (motif or "").strip()
    if not motif:
        raise RegleError("Le motif du repli est obligatoire : il reste visible de tous.", 422)
    db.execute("UPDATE arguments SET masque=1, motif_masque=? WHERE id=?", (motif, argument_id))
    journaliser(db, prop["espace_id"], prop["id"], "argument_masque", membre_id, cible=str(argument_id), donnees={"motif": motif}, now=now)


def proposer_regroupement(db, membre_id, argument_id, dans_id, now):
    a = db.execute("SELECT * FROM arguments WHERE id=?", (argument_id,)).fetchone()
    b = db.execute("SELECT * FROM arguments WHERE id=?", (dans_id,)).fetchone()
    if not a or not b:
        raise introuvable("Argument")
    if a["proposition_id"] != b["proposition_id"] or a["id"] == b["id"]:
        raise RegleError("On ne regroupe que deux arguments différents d'une même proposition.")
    prop = proposition_de(db, a["proposition_id"])
    exiger_role(db, prop["espace_id"], membre_id, "animateur", "Seul un animateur peut proposer de regrouper des arguments identiques.")
    cur = db.execute("INSERT INTO regroupements (argument_id, dans_id) VALUES (?,?)", (argument_id, dans_id))
    journaliser(db, prop["espace_id"], prop["id"], "regroupement_propose", membre_id, cible=str(argument_id), donnees={"dans": dans_id}, now=now)
    courriel(db, [a["auteur_id"], b["auteur_id"]], f"Regroupement d'arguments à valider : {prop['titre']}",
             f"Un animateur propose de regrouper deux arguments identiques. Il faut l'accord de leurs auteurs. {lien_site(f'#/proposition/{prop['id']}')}", now)
    return cur.lastrowid


def accord_regroupement(db, membre_id, regroupement_id, now):
    g = db.execute("SELECT * FROM regroupements WHERE id=?", (regroupement_id,)).fetchone()
    if not g or g["applique"]:
        raise introuvable("Regroupement en attente")
    a = db.execute("SELECT * FROM arguments WHERE id=?", (g["argument_id"],)).fetchone()
    b = db.execute("SELECT * FROM arguments WHERE id=?", (g["dans_id"],)).fetchone()
    if membre_id not in (a["auteur_id"], b["auteur_id"]):
        raise refus("Seuls les auteurs des deux arguments peuvent accepter le regroupement.")
    if membre_id == a["auteur_id"]:
        db.execute("UPDATE regroupements SET accord_auteur=1 WHERE id=?", (regroupement_id,))
    if membre_id == b["auteur_id"]:
        db.execute("UPDATE regroupements SET accord_cible=1 WHERE id=?", (regroupement_id,))
    g = db.execute("SELECT * FROM regroupements WHERE id=?", (regroupement_id,)).fetchone()
    prop = proposition_de(db, a["proposition_id"])
    journaliser(db, prop["espace_id"], prop["id"], "regroupement_accord", membre_id, cible=str(regroupement_id), now=now)
    if g["accord_auteur"] and g["accord_cible"]:
        db.execute("UPDATE arguments SET regroupe_dans=? WHERE id=?", (g["dans_id"], g["argument_id"]))
        db.execute("UPDATE regroupements SET applique=1 WHERE id=?", (regroupement_id,))
        journaliser(db, prop["espace_id"], prop["id"], "regroupement_applique", cible=str(regroupement_id), now=now)


# ---------------------------------------------------------------- responsabilité des propos
#
# Seul l'auteur d'un message peut le modifier ou le supprimer : ni un animateur, ni un administrateur.
# - Modifier : l'ancien texte reste lisible dans l'historique (les réponses gardent leur sens) et le journal le note.
# - Supprimer : le texte et son historique sont effacés ; une mention « supprimé par son auteur » demeure, avec son nom.
# - Un animateur peut seulement replier un message contraire à la charte (motif visible) : le texte reste lisible.

REGLE_AUTEUR = "Seul l'auteur d'un message peut le modifier ou le supprimer : chacun est responsable de ses propos."


def _message_de_auteur(db, table, mid, membre_id):
    m = db.execute(f"SELECT * FROM {table} WHERE id=?", (mid,)).fetchone()
    if not m:
        raise introuvable("Message")
    if m["auteur_id"] != membre_id:
        raise refus(REGLE_AUTEUR)
    if m["supprime"]:
        raise RegleError("Ce message est déjà supprimé.")
    pid = m["proposition_id"] if table == "arguments" else db.execute("SELECT proposition_id FROM arguments WHERE id=?", (m["argument_id"],)).fetchone()["proposition_id"]
    prop = proposition_de(db, pid)
    exiger_membre(db, prop["espace_id"], membre_id)
    return m, prop


def _modifier(db, table, type_, membre_id, mid, texte, now):
    m, prop = _message_de_auteur(db, table, mid, membre_id)
    texte = (texte or "").strip()
    if not texte:
        raise RegleError("Un message ne peut pas être vide ; pour le retirer, supprimez-le.", 422)
    if texte == m["texte"]:
        return
    db.execute("INSERT INTO historique_textes (type, cible_id, texte, date) VALUES (?,?,?,?)", (type_, mid, m["texte"], m["modifie_le"] or m["date"]))
    db.execute(f"UPDATE {table} SET texte=?, modifie_le=? WHERE id=?", (texte, iso(now), mid))
    journaliser(db, prop["espace_id"], prop["id"], f"{type_}_modifie", membre_id, cible=str(mid), now=now)


def _supprimer(db, table, type_, membre_id, mid, now):
    m, prop = _message_de_auteur(db, table, mid, membre_id)
    db.execute(f"UPDATE {table} SET texte='', supprime=1 WHERE id=?", (mid,))
    db.execute("DELETE FROM historique_textes WHERE type=? AND cible_id=?", (type_, mid))
    journaliser(db, prop["espace_id"], prop["id"], f"{type_}_supprime", membre_id, cible=str(mid), now=now)


def modifier_argument(db, membre_id, aid, texte, now):
    _modifier(db, "arguments", "argument", membre_id, aid, texte, now)


def supprimer_argument(db, membre_id, aid, now):
    _supprimer(db, "arguments", "argument", membre_id, aid, now)


def modifier_reponse(db, membre_id, rid, texte, now):
    _modifier(db, "reponses", "reponse", membre_id, rid, texte, now)


def supprimer_reponse(db, membre_id, rid, now):
    _supprimer(db, "reponses", "reponse", membre_id, rid, now)


def _historique(db, type_, mid):
    return [{"texte": h["texte"], "date": h["date"]} for h in db.execute("SELECT texte, date FROM historique_textes WHERE type=? AND cible_id=? ORDER BY id", (type_, mid))]


def lever_masquage(db, membre_id, argument_id, now):
    a = db.execute("SELECT * FROM arguments WHERE id=?", (argument_id,)).fetchone()
    if not a or not a["masque"]:
        raise introuvable("Argument replié")
    prop = proposition_de(db, a["proposition_id"])
    exiger_role(db, prop["espace_id"], membre_id, "animateur", "Seul un animateur peut rétablir un message replié.")
    db.execute("UPDATE arguments SET masque=0, motif_masque=NULL WHERE id=?", (argument_id,))
    journaliser(db, prop["espace_id"], prop["id"], "argument_retabli", membre_id, cible=str(argument_id), now=now)


def _motif_frein(db, f):
    """Motif d'un frein. Pour un frein « argument », c'est le texte de l'argument : il appartient à son auteur."""
    if f["type"] == "argument" and f["argument_id"]:
        a = db.execute("SELECT texte, supprime FROM arguments WHERE id=?", (f["argument_id"],)).fetchone()
        return "(supprimé par son auteur)" if a["supprime"] else a["texte"]
    return f["motif"]


# ---------------------------------------------------------------- frein d'urgence

def tirer_frein(db, membre_id, pid, type_, motif, now, texte_argument=None):
    prop = proposition_de(db, pid)
    exiger_membre(db, prop["espace_id"], membre_id)
    if type_ not in TYPES_FREIN:
        raise RegleError("Types de frein : danger, argument, ressenti.", 422)
    if prop["statut"] not in STATUTS_FREINABLES:
        raise RegleError("Un frein vise une proposition en délibération, en dernier appel, adoptée ou rejetée.")
    esp = espace_de(db, prop["espace_id"])
    motif = (motif or "").strip()
    if type_ == "argument":
        texte_argument = (texte_argument or motif).strip()
        if not texte_argument:
            raise RegleError("Un frein « argument » doit fournir l'argument à faire entendre.", 422)
        motif = ""  # le texte vit dans l'argument : seul son auteur peut le modifier ou le supprimer
    elif not motif:
        raise RegleError("Un frein « danger » ou « ressenti » doit décrire le danger ou le ressenti.", 422)
    statut = "en_attente" if type_ == "ressenti" else "effectif"
    cur = db.execute("INSERT INTO freins (proposition_id, auteur_id, type, motif, statut, date) VALUES (?,?,?,?,?,?)",
                     (pid, membre_id, type_, motif, statut, iso(now)))
    fid = cur.lastrowid
    journaliser(db, prop["espace_id"], pid, "frein_tire", membre_id, cible=str(fid), donnees={"type": type_, **({"motif": motif} if motif else {}), "statut": statut}, now=now)
    if type_ == "ressenti":
        courriel(db, ids_membres(db, prop["espace_id"]), f"Frein « ressenti » à soutenir : {prop['titre']}",
                 f"Il faut {esp['soutiens_ressenti']} soutien(s) pour qu'il prenne effet. {lien_site(f'#/proposition/{pid}')}", now)
        return fid
    if type_ == "argument":
        pos = ma_position(db, membre_id, prop)
        camp = pos[0] if pos and pos[0] in (ACCORD, DESACCORD) else "neutre"
        aid = _creer_argument(db, prop, membre_id, camp, texte_argument, tour_ouvert(db, pid), now)
        db.execute("UPDATE freins SET argument_id=? WHERE id=?", (aid, fid))
    appliquer_frein(db, prop, fid, [membre_id], now)
    return fid


def soutenir_frein(db, membre_id, frein_id, now):
    f = db.execute("SELECT * FROM freins WHERE id=?", (frein_id,)).fetchone()
    if not f:
        raise introuvable("Frein")
    prop = proposition_de(db, f["proposition_id"])
    exiger_membre(db, prop["espace_id"], membre_id)
    if f["type"] != "ressenti" or f["statut"] != "en_attente":
        raise RegleError("Seul un frein « ressenti » en attente a besoin de soutiens.")
    if f["auteur_id"] == membre_id:
        raise RegleError("Vous avez tiré ce frein : il faut le soutien d'autres membres.")
    if prop["statut"] not in STATUTS_FREINABLES:
        raise RegleError("La proposition n'est plus dans un état qui permet ce frein.")
    db.execute("INSERT OR IGNORE INTO soutiens (frein_id, membre_id) VALUES (?,?)", (frein_id, membre_id))
    journaliser(db, prop["espace_id"], prop["id"], "frein_soutenu", membre_id, cible=str(frein_id), now=now)
    esp = espace_de(db, prop["espace_id"])
    soutiens = [r["membre_id"] for r in db.execute("SELECT membre_id FROM soutiens WHERE frein_id=?", (frein_id,))]
    if len(soutiens) >= esp["soutiens_ressenti"]:
        db.execute("UPDATE freins SET statut='effectif' WHERE id=?", (frein_id,))
        appliquer_frein(db, prop, frein_id, [f["auteur_id"]] + soutiens, now)


def appliquer_frein(db, prop, frein_id, prioritaires, now):
    f = db.execute("SELECT * FROM freins WHERE id=?", (frein_id,)).fetchone()
    ancien = prop["statut"]
    clore_tour_sans_suite(db, prop, now)
    db.execute("UPDATE propositions SET statut='deliberation', dernier_appel_fin=NULL, suspendue=? WHERE id=?",
               (1 if f["type"] == "danger" else 0, prop["id"]))
    tous = ids_membres(db, prop["espace_id"])
    if ancien in ("adoptee", "rejetee"):
        journaliser(db, prop["espace_id"], prop["id"], "decision_suspendue", donnees={"ancien_statut": ancien}, now=now)
        courriel(db, tous, f"Décision suspendue : {prop['titre']}",
                 f"Un frein a été tiré sur une décision déjà {'adoptée' if ancien == 'adoptee' else 'rejetée'}. Arrêter sa mise en œuvre reste l'affaire du groupe. {lien_site(f'#/proposition/{prop['id']}')}", now)
    courriel(db, tous, f"Frein tiré ({f['type']}) : {prop['titre']}", f"{nom_membre(db, f['auteur_id'])} a tiré le frein d'urgence. {lien_site(f'#/proposition/{prop['id']}')}", now)
    # Contester un constat : le frein de la personne concernée rétablit sa position dans le décompte.
    pos = ma_position(db, f["auteur_id"], recharger(db, prop["id"]))
    if pos and pos[0] in (ACCORD, DESACCORD) and not pos[1]:
        db.execute("INSERT INTO positions (proposition_id, version_num, membre_id, valeur, decompte, date) VALUES (?,?,?,?,1,?)",
                   (prop["id"], prop["version_courante"], f["auteur_id"], pos[0], iso(now)))
        journaliser(db, prop["espace_id"], prop["id"], "constat_conteste", f["auteur_id"], now=now)
    ouvrir_tour(db, recharger(db, prop["id"]), now, prioritaires=prioritaires)


def noter_suite_frein(db, membre_id, frein_id, suite, now):
    f = db.execute("SELECT * FROM freins WHERE id=?", (frein_id,)).fetchone()
    if not f:
        raise introuvable("Frein")
    prop = proposition_de(db, f["proposition_id"])
    exiger_role(db, prop["espace_id"], membre_id, "animateur", "Seul un animateur enregistre la suite donnée à un frein.")
    suite = (suite or "").strip()
    if not suite:
        raise RegleError("Décrivez la suite donnée.", 422)
    db.execute("UPDATE freins SET suite=? WHERE id=?", (suite, frein_id))
    journaliser(db, prop["espace_id"], prop["id"], "frein_suite", membre_id, cible=str(frein_id), donnees={"suite": suite}, now=now)


# ---------------------------------------------------------------- clarification (à la main en v1)

def _clarification(db, cid):
    c = db.execute("SELECT * FROM clarifications WHERE id=?", (cid,)).fetchone()
    if not c:
        raise introuvable("Dossier de clarification")
    return c, proposition_de(db, c["proposition_id"])


def ouvrir_clarification(db, animateur_id, pid, membre_id, now):
    prop = proposition_de(db, pid)
    exiger_role(db, prop["espace_id"], animateur_id, "animateur", "Seul un animateur peut ouvrir un dossier de clarification.")
    if animateur_id == membre_id:
        raise refus("Un animateur ne traite pas une clarification qui le concerne : un autre animateur doit s'en charger.")
    if not roles_de(db, prop["espace_id"], membre_id):
        raise introuvable("Membre")
    if prop["statut"] != "deliberation" or not prop["a_clarifier"]:
        raise RegleError("Un dossier ne s'ouvre que sur une proposition « à clarifier ».")
    cur = db.execute("INSERT INTO clarifications (proposition_id, membre_id, animateur_id, date) VALUES (?,?,?,?)", (pid, membre_id, animateur_id, iso(now)))
    journaliser(db, prop["espace_id"], pid, "clarification_ouverte", animateur_id, now=now)
    courriel(db, [membre_id], f"Un animateur souhaite échanger avec vous : {prop['titre']}", f"Votre dossier est consultable. {lien_site(f'#/proposition/{pid}')}", now)
    return cur.lastrowid


def ajouter_note(db, membre_id, cid, type_, texte, now):
    c, prop = _clarification(db, cid)
    if c["issue"]:
        raise RegleError("Ce dossier est clos.")
    texte = (texte or "").strip()
    if not texte:
        raise RegleError("La note ne peut pas être vide.", 422)
    if type_ not in ("note", "reformulation", "reponse"):
        raise RegleError("Types : note, reformulation, reponse.", 422)
    if type_ == "reponse":
        if membre_id != c["membre_id"]:
            raise refus("Seule la personne concernée répond dans son dossier.")
    else:
        if membre_id != c["animateur_id"]:
            raise refus("Seul l'animateur du dossier note les échanges et les reformulations proposées.")
    db.execute("INSERT INTO clarification_notes (clarification_id, auteur_id, type, texte, date) VALUES (?,?,?,?,?)", (cid, membre_id, type_, texte, iso(now)))
    journaliser(db, prop["espace_id"], prop["id"], f"clarification_{type_}", membre_id, now=now)


def enregistrer_constat(db, animateur_id, cid, motif, now):
    c, prop = _clarification(db, cid)
    if animateur_id != c["animateur_id"]:
        raise refus("Seul l'animateur du dossier peut enregistrer un constat.")
    if c["issue"]:
        raise RegleError("Ce dossier est déjà clos.")
    n = db.execute("SELECT COUNT(*) c FROM clarification_notes WHERE clarification_id=? AND type='reformulation'", (cid,)).fetchone()["c"]
    if n < 1:
        raise RegleError("Un constat de refus non décompté ne peut être enregistré que si le dossier contient au moins une reformulation soumise à la personne.")
    motif = (motif or "").strip()
    if not motif:
        raise RegleError("Le motif du constat est obligatoire : il est inscrit au journal.", 422)
    pos = ma_position(db, c["membre_id"], prop)
    if not pos or pos[0] != DESACCORD or not pos[1]:
        raise RegleError("Un constat ne porte que sur un refus décompté (« pas d'accord »).")
    db.execute("INSERT INTO positions (proposition_id, version_num, membre_id, valeur, decompte, date) VALUES (?,?,?,?,0,?)",
               (prop["id"], prop["version_courante"], c["membre_id"], DESACCORD, iso(now)))
    db.execute("UPDATE clarifications SET issue='constat' WHERE id=?", (cid,))
    db.execute("UPDATE propositions SET a_clarifier=0 WHERE id=?", (prop["id"],))
    journaliser(db, prop["espace_id"], prop["id"], "constat", animateur_id, cible=str(c["membre_id"]), donnees={"motif": motif, "reformulations": n}, now=now)
    courriel(db, [c["membre_id"]], f"Constat enregistré : {prop['titre']}",
             f"Votre refus n'est plus décompté. Vous pouvez le contester à tout moment en tirant un frein. {lien_site(f'#/proposition/{prop['id']}')}", now)
    evaluer(db, recharger(db, prop["id"]), now)


def clore_clarification(db, animateur_id, cid, now):
    c, prop = _clarification(db, cid)
    if animateur_id != c["animateur_id"]:
        raise refus("Seul l'animateur du dossier peut le clore.")
    if c["issue"]:
        raise RegleError("Ce dossier est déjà clos.")
    db.execute("UPDATE clarifications SET issue='sans_constat' WHERE id=?", (cid,))
    db.execute("UPDATE propositions SET a_clarifier=0 WHERE id=?", (prop["id"],))
    journaliser(db, prop["espace_id"], prop["id"], "clarification_close", animateur_id, now=now)


def dossier(db, membre_id, cid):
    c, prop = _clarification(db, cid)
    roles = roles_de(db, prop["espace_id"], membre_id)
    if membre_id != c["membre_id"] and "animateur" not in roles:
        raise refus("Seuls la personne concernée et les animateurs voient ce dossier.")
    notes = [{"id": n["id"], "type": n["type"], "auteur": nom_membre(db, n["auteur_id"]), "texte": n["texte"], "date": n["date"]}
             for n in db.execute("SELECT * FROM clarification_notes WHERE clarification_id=? ORDER BY id", (cid,))]
    return {"id": cid, "proposition_id": prop["id"], "membre": nom_membre(db, c["membre_id"]), "animateur": nom_membre(db, c["animateur_id"]),
            "issue": c["issue"], "notes": notes}


# ---------------------------------------------------------------- lectures

def vue_argument(db, a, membre_id):
    reps = []
    for r in db.execute("SELECT * FROM reponses WHERE argument_id=? ORDER BY id", (a["id"],)):
        reps.append({"id": r["id"], "auteur": nom_membre(db, r["auteur_id"]), "auteur_id": r["auteur_id"], "texte": None if r["supprime"] else r["texte"],
                     "supprime": bool(r["supprime"]), "modifie_le": r["modifie_le"], "historique": _historique(db, "reponse", r["id"]) if r["modifie_le"] and not r["supprime"] else [],
                     "contestee": bool(r["contestee"]), "date": r["date"]})
    vivantes = [r for r in reps if not r["supprime"]]
    statut = "sans_reponse" if not vivantes else ("reponse_contestee" if any(r["contestee"] for r in vivantes) else "repondu")
    ids = [a["id"]] + [r["id"] for r in db.execute("SELECT id FROM arguments WHERE regroupe_dans=?", (a["id"],))]
    marks = ",".join("?" * len(ids))
    ralliés = {r["membre_id"] for r in db.execute(f"SELECT membre_id FROM ralliements WHERE argument_id IN ({marks})", ids)}
    return {
        "id": a["id"], "auteur": nom_membre(db, a["auteur_id"]), "auteur_id": a["auteur_id"], "camp": a["camp"],
        "texte": None if a["supprime"] else a["texte"], "supprime": bool(a["supprime"]),
        "modifie_le": a["modifie_le"], "historique": _historique(db, "argument", a["id"]) if a["modifie_le"] and not a["supprime"] else [],
        "masque": bool(a["masque"]), "motif_masque": a["motif_masque"],
        "statut": statut, "reponses": reps, "ralliements": len(ralliés), "je_me_suis_rallie": membre_id in ralliés,
        "regroupe_dans": a["regroupe_dans"], "date": a["date"],
    }


def carte_arguments(db, membre_id, pid):
    prop = proposition_de(db, pid)
    exiger_membre(db, prop["espace_id"], membre_id)
    tick(db, espace_id=prop["espace_id"])
    arguments = [vue_argument(db, a, membre_id) for a in db.execute("SELECT * FROM arguments WHERE proposition_id=? AND regroupe_dans IS NULL ORDER BY id", (pid,))]
    ordre = {"sans_reponse": 0, "reponse_contestee": 0, "repondu": 1}
    arguments.sort(key=lambda a: (ordre[a["statut"]], a["id"]))
    regroupements = [{"id": g["id"], "argument_id": g["argument_id"], "dans_id": g["dans_id"], "accord_auteur": bool(g["accord_auteur"]), "accord_cible": bool(g["accord_cible"])}
                     for g in db.execute("SELECT g.* FROM regroupements g JOIN arguments a ON a.id=g.argument_id WHERE a.proposition_id=? AND g.applique=0", (pid,))]
    return {"arguments": arguments, "regroupements_en_attente": regroupements}


def vue_proposition(db, membre_id, pid):
    prop = proposition_de(db, pid)
    exiger_membre(db, prop["espace_id"], membre_id)
    tick(db, espace_id=prop["espace_id"])
    prop = recharger(db, pid)
    v = db.execute("SELECT * FROM versions WHERE proposition_id=? AND numero=?", (pid, prop["version_courante"])).fetchone()
    rep = repartition_de(db, prop)
    nb = len(ids_membres(db, prop["espace_id"]))
    esp = espace_de(db, prop["espace_id"])
    t = tour_ouvert(db, pid)
    tour = None
    if t:
        prio = json.loads(t["membres_prioritaires"])
        dit = db.execute("SELECT COUNT(*) c FROM essentiel WHERE tour_id=?", (t["id"],)).fetchone()["c"]
        tour = {"numero": t["numero"], "camp_prioritaire": t["camp_prioritaire"], "debut": t["debut"], "fin": t["fin"],
                "nb_prioritaires": len(prio), "nb_essentiel": dit, "j_ai_dit_l_essentiel": bool(db.execute("SELECT 1 FROM essentiel WHERE tour_id=? AND membre_id=?", (t["id"], membre_id)).fetchone())}
    pos = ma_position(db, membre_id, prop)
    freins = []
    for f in db.execute("SELECT * FROM freins WHERE proposition_id=? ORDER BY id", (pid,)):
        s = db.execute("SELECT COUNT(*) c FROM soutiens WHERE frein_id=?", (f["id"],)).fetchone()["c"]
        freins.append({"id": f["id"], "type": f["type"], "auteur": nom_membre(db, f["auteur_id"]), "motif": _motif_frein(db, f), "statut": f["statut"],
                       "soutiens": s, "soutiens_requis": esp["soutiens_ressenti"], "je_soutiens": bool(db.execute("SELECT 1 FROM soutiens WHERE frein_id=? AND membre_id=?", (f["id"], membre_id)).fetchone()),
                       "suite": f["suite"], "date": f["date"]})
    mes_dossiers = [c["id"] for c in db.execute("SELECT id FROM clarifications WHERE proposition_id=? AND membre_id=?", (pid, membre_id))]
    return {
        "id": pid, "espace_id": prop["espace_id"], "titre": prop["titre"], "statut": prop["statut"], "type_probleme": prop["type_probleme"],
        "auteur": nom_membre(db, prop["auteur_id"]), "suis_auteur": prop["auteur_id"] == membre_id,
        "version": {"numero": prop["version_courante"], "texte": v["texte"], "date": v["date"]},
        "versions": [{"numero": x["numero"], "date": x["date"]} for x in db.execute("SELECT numero, date FROM versions WHERE proposition_id=? ORDER BY numero", (pid,))],
        "a_clarifier": bool(prop["a_clarifier"]), "suspendue": bool(prop["suspendue"]), "dernier_appel_fin": prop["dernier_appel_fin"],
        "repartition": {"accord": rep[ACCORD], "desaccord": rep[DESACCORD], "indecis": rep[INDECIS], "non_decomptes": rep["non_decomptes"],
                        "sans_position": nb - rep["ont_pris_position"] - rep[INDECIS], "membres": nb,
                        "quorum_requis": ceil(nb * esp["quorum_pct"] / 100), "ont_pris_position": rep["ont_pris_position"]},
        "ma_position": {"valeur": pos[0], "decompte": bool(pos[1])} if pos else None,
        "j_ai_la_parole": j_ai_la_parole(db, membre_id, prop, t), "tour": tour, "freins": freins, "mes_dossiers": mes_dossiers,
    }


def accueil(db, membre_id, espace_id):
    exiger_membre(db, espace_id, membre_id)
    tick(db, espace_id=espace_id)
    esp = espace_de(db, espace_id)
    items = []
    for p in db.execute("SELECT * FROM propositions WHERE espace_id=? AND statut<>'brouillon' ORDER BY id DESC", (espace_id,)):
        pos = ma_position(db, membre_id, p)
        actif = p["statut"] in ("deliberation", "dernier_appel", "a_qualifier")
        a_faire = None
        if actif and p["statut"] != "a_qualifier":
            if j_ai_la_parole(db, membre_id, p):
                a_faire = "parole"
            elif not pos:
                a_faire = "confirmer"
        rep = repartition_de(db, p)
        items.append({"id": p["id"], "titre": p["titre"], "statut": p["statut"], "a_faire": a_faire, "version": p["version_courante"],
                      "repartition": {"accord": rep[ACCORD], "desaccord": rep[DESACCORD]}, "dernier_appel_fin": p["dernier_appel_fin"], "suspendue": bool(p["suspendue"])})
    poids = {"parole": 0, "confirmer": 1, None: 2}
    items.sort(key=lambda i: (poids[i["a_faire"]], 0 if i["statut"] in ("deliberation", "dernier_appel", "a_qualifier") else 1))
    brouillons = [{"id": p["id"], "titre": p["titre"]} for p in db.execute("SELECT id, titre FROM propositions WHERE espace_id=? AND auteur_id=? AND statut='brouillon'", (espace_id, membre_id))]
    return {"espace": {"id": espace_id, "nom": esp["nom"], "charte": esp["charte"]}, "roles": sorted(roles_de(db, espace_id, membre_id)),
            "propositions": items, "brouillons": brouillons}


def animation(db, membre_id, espace_id):
    exiger_role(db, espace_id, membre_id, "animateur", "L'écran d'animation est réservé aux animateurs.")
    tick(db, espace_id=espace_id)
    a_qualifier = [{"id": p["id"], "titre": p["titre"], "auteur": nom_membre(db, p["auteur_id"])}
                   for p in db.execute("SELECT * FROM propositions WHERE espace_id=? AND statut='a_qualifier'", (espace_id,))]
    a_clarifier = []
    for p in db.execute("SELECT * FROM propositions WHERE espace_id=? AND statut='deliberation' AND a_clarifier=1", (espace_id,)):
        opposants = [{"membre_id": m, "nom": nom_membre(db, m)} for m, (v, d) in positions_courantes(db, p).items() if v == DESACCORD and d]
        a_clarifier.append({"id": p["id"], "titre": p["titre"], "opposants": opposants})
    dossiers = [{"id": c["id"], "proposition_id": c["proposition_id"], "membre": nom_membre(db, c["membre_id"]), "animateur": nom_membre(db, c["animateur_id"]), "issue": c["issue"]}
                for c in db.execute("SELECT c.* FROM clarifications c JOIN propositions p ON p.id=c.proposition_id WHERE p.espace_id=? ORDER BY c.id DESC", (espace_id,))]
    groupements = []
    for g in db.execute("SELECT g.*, a.proposition_id FROM regroupements g JOIN arguments a ON a.id=g.argument_id WHERE a.proposition_id IN (SELECT id FROM propositions WHERE espace_id=?) AND g.applique=0", (espace_id,)):
        groupements.append({"id": g["id"], "argument_id": g["argument_id"], "dans_id": g["dans_id"], "proposition_id": g["proposition_id"],
                            "accord_auteur": bool(g["accord_auteur"]), "accord_cible": bool(g["accord_cible"])})
    return {"a_qualifier": a_qualifier, "a_clarifier": a_clarifier, "dossiers": dossiers, "regroupements_en_attente": groupements}


def administration(db, membre_id, espace_id):
    exiger_role(db, espace_id, membre_id, "administrateur", "L'écran d'administration est réservé aux administrateurs.")
    esp = espace_de(db, espace_id)
    membres = [{"id": r["membre_id"], "nom": nom_membre(db, r["membre_id"]), "email": db.execute("SELECT email FROM membres WHERE id=?", (r["membre_id"],)).fetchone()["email"],
                "roles": r["role"].split(",")} for r in db.execute("SELECT * FROM adhesions WHERE espace_id=? ORDER BY id", (espace_id,))]
    return {"espace": dict(esp), "membres": membres}


EVENEMENTS_A_CIBLE_PUBLIQUE = {"constat", "constat_conteste", "frein_tire", "frein_soutenu", "frein_suite", "membre_invite", "membre_retire", "roles_changes"}


def journal(db, membre_id, espace_id, pid=None, limite=300):
    exiger_membre(db, espace_id, membre_id)
    sql, args = "SELECT * FROM evenements WHERE espace_id=?", [espace_id]
    if pid is not None:
        sql, args = sql + " AND proposition_id=?", args + [pid]
    sql += " ORDER BY id DESC LIMIT ?"
    out = []
    for e in db.execute(sql, args + [limite]):
        donnees = json.loads(e["donnees"])
        auteur = nom_membre(db, e["auteur_id"]) if e["auteur_id"] else None
        cible = e["cible"]
        if e["type"] == "position":
            auteur, donnees = None, {"version": donnees.get("version")}  # les positions sont secrètes
        if e["type"] in ("constat", "constat_conteste", "membre_invite", "membre_retire", "roles_changes") and cible:
            cible = nom_membre(db, int(cible))
        elif e["type"] not in EVENEMENTS_A_CIBLE_PUBLIQUE and e["type"] not in ("argument", "reponse", "ralliement", "ralliement_retire", "argument_masque", "reponse_contestee", "reponse_acceptee", "regroupement_propose", "regroupement_accord", "regroupement_applique"):
            cible = None
        if e["type"] in ("clarification_note", "clarification_reformulation", "clarification_reponse"):
            donnees = {}
        out.append({"id": e["id"], "type": e["type"], "date": e["date"], "proposition_id": e["proposition_id"], "auteur": auteur, "cible": cible, "donnees": donnees})
    return out


def evolution(db, membre_id, pid):
    """Évolution dans le temps : répartition après chaque changement de position, sans nommer personne."""
    prop = proposition_de(db, pid)
    exiger_membre(db, prop["espace_id"], membre_id)
    etat, serie = {}, []
    for r in db.execute("SELECT * FROM positions WHERE proposition_id=? ORDER BY id", (pid,)):
        cle = (r["version_num"], r["membre_id"])
        etat[cle] = (r["valeur"], r["decompte"])
        v = r["version_num"]
        rep = rules.repartition({m: x for (ver, m), x in etat.items() if ver == v})
        serie.append({"date": r["date"], "version": v, "accord": rep[ACCORD], "desaccord": rep[DESACCORD]})
    return serie


# ---------------------------------------------------------------- annuaire et liaisons entre groupes
#
# Un groupe (espace) n'apparaît dans l'annuaire que s'il l'a décidé : « ouvert aux liens ». On n'y voit
# que son nom, sa description, ses thèmes et le nombre de membres : jamais de noms de personnes.
# Une liaison exige l'accord des administrateurs des deux groupes ; l'un ou l'autre peut y mettre fin.
# Chaque étape est inscrite au journal des deux groupes, que tous leurs membres peuvent lire.

def normaliser_themes(brut):
    themes = []
    for t in (brut or "").replace(";", ",").split(","):
        t = " ".join(t.strip().lower().split())
        if t and t not in themes:
            themes.append(t)
    if len(themes) > 8 or any(len(t) > 30 for t in themes):
        raise RegleError("Huit thèmes au plus, de 30 caractères chacun.", 422)
    return ",".join(themes)


def _liaison_entre(db, a, b, statuts):
    marks = ",".join("?" * len(statuts))
    return db.execute(
        f"SELECT * FROM liaisons WHERE statut IN ({marks}) AND ((espace_a=? AND espace_b=?) OR (espace_a=? AND espace_b=?)) ORDER BY id DESC LIMIT 1",
        (*statuts, a, b, b, a)).fetchone()


def _admins(db, espace_id):
    return [r["membre_id"] for r in db.execute("SELECT membre_id FROM adhesions WHERE espace_id=? AND role LIKE '%administrateur%'", (espace_id,))]


def _etat_liaison(db, depuis, autre):
    l = _liaison_entre(db, depuis, autre, ("demande", "active"))
    if not l:
        return "aucune"
    if l["statut"] == "active":
        return "liee"
    return "demande_envoyee" if l["espace_a"] == depuis else "demande_recue"


def annuaire(db, membre_id, espace_id=None, q=None, theme=None):
    """Groupes qui ont choisi d'être trouvés. `espace_id` : le groupe depuis lequel on cherche (pour l'état de chaque liaison)."""
    if espace_id is not None:
        exiger_membre(db, espace_id, membre_id)
    elif not db.execute("SELECT 1 FROM adhesions WHERE membre_id=?", (membre_id,)).fetchone():
        raise refus("L'annuaire est réservé aux membres d'un groupe.")
    sql, args = "SELECT * FROM espaces WHERE ouvert_aux_liens=1", []
    if espace_id is not None:
        sql, args = sql + " AND id<>?", args + [espace_id]
    q = (q or "").strip().lower()
    theme = (theme or "").strip().lower()
    out = []
    for e in db.execute(sql + " ORDER BY nom COLLATE NOCASE", args):
        themes = [t for t in e["themes"].split(",") if t]
        if q and q not in e["nom"].lower() and q not in e["description"].lower() and not any(q in t for t in themes):
            continue
        if theme and theme not in themes:
            continue
        out.append({"id": e["id"], "nom": e["nom"], "description": e["description"], "themes": themes,
                    "nb_membres": len(ids_membres(db, e["id"])),
                    "etat": _etat_liaison(db, espace_id, e["id"]) if espace_id is not None else None})
    return out


def themes_annuaire(db):
    """Thèmes les plus utilisés, pour guider la recherche."""
    compte = {}
    for r in db.execute("SELECT themes FROM espaces WHERE ouvert_aux_liens=1"):
        for t in r["themes"].split(","):
            if t:
                compte[t] = compte.get(t, 0) + 1
    return [{"theme": t, "groupes": n} for t, n in sorted(compte.items(), key=lambda x: (-x[1], x[0]))]


def demander_liaison(db, admin_id, espace_id, cible_id, message, now):
    exiger_role(db, espace_id, admin_id, "administrateur", "Seul un administrateur peut demander un lien avec un autre groupe.")
    if cible_id == espace_id:
        raise RegleError("Un groupe ne se lie pas à lui-même.")
    cible = db.execute("SELECT * FROM espaces WHERE id=?", (cible_id,)).fetchone()
    if not cible or not cible["ouvert_aux_liens"]:
        raise RegleError("Ce groupe n'est pas ouvert aux liens : il ne figure pas dans l'annuaire.")
    existante = _liaison_entre(db, espace_id, cible_id, ("demande", "active"))
    if existante:
        if existante["statut"] == "active":
            raise RegleError("Ces deux groupes sont déjà liés.")
        if existante["espace_a"] == espace_id:
            raise RegleError("Une demande est déjà en attente de réponse de ce groupe.")
        raise RegleError("Ce groupe vous a déjà demandé un lien : acceptez sa demande dans « Groupes liés ».")
    message = (message or "").strip()
    if len(message) > 1000:
        raise RegleError("Le message fait 1000 caractères au plus.", 422)
    mon = espace_de(db, espace_id)
    cur = db.execute("INSERT INTO liaisons (espace_a, espace_b, demandeur_id, message, statut, cree) VALUES (?,?,?,?,?,?)",
                     (espace_id, cible_id, admin_id, message, "demande", iso(now)))
    journaliser(db, espace_id, None, "liaison_demandee", admin_id, donnees={"groupe": cible["nom"]}, now=now)
    journaliser(db, cible_id, None, "liaison_recue", donnees={"groupe": mon["nom"]}, now=now)
    courriel(db, _admins(db, cible_id), f"Demande de lien de la part du groupe « {mon['nom']} »",
             f"Le groupe « {mon['nom']} » souhaite se lier au vôtre.\n\n{message}\n\nRépondez dans « Groupes liés » : {lien_site('#/liens/' + str(cible_id))}", now)
    return cur.lastrowid


def repondre_liaison(db, admin_id, liaison_id, accepter, now):
    l = db.execute("SELECT * FROM liaisons WHERE id=?", (liaison_id,)).fetchone()
    if not l:
        raise introuvable("Demande de lien")
    exiger_role(db, l["espace_b"], admin_id, "administrateur", "Seul un administrateur du groupe sollicité peut répondre à une demande de lien.")
    if l["statut"] != "demande":
        raise RegleError("Cette demande a déjà reçu une réponse.")
    a, b = espace_de(db, l["espace_a"]), espace_de(db, l["espace_b"])
    nouveau = "active" if accepter else "refusee"
    db.execute("UPDATE liaisons SET statut=?, decide=? WHERE id=?", (nouveau, iso(now), liaison_id))
    type_ = "liaison_acceptee" if accepter else "liaison_refusee"
    journaliser(db, a["id"], None, type_, donnees={"groupe": b["nom"]}, now=now)
    journaliser(db, b["id"], None, type_, admin_id, donnees={"groupe": a["nom"]}, now=now)
    courriel(db, _admins(db, a["id"]), f"Lien {'accepté' if accepter else 'refusé'} par « {b['nom']} »",
             f"Le groupe « {b['nom']} » a {'accepté' if accepter else 'refusé'} votre demande de lien. {lien_site('#/liens/' + str(a['id']))}", now)


def rompre_liaison(db, admin_id, liaison_id, now):
    """Annule une demande envoyée, ou met fin à une liaison : l'un ou l'autre groupe peut le faire."""
    l = db.execute("SELECT * FROM liaisons WHERE id=?", (liaison_id,)).fetchone()
    if not l or l["statut"] not in ("demande", "active"):
        raise introuvable("Liaison en cours")
    cote = l["espace_a"] if "administrateur" in roles_de(db, l["espace_a"], admin_id) else (l["espace_b"] if "administrateur" in roles_de(db, l["espace_b"], admin_id) else None)
    if cote is None:
        raise refus("Seul un administrateur de l'un des deux groupes peut mettre fin à ce lien.")
    if l["statut"] == "demande" and cote != l["espace_a"]:
        raise RegleError("Une demande qui vous est adressée se refuse (elle ne s'annule pas) : utilisez « Refuser ».")
    autre = l["espace_b"] if cote == l["espace_a"] else l["espace_a"]
    db.execute("UPDATE liaisons SET statut='rompue', decide=? WHERE id=?", (iso(now), liaison_id))
    type_ = "liaison_annulee" if l["statut"] == "demande" else "liaison_rompue"
    journaliser(db, cote, None, type_, admin_id, donnees={"groupe": espace_de(db, autre)["nom"]}, now=now)
    journaliser(db, autre, None, type_, donnees={"groupe": espace_de(db, cote)["nom"]}, now=now)
    if type_ == "liaison_rompue":
        courriel(db, _admins(db, autre), f"Fin du lien avec « {espace_de(db, cote)['nom']} »", f"Ce groupe a mis fin au lien. {lien_site('#/liens/' + str(autre))}", now)


def liaisons(db, membre_id, espace_id):
    """Groupes liés : visibles de tous les membres. Demandes en attente : visibles des administrateurs seulement."""
    roles = exiger_membre(db, espace_id, membre_id)
    admin = "administrateur" in roles

    def vue(l, autre_id, sens):
        e = espace_de(db, autre_id)
        return {"id": l["id"], "groupe": {"id": e["id"], "nom": e["nom"], "description": e["description"], "themes": [t for t in e["themes"].split(",") if t],
                                          "nb_membres": len(ids_membres(db, e["id"]))},
                "sens": sens, "statut": l["statut"], "message": l["message"] if admin else None, "depuis": l["decide"] or l["cree"]}
    liees, recues, envoyees = [], [], []
    for l in db.execute("SELECT * FROM liaisons WHERE (espace_a=? OR espace_b=?) AND statut IN ('active','demande') ORDER BY id DESC", (espace_id, espace_id)):
        autre = l["espace_b"] if l["espace_a"] == espace_id else l["espace_a"]
        if l["statut"] == "active":
            liees.append(vue(l, autre, "liee"))
        elif admin:
            (envoyees if l["espace_a"] == espace_id else recues).append(vue(l, autre, "envoyee" if l["espace_a"] == espace_id else "recue"))
    esp = espace_de(db, espace_id)
    return {"ouvert_aux_liens": bool(esp["ouvert_aux_liens"]), "est_admin": admin, "liees": liees, "demandes_recues": recues, "demandes_envoyees": envoyees}
